"""Render Job/Pod from validated RunSpec. Doesn't connect to a cluster.
Usage: python deploy/render_worker.py --spec examples/runspec.mock.json --allow-mock
SRE supplies namespace, trusted configuration Secret, imagePullSecrets and policies.
"""
import argparse,hashlib,json
from pathlib import Path
import yaml
from embodied_contracts.models import RunSpec,Mode
p=argparse.ArgumentParser();p.add_argument('--spec',required=True);p.add_argument('--namespace',default='embodied-workers');p.add_argument('--allow-mock',action='store_true');p.add_argument('--policy-spec');args=p.parse_args()
raw=Path(args.spec).read_bytes();spec=RunSpec.model_validate_json(raw)
if spec.mode==Mode.EVALUATION:
    if not args.policy_spec:raise SystemExit('EVALUATION requires --policy-spec; co-located policy execution is disabled')
    from render_pair import render_pair
    try:objects=render_pair(raw,Path(args.policy_spec).read_bytes(),args.namespace,args.allow_mock)
    except ValueError as exc:raise SystemExit(str(exc))
    print(yaml.safe_dump_all(objects,sort_keys=False));raise SystemExit(0)
if args.policy_spec:raise SystemExit('Policy runtime is forbidden for generation/training')

if spec.runtime.is_mock and not args.allow_mock:raise SystemExit('Mock runtime cannot be rendered for production')
objects=[spec.task,spec.runtime,spec.compatibility,spec.io,spec.resources]+([spec.task_backend_binding] if spec.task_backend_binding else [])
if any(o.status!='PUBLISHED' for o in objects):raise SystemExit('DRAFT/RETIRED objects cannot be rendered; publish and validate first')
if len(raw)>800000:raise SystemExit('RunSpec too large for ConfigMap; publish artifact and mount trusted index')
tag=hashlib.sha256((spec.run_id+'|'+spec.shard_id+'|'+spec.attempt_id).encode()).hexdigest()[:24]
name='es-'+tag;config=name+'-spec'
labels={'app.kubernetes.io/name':'embodied-worker','embodied.platform/instance':tag}
annotations={'embodied.platform/run-id':spec.run_id,'embodied.platform/project-id':spec.project_id,'embodied.platform/run-spec-sha256':hashlib.sha256(raw).hexdigest()}
annotations['embodied.platform/backend']=spec.runtime.backend
annotations['embodied.platform/profile']=spec.compatibility.release_id
if spec.task_backend_binding:annotations['embodied.platform/task-backend-binding']=spec.task_backend_binding.release_id
res=spec.resources
requests={'cpu':str(res.cpu_millicores)+'m','memory':str(res.memory_bytes)};limits=dict(requests)
if res.gpu_count:limits['nvidia.com/gpu']=res.gpu_count
vols=[{'name':'spec','configMap':{'name':config}},{'name':'work','emptyDir':{}},{'name':'tmp','emptyDir':{}},{'name':'shm','emptyDir':{'medium':'Memory','sizeLimit':'2Gi'}}]
mounts=[{'name':'spec','mountPath':'/run/spec','readOnly':True},{'name':'work','mountPath':'/work'},{'name':'tmp','mountPath':'/tmp'},{'name':'shm','mountPath':'/dev/shm'}]
cmd={Mode.EVALUATION:'evaluate',Mode.GENERATION:'generate',Mode.SESSION:'serve'}[spec.mode]
container={'name':'worker','image':spec.runtime.image_ref,'args':[cmd,'--run-spec','/run/spec/run.json'],'resources':{'requests':requests,'limits':limits},'ports':[{'name':'health','containerPort':9000},{'name':'grpc','containerPort':50051}],'volumeMounts':mounts,'securityContext':{'readOnlyRootFilesystem':True,'allowPrivilegeEscalation':False,'capabilities':{'drop':['ALL']}},'startupProbe':{'httpGet':{'path':'/healthz/live','port':'health'},'periodSeconds':5,'failureThreshold':120},'readinessProbe':{'httpGet':{'path':'/healthz/ready','port':'health'},'periodSeconds':5}}
if spec.runtime.backend=='MUJOCO':container['env']=[{'name':'MUJOCO_GL','value':'egl'},{'name':'NVIDIA_DRIVER_CAPABILITIES','value':'compute,utility,graphics'}]
pod={'metadata':{'labels':labels,'annotations':annotations},'spec':{'restartPolicy':'Never','serviceAccountName':'embodied-worker','automountServiceAccountToken':False,'terminationGracePeriodSeconds':60,'securityContext':{'runAsNonRoot':True,'runAsUser':10001,'runAsGroup':10001,'fsGroup':10001,'seccompProfile':{'type':'RuntimeDefault'}},'nodeSelector':{'embodied.platform/pool':res.node_pool},'containers':[container],'volumes':vols}}
configmap={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':config,'namespace':args.namespace},'immutable':True,'data':{'run.json':raw.decode()}}
if spec.mode==Mode.SESSION:
    obj={'apiVersion':'v1','kind':'Pod','metadata':dict(name=name,namespace=args.namespace,**pod['metadata']),'spec':pod['spec']}
else:
    obj={'apiVersion':'batch/v1','kind':'Job','metadata':{'name':name,'namespace':args.namespace,'labels':labels,'annotations':annotations},'spec':{'backoffLimit':0,'completions':1,'parallelism':1,'activeDeadlineSeconds':7200,'ttlSecondsAfterFinished':86400,'template':pod}}
print(yaml.safe_dump_all([configmap,obj],sort_keys=False))
