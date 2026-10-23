"""Pure K8s reference renderer. Does not create resources or implement a controller.
Evaluation: environment Job + dedicated policy Pod + exact-epoch Service.
Generation/training: no policy resources; use render_worker.py for those modes.
"""
from pathlib import Path
import hashlib
from embodied_contracts.models import RunSpec,PolicyWorkerSpec,Mode

def pair_names(spec):
    tag=hashlib.sha256((spec.run_id+'|'+spec.shard_id+'|'+spec.attempt_id).encode()).hexdigest()[:24]
    return 'es-'+tag,'ps-'+tag,tag

def render_pair(engine_raw,policy_raw,namespace='embodied-workers',allow_mock=False):
    spec=RunSpec.model_validate_json(engine_raw);ps=PolicyWorkerSpec.model_validate_json(policy_raw)
    if spec.mode!=Mode.EVALUATION:raise ValueError('Policy pair only for EVALUATION')
    if ps.binding!=spec.policy or ps.io!=spec.io:raise ValueError('policy/engine binding mismatch')
    for key in ('project_id','run_id','member_id','shard_id','attempt_id'):
        if getattr(spec,key)!=getattr(ps,key):raise ValueError('paired scope mismatch')
    if hashlib.sha256(engine_raw).hexdigest()!=ps.environment_run_spec_sha256:raise ValueError('policy/engine raw digest mismatch')
    objects=[spec.task,spec.runtime,spec.compatibility,spec.io,spec.resources,ps.binding.runtime,ps.binding.adapter,ps.binding.resources,ps.binding.execution_profile]
    if any(x.status!='PUBLISHED' for x in objects):raise ValueError('DRAFT/RETIRED release cannot be rendered')
    if any(x.is_mock for x in objects) and not allow_mock:raise ValueError('Mock release cannot be rendered for production')
    if max(len(engine_raw),len(policy_raw))>800000:raise ValueError('use immutable artifact index for large specs')
    en,pn,tag=pair_names(spec)
    pair_label={'embodied.platform/pair':tag}
    el=dict(pair_label,**{'embodied.platform/role':'environment'})
    pl=dict(pair_label,**{'embodied.platform/role':'policy'})
    note={'embodied.platform/run-id':spec.run_id,'embodied.platform/attempt-id':spec.attempt_id,'embodied.platform/policy-epoch':spec.policy.policy_epoch}
    def cm(name,raw):return {'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':name+'-spec','namespace':namespace},'immutable':True,'data':{'run.json':raw.decode()}}
    def pod(role,name,labels,image,res,command):
        limits={'cpu':str(res.cpu_millicores)+'m','memory':str(res.memory_bytes)};requests=dict(limits)
        if res.gpu_count:limits['nvidia.com/gpu']=res.gpu_count
        mounts=[{'name':'spec','mountPath':'/run/spec','readOnly':True},{'name':'work','mountPath':'/work'},{'name':'tmp','mountPath':'/tmp'},{'name':'shm','mountPath':'/dev/shm'},{'name':'identity','mountPath':'/run/identity','readOnly':True}]
        vols=[{'name':'spec','configMap':{'name':name+'-spec'}},{'name':'work','emptyDir':{}},{'name':'tmp','emptyDir':{}},{'name':'shm','emptyDir':{'medium':'Memory','sizeLimit':'2Gi'}},{'name':'identity','secret':{'secretName':name+'-identity'}}]
        health_port=9001 if role=='policy' else 9000
        container={'name':role,'image':image,'args':command,'resources':{'requests':requests,'limits':limits},'volumeMounts':mounts,
            'env':[{'name':'HOME','value':'/work/home'},{'name':'XDG_CACHE_HOME','value':'/work/cache'}],
            'ports':[{'name':'health','containerPort':health_port}],
            'securityContext':{'readOnlyRootFilesystem':True,'allowPrivilegeEscalation':False,'capabilities':{'drop':['ALL']}},
            'startupProbe':{'httpGet':{'path':'/healthz/live','port':'health'},'periodSeconds':5,'failureThreshold':120},
            'readinessProbe':{'httpGet':{'path':'/healthz/ready','port':'health'},'periodSeconds':5}}
        if role=='policy':container['ports'].append({'name':'policy-grpc','containerPort':50052})
        else:
            container['env'].extend([{'name':'POLICY_ENDPOINT','value':pn+'.'+namespace+'.svc:50052'},
                {'name':'POLICY_CONNECTION_FILE','value':'/run/identity/connection.json'}])
            if spec.runtime.backend=='MUJOCO':container['env'].extend([{'name':'MUJOCO_GL','value':'egl'},{'name':'NVIDIA_DRIVER_CAPABILITIES','value':'compute,utility,graphics'}])
        return {'metadata':{'name':name,'namespace':namespace,'labels':labels,'annotations':note},'spec':{
            'restartPolicy':'Never','automountServiceAccountToken':False,'terminationGracePeriodSeconds':60,
            'securityContext':{'runAsNonRoot':True,'runAsUser':10001,'runAsGroup':10001,'fsGroup':10001,'seccompProfile':{'type':'RuntimeDefault'}},
            'nodeSelector':{'embodied.platform/pool':res.node_pool},'containers':[container],'volumes':vols}}
    engine=pod('environment',en,el,spec.runtime.image_ref,spec.resources,['evaluate','--run-spec','/run/spec/run.json'])
    policy=pod('policy',pn,pl,ps.binding.runtime.image_ref,ps.binding.resources,['serve','--work-spec','/run/spec/run.json'])
    place=ps.binding.execution_profile.node_placement
    term={'labelSelector':{'matchLabels':pl},'topologyKey':'kubernetes.io/hostname'}
    if place=='PREFER_SAME_NODE':engine['spec']['affinity']={'podAffinity':{'preferredDuringSchedulingIgnoredDuringExecution':[{'weight':100,'podAffinityTerm':term}]}}
    if place=='REQUIRE_SAME_NODE':engine['spec']['affinity']={'podAffinity':{'requiredDuringSchedulingIgnoredDuringExecution':[term]}}
    # Raw Pod has no Job completion trap. Controller must delete it on every terminal path.
    pp={'apiVersion':'v1','kind':'Pod',**policy}
    template={'metadata':{'labels':el,'annotations':note},'spec':engine['spec']}
    job={'apiVersion':'batch/v1','kind':'Job','metadata':engine['metadata'],'spec':{'backoffLimit':0,'completions':1,'parallelism':1,'activeDeadlineSeconds':7200,'ttlSecondsAfterFinished':86400,'template':template}}
    service={'apiVersion':'v1','kind':'Service','metadata':{'name':pn,'namespace':namespace,'labels':pair_label},'spec':{'selector':pl,'ports':[{'name':'grpc','port':50052,'targetPort':'policy-grpc'}]}}
    net={'apiVersion':'networking.k8s.io/v1','kind':'NetworkPolicy','metadata':{'name':pn+'-ingress','namespace':namespace},'spec':{
        'podSelector':{'matchLabels':pl},'policyTypes':['Ingress'],'ingress':[{'from':[{'podSelector':{'matchLabels':el}}],'ports':[{'protocol':'TCP','port':50052}]}]}}
    return [cm(en,engine_raw),cm(pn,policy_raw),pp,service,net,job]
