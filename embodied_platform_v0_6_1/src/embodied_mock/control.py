"""In-memory HTTP contract double; NOT production authentication/persistence.
Start: uvicorn embodied_mock.control:app --host 127.0.0.1 --port 8080
Public bearer: dev:project_a:developer; internal bearer: dev-worker.
"""
from __future__ import annotations
import hashlib,json,os,threading,uuid
from datetime import datetime,timedelta,timezone
from urllib.parse import quote
from typing import Literal
from fastapi import FastAPI,Request,Header,Query,Depends
from fastapi.responses import JSONResponse,Response
from fastapi.exceptions import RequestValidationError
from embodied_contracts.models import *
from .fixtures import seed,canonical,digest
from embodied_contracts.portability import validate_binding, validate_source_transfer, BindingError

MOCK_HTTP_PORT=int(os.environ.get('MOCK_HTTP_PORT','8080'))
MOCK_GRPC_PORT=int(os.environ.get('MOCK_GRPC_PORT','50051'))
MOCK_BASE_URL=f'http://127.0.0.1:{MOCK_HTTP_PORT}'

def now():return datetime.now(timezone.utc)
def uid(prefix):return prefix+'_'+uuid.uuid4().hex
class Fault(Exception):
    def __init__(self,status,code,detail):self.status=status;self.code=code;self.detail=detail

def project_auth(project_id:str,authorization:str=Header(default='')):
    # Strict dev-only token. Never deploy this parser as JWT authentication.
    parts=authorization.removeprefix('Bearer ').split(':')
    if len(parts)!=3 or parts[0]!='dev':raise Fault(401,'UNAUTHENTICATED','development bearer required')
    if parts[1]!=project_id:raise Fault(404,'NOT_FOUND','project not visible')
    if parts[2] not in ('developer','viewer'):raise Fault(403,'FORBIDDEN','invalid role')
    return parts[2]
def worker_auth(authorization:str=Header(default='')):
    if authorization!='Bearer dev-worker':raise Fault(401,'UNAUTHENTICATED','development worker credential required')

def policy_worker_auth(authorization:str=Header(default='')):
    if authorization!='Bearer dev-policy-worker':raise Fault(401,'UNAUTHENTICATED','development policy-worker credential required')

class Store:
    def __init__(self):
        self.lock=threading.RLock();self.catalog,self.trusted_blobs,self.seed_model=seed()
        self.artifacts={};self.bytes={};self.models={};self.jobs={};self.requests={};self.attempts={};self.results={};self.sessions={};self.datasets={};self.idem={};self.session_specs={}
        for p in ('project_a','project_b'):
            for aid,(ref,data) in self.trusted_blobs.items():
                self.artifacts[(p,aid)]=ArtifactRecord(project_id=p,artifact_id=aid,state='READY',purpose='RESULT',sha256=ref.sha256,size_bytes=ref.size_bytes);self.bytes[(p,aid)]=data
        self.models[('project_a','model_mock_v1')]=ModelRecord(model_id='model_mock_v1',project_id='project_a',state='READY',manifest=self.seed_model,mock_validation_only=True)
    def cat(self,id_,typ=None):
        item=self.catalog.get(id_)
        if item is None or item.status!='PUBLISHED':raise Fault(409,'RELEASE_NOT_PUBLISHED',id_)
        if typ and not isinstance(item,typ):raise Fault(409,'REFERENCE_KIND_MISMATCH',id_)
        return item
    def resolved_profile(self, profile, mode, recipe=None, preset=None):
        task=self.cat(profile.task_release_id,TaskRelease)
        runtime=self.cat(profile.runtime_bundle_release_id,RuntimeBundleRelease)
        io=self.cat(profile.io_profile_id,IOProfile)
        binding=self.cat(profile.task_backend_binding_id,TaskBackendBinding) if profile.task_backend_binding_id else None
        try:validate_binding(task,runtime,profile,io,binding,mode,recipe,preset)
        except BindingError as exc:raise Fault(409,exc.code,str(exc)) from exc
        return task,runtime,io,binding
    def get(self,coll,p,id_):
        item=coll.get((p,id_))
        if item is None:raise Fault(404,'NOT_FOUND','resource not visible')
        return item
    def refs_ready(self,p,refs):
        for r in refs:
            a=self.get(self.artifacts,p,r.artifact_id)
            if a.state!='READY' or a.sha256!=r.sha256 or a.size_bytes!=r.size_bytes:raise Fault(409,'ARTIFACT_NOT_READY','artifact state or fingerprint mismatch')
    def mutation(self,p,request,key,body,role,fn):
        if role=='viewer':raise Fault(403,'FORBIDDEN','developer role required')
        if not key or len(key)>128:raise Fault(400,'IDEMPOTENCY_KEY_REQUIRED','1..128 character Idempotency-Key required')
        identity=(p,request.method,request.url.path,key);h=digest(body)
        with self.lock:
            old=self.idem.get(identity)
            if old:
                if old[0]!=h:raise Fault(409,'IDEMPOTENCY_CONFLICT','key was used for another request')
                return old[1].model_copy(deep=True)
            result=fn();self.idem[identity]=(h,result.model_copy(deep=True));return result
    def plan(self,p,job,member,model):
        c=self.cat(member.compatibility_profile_id,CompatibilityProfile)
        if c.task_release_id!=member.task_release_id or Mode.EVALUATION not in c.supported_modes:raise Fault(409,'INCOMPATIBLE_PROFILE','member task/mode mismatch')
        runtime=self.cat(c.runtime_bundle_release_id,RuntimeBundleRelease)
        if model.manifest.io_profile_id!=c.io_profile_id:raise Fault(409,'INCOMPATIBLE_MODEL','IO mismatch')
        pairs=[x for x in self.catalog.values() if isinstance(x,EvaluationExecutionProfile) and x.status=='PUBLISHED'
            and x.compatibility_profile_id==c.release_id and x.policy_adapter_release_id==model.manifest.policy_adapter_release_id]
        if not pairs:raise Fault(409,'POLICY_EXECUTION_NOT_REGISTERED','no verified environment/policy pairing')
        if len(pairs)!=1:raise Fault(409,'POLICY_EXECUTION_AMBIGUOUS','resolve a unique published pairing before admission')
        execution=pairs[0]
        policy_binding=RemotePolicyBinding(model_id=model.model_id,model_manifest_sha256=digest(model.manifest),policy_epoch=uid('policyepoch'),
            runtime=self.cat(execution.policy_runtime_release_id,PolicyRuntimeRelease),
            adapter=self.cat(execution.policy_adapter_release_id,PolicyAdapterRelease),
            resources=self.cat(execution.policy_resource_profile_id,ResourceProfile),execution_profile=execution)

        task,runtime,io,binding=self.resolved_profile(c,Mode.EVALUATION)
        if task.task_kind!='NATIVE_TASK':raise Fault(409,'NATIVE_EVALUATION_REQUIRED','official benchmark route requires a native task')
        protocol=self.cat(member.evaluation_protocol_id,EvaluationProtocol)
        cm=CaseManifest.model_validate_json(self.trusted_blobs[protocol.case_manifest_ref.artifact_id][1])
        aid=uid('attempt')
        spec=RunSpec(run_id=job.job_id,project_id=p,member_id=member.member_id,shard_id=uid('shard'),attempt_id=aid,mode=Mode.EVALUATION,task=self.cat(c.task_release_id,TaskRelease),runtime=runtime,compatibility=c,io=self.cat(c.io_profile_id,IOProfile),resources=self.cat(c.resource_profile_id,ResourceProfile),protocol=protocol,cases=cm.cases,policy=policy_binding)
        policy_spec=PolicyWorkerSpec(project_id=p,run_id=spec.run_id,member_id=spec.member_id,shard_id=spec.shard_id,attempt_id=aid,
            environment_run_spec_sha256=digest(spec),binding=policy_binding,io=spec.io,model=model.manifest)
        return aid,{'project':p,'job_id':job.job_id,'spec':spec,'policy_spec':policy_spec,'digest':digest(spec),'lease':None,'generation':0,'finished':False}

    def live(self,aid,fence):
        a=self.attempts.get(aid)
        if not a:raise Fault(404,'NOT_FOUND','attempt')
        lease=a['lease']
        if not lease or fence!=lease.fence_token or lease.expires_at<=now():raise Fault(409,'STALE_FENCE','lease expired or superseded')
        job=self.jobs[(a['project'],a['job_id'])]
        if job.state in (JobState.CANCEL_REQUESTED,JobState.CANCELLED):raise Fault(409,'CANCELLED','commit barrier closed')
        if a['finished'] or job.state in (JobState.SUCCEEDED,JobState.PARTIALLY_SUCCEEDED,JobState.FAILED):raise Fault(409,'ATTEMPT_FINISHED','terminal state is immutable')
        return a

ERRORS={s:{'model':Problem,'description':'See docs/error_codes.md'} for s in (400,401,403,404,409,413,422,429,500,503)}
def create_app():
    app=FastAPI(title='Embodied platform control API',version='0.6.1',responses=ERRORS)
    store=Store();app.state.store=store
    @app.exception_handler(Fault)
    async def fault(request,exc):
        rid=request.headers.get('x-request-id',uid('req'))
        body=Problem(type='urn:embodied:error:'+exc.code,title=exc.code,status=exc.status,detail=exc.detail,instance=request.url.path,code=exc.code,request_id=rid,retryable=exc.status in (429,503))
        return JSONResponse(status_code=exc.status,content=body.model_dump(mode='json'),headers={'X-Request-ID':rid})
    @app.exception_handler(RequestValidationError)
    async def validation(request,exc):return await fault(request,Fault(422,'INVALID_ARGUMENT','; '.join('.'.join(map(str,e['loc']))+': '+e['msg'] for e in exc.errors())))
    prefix='/v1/projects/{project_id}'
    @app.get(prefix+'/catalog/{kind}',response_model=CatalogList,tags=['catalog'])
    def list_catalog(kind:Literal['tasks','runtimes','io-profiles','resource-profiles','compatibility-profiles','evaluation-protocols','benchmarks','algorithm-adapters','generation-recipes','training-presets','task-backend-bindings','policy-runtimes','evaluation-execution-profiles'],project_id:str,role=Depends(project_auth),limit:int=Query(50,ge=1,le=100),cursor:str|None=None):
        items=sorted((x for x in store.catalog.values() if x.kind==kind and x.status=='PUBLISHED'),key=lambda x:x.release_id)
        items=[x for x in items if not cursor or x.release_id>cursor]
        return CatalogList(items=items[:limit],next_cursor=items[limit-1].release_id if len(items)>limit else None)
    @app.get(prefix+'/catalog/{kind}/{release_id}',response_model=CatalogPublish,tags=['catalog'])
    def get_release(kind:str,release_id:str,project_id:str,role=Depends(project_auth)):
        item=store.cat(release_id)
        if item.kind!=kind:raise Fault(404,'NOT_FOUND','kind mismatch')
        return CatalogPublish(item=item)
    @app.post('/internal/v1/catalog:publish',response_model=CatalogPublish,status_code=201,tags=['internal'],dependencies=[Depends(worker_auth)])
    def publish(body:CatalogPublish):
        with store.lock:
            old=store.catalog.get(body.item.release_id)
            if old and digest(old)!=digest(body.item):raise Fault(409,'IMMUTABLE_RELEASE','new release_id required')
            if not body.item.is_mock:raise Fault(409,'EVIDENCE_REQUIRED','mock cannot certify a real runtime release')
            if body.item.status!='PUBLISHED':raise Fault(422,'INVALID_ARGUMENT','publish requires PUBLISHED')
            if isinstance(body.item,RuntimeBundleRelease):
                from embodied_contracts.generator_packages import validate_catalog_inventory,GeneratorPackageError
                runtimes=[x for x in store.catalog.values() if isinstance(x,RuntimeBundleRelease) and x.release_id!=body.item.release_id]
                try:validate_catalog_inventory(runtimes+[body.item])
                except GeneratorPackageError as e:raise Fault(409,e.code,str(e)) from e
            store.catalog[body.item.release_id]=body.item;return body
    @app.post(prefix+'/artifacts:prepare-upload',response_model=UploadGrant,status_code=201,tags=['artifacts'])
    def prepare(body:UploadRequest,request:Request,project_id:str,role=Depends(project_auth),idempotency_key:str=Header()):
        def run():
            aid=uid('artifact');a=ArtifactRecord(artifact_id=aid,project_id=project_id,state='UPLOADING',purpose=body.purpose,sha256=body.sha256,size_bytes=body.size_bytes);store.artifacts[(project_id,aid)]=a
            return UploadGrant(artifact=a,upload_url=f'{MOCK_BASE_URL}/mock/storage/{project_id}/{aid}',expires_at=now()+timedelta(minutes=15),required_headers={'Authorization':f'Bearer dev:{project_id}:developer'})
        return store.mutation(project_id,request,idempotency_key,body,role,run)
    @app.put('/mock/storage/{project_id}/{artifact_id}',include_in_schema=False)
    async def storage_put(request:Request,project_id:str,artifact_id:str,role=Depends(project_auth)):
        if role=='viewer':raise Fault(403,'FORBIDDEN','write denied')
        a=store.get(store.artifacts,project_id,artifact_id)
        if a.state!='UPLOADING':raise Fault(409,'ARTIFACT_IMMUTABLE','cannot replace completed artifact')
        data=await request.body()
        if len(data)>16777216:raise Fault(413,'PAYLOAD_TOO_LARGE','mock upload limit 16 MiB')
        store.bytes[(project_id,artifact_id)]=data;return Response(status_code=204)
    @app.get('/mock/storage/{project_id}/{artifact_id}',include_in_schema=False)
    def storage_get(project_id:str,artifact_id:str,role=Depends(project_auth)):
        store.get(store.artifacts,project_id,artifact_id);return Response(store.bytes[(project_id,artifact_id)],media_type='application/octet-stream')
    @app.post(prefix+'/artifacts/{artifact_id}:complete',response_model=ArtifactRecord,status_code=202,tags=['artifacts'])
    def complete(artifact_id:str,body:Empty,request:Request,project_id:str,role=Depends(project_auth),idempotency_key:str=Header()):
        def run():
            a=store.get(store.artifacts,project_id,artifact_id);data=store.bytes.get((project_id,artifact_id),b'')
            a.state='READY' if hashlib.sha256(data).hexdigest()==a.sha256 and len(data)==a.size_bytes else 'REJECTED';return a
        return store.mutation(project_id,request,idempotency_key,body,role,run)
    @app.get(prefix+'/artifacts/{artifact_id}',response_model=ArtifactRecord,tags=['artifacts'])
    def artifact(artifact_id:str,project_id:str,role=Depends(project_auth)):return store.get(store.artifacts,project_id,artifact_id)
    @app.post(prefix+'/artifacts/{artifact_id}:authorize-download',response_model=DownloadGrant,tags=['artifacts'])
    def download(artifact_id:str,project_id:str,role=Depends(project_auth)):
        a=store.get(store.artifacts,project_id,artifact_id)
        if a.state!='READY':raise Fault(409,'ARTIFACT_NOT_READY',a.state)
        return DownloadGrant(artifact=ArtifactRef(artifact_id=a.artifact_id,sha256=a.sha256,size_bytes=a.size_bytes),download_url=f'{MOCK_BASE_URL}/mock/storage/{project_id}/{artifact_id}',expires_at=now()+timedelta(minutes=15))
    @app.get(prefix+'/models',response_model=ModelList,tags=['models'])
    def models_list(project_id:str,role=Depends(project_auth),limit:int=Query(50,ge=1,le=100),cursor:str|None=None):
        items=sorted((x for (p,_),x in store.models.items() if p==project_id and (cursor is None or x.model_id>cursor)),key=lambda x:x.model_id)
        return ModelList(items=items[:limit],next_cursor=items[limit-1].model_id if len(items)>limit else None)
    @app.get(prefix+'/datasets',response_model=DatasetList,tags=['datasets'])
    def datasets_list(project_id:str,role=Depends(project_auth),limit:int=Query(50,ge=1,le=100),cursor:str|None=None):
        items=sorted((x for (p,_),x in store.datasets.items() if p==project_id and (cursor is None or x.dataset_id>cursor)),key=lambda x:x.dataset_id)
        return DatasetList(items=items[:limit],next_cursor=items[limit-1].dataset_id if len(items)>limit else None)
    @app.get(prefix+'/sessions',response_model=SessionList,tags=['sessions'])
    def sessions_list(project_id:str,role=Depends(project_auth),limit:int=Query(50,ge=1,le=100),cursor:str|None=None):
        items=sorted((x for (p,_),x in store.sessions.items() if p==project_id and (cursor is None or x.session_id>cursor)),key=lambda x:x.session_id)
        return SessionList(items=items[:limit],next_cursor=items[limit-1].session_id if len(items)>limit else None)
    @app.post(prefix+'/models',response_model=ModelRecord,status_code=202,tags=['models'])
    def model_create(body:ModelCreate,request:Request,project_id:str,role=Depends(project_auth),idempotency_key:str=Header()):
        def run():
            pa=store.cat(body.policy_adapter_release_id,PolicyAdapterRelease)
            if body.io_profile_id!=pa.io_profile_id or body.checkpoint_format not in pa.checkpoint_formats:raise Fault(409,'INCOMPATIBLE_MODEL','IO/format mismatch')
            refs=[body.weights,body.configuration]+([body.normalization] if body.normalization else []);store.refs_ready(project_id,refs)
            if body.checkpoint_format!='MOCK_JSON':raise Fault(409,'REAL_MODEL_VALIDATION_REQUIRED','no real model inference in this mock')
            m=ModelRecord(model_id=uid('model'),project_id=project_id,state='READY',manifest=body,mock_validation_only=True);store.models[(project_id,m.model_id)]=m;return m
        return store.mutation(project_id,request,idempotency_key,body,role,run)
    @app.get(prefix+'/models/{model_id}',response_model=ModelRecord,tags=['models'])
    def model(model_id:str,project_id:str,role=Depends(project_auth)):return store.get(store.models,project_id,model_id)
    def newjob(p,kind,total=0):return JobRecord(job_id=uid('job'),project_id=p,kind=kind,state=JobState.QUEUED,progress_completed=0,progress_total=total,attempt_ids=[],created_at=now())
    @app.post(prefix+'/evaluations',response_model=JobRecord,status_code=202,tags=['jobs'])
    def evaluation(body:EvalCreate,request:Request,project_id:str,role=Depends(project_auth),idempotency_key:str=Header()):
        def run():
            b=store.cat(body.benchmark_release_id,BenchmarkRelease);m=store.get(store.models,project_id,body.model_id)
            if m.state!='READY':raise Fault(409,'MODEL_NOT_READY',m.state)
            job=newjob(project_id,'EVALUATION');plans=[store.plan(project_id,job,member,m) for member in b.members]
            # No store mutations until all members have passed admission.
            for aid,a in plans:store.attempts[aid]=a;job.attempt_ids.append(aid);job.progress_total+=len(a['spec'].cases)
            store.jobs[(project_id,job.job_id)]=job;store.requests[job.job_id]=body;return job
        return store.mutation(project_id,request,idempotency_key,body,role,run)
    @app.post(prefix+'/generations',response_model=JobRecord,status_code=202,tags=['jobs'])
    def generation(body:GenerationCreate,request:Request,project_id:str,role=Depends(project_auth),idempotency_key:str=Header()):
        def run():
            r=store.cat(body.generation_recipe_id,GenerationRecipe);c=store.cat(body.compatibility_profile_id,CompatibilityProfile)
            task,runtime,io,binding=store.resolved_profile(c,Mode.GENERATION,recipe=r)
            if r.method=='DEMO_AUGMENT':
                if not body.source_dataset_id:raise Fault(409,'SOURCE_DATA_REQUIRED','augmentation requires source dataset')
                d=store.get(store.datasets,project_id,body.source_dataset_id)
                if d.state!='READY' or d.task_release_id!=r.task_release_id or d.split=='TEST':raise Fault(409,'SOURCE_DATA_INCOMPATIBLE','dataset is unavailable, wrong task, or TEST split')
                if not set(r.source_required_fields)<=set(d.available_fields) or r.release_id not in d.augmentation_ready_recipe_ids:raise Fault(409,'SOURCE_FIELDS_MISSING','source is not qualified for this recipe')
                try:validate_source_transfer(r,d,binding)
                except BindingError as exc:raise Fault(409,exc.code,str(exc)) from exc
            elif body.source_dataset_id:raise Fault(422,'INVALID_ARGUMENT','SCRIPT_PLANNER must not supply a source dataset')
            j=newjob(project_id,'GENERATION',body.target_accepted_episodes);j.dataset_id=uid('dataset')
            aid=uid('attempt')
            spec=RunSpec(run_id=j.job_id,project_id=project_id,member_id='generation',shard_id=uid('shard'),
                attempt_id=aid,mode=Mode.GENERATION,task=task,runtime=runtime,compatibility=c,io=io,
                resources=store.cat(c.resource_profile_id,ResourceProfile),generation=body,recipe=r,task_backend_binding=binding)
            provenance=ExecutionProvenance(task_release_id=task.release_id,compatibility_profile_id=c.release_id,
                runtime_bundle_release_id=runtime.release_id,task_backend_binding_id=binding.release_id if binding else None,
                backend=runtime.backend,io_profile_id=io.release_id,controller_profile_id=c.controller_profile_id,
                run_spec_sha256=digest(spec),generation_recipe_id=r.release_id,generator_id=r.generator_id,
                source_binding_id=d.execution_provenance.task_backend_binding_id if body.source_dataset_id and d.execution_provenance else None,
                retarget_adapter_id=r.retarget_adapter_id)
            d=DatasetManifest(dataset_id=j.dataset_id,project_id=project_id,state='BUILDING',
                storage_format_id='internal.episode_shard.v2',task_release_id=r.task_release_id,io_profile_id=c.io_profile_id,
                source_dataset_ids=[body.source_dataset_id] if body.source_dataset_id else [],source_family_ids=[],split='TRAIN',
                accepted_episodes=0,shard_refs=[],provenance_run_ids=[j.job_id],execution_provenance=provenance)
            # Mock plans real-shaped work, but it does not run a robot/generator or publish fake READY data.
            store.attempts[aid]={'project':project_id,'job_id':j.job_id,'spec':spec,'digest':digest(spec),'lease':None,'generation':0,'finished':False}
            j.attempt_ids.append(aid);store.jobs[(project_id,j.job_id)]=j;store.requests[j.job_id]=body;store.datasets[(project_id,d.dataset_id)]=d
            return j
        return store.mutation(project_id,request,idempotency_key,body,role,run)
    @app.post(prefix+'/datasets:import',response_model=JobRecord,status_code=202,tags=['datasets'])
    def import_data(body:ImportCreate,request:Request,project_id:str,role=Depends(project_auth),idempotency_key:str=Header()):
        def run():
            store.refs_ready(project_id,[body.source]);store.cat(body.task_release_id,TaskRelease);store.cat(body.io_profile_id,IOProfile)
            j=newjob(project_id,'DATASET_IMPORT',1);j.dataset_id=uid('dataset');store.jobs[(project_id,j.job_id)]=j;store.requests[j.job_id]=body
            d=DatasetManifest(dataset_id=j.dataset_id,project_id=project_id,state='BUILDING',task_release_id=body.task_release_id,io_profile_id=body.io_profile_id,source_dataset_ids=[],source_family_ids=[],split='TRAIN',accepted_episodes=0,shard_refs=[],provenance_run_ids=[j.job_id]);store.datasets[(project_id,d.dataset_id)]=d;return j
        return store.mutation(project_id,request,idempotency_key,body,role,run)
    @app.get(prefix+'/datasets/{dataset_id}/manifest',response_model=DatasetManifest,tags=['datasets'])
    def dataset(dataset_id:str,project_id:str,role=Depends(project_auth)):return store.get(store.datasets,project_id,dataset_id)
    @app.get(prefix+'/jobs',response_model=JobList,tags=['jobs'])
    def jobs(project_id:str,role=Depends(project_auth),limit:int=Query(50,ge=1,le=100),cursor:str|None=None):
        items=sorted((x for (p,_),x in store.jobs.items() if p==project_id and (cursor is None or x.job_id>cursor)),key=lambda x:x.job_id)
        return JobList(items=items[:limit],next_cursor=items[limit-1].job_id if len(items)>limit else None)
    @app.get(prefix+'/jobs/{job_id}',response_model=JobRecord,tags=['jobs'])
    def job_get(job_id:str,project_id:str,role=Depends(project_auth)):return store.get(store.jobs,project_id,job_id)
    @app.post(prefix+'/jobs/{job_id}:cancel',response_model=JobRecord,status_code=202,tags=['jobs'])
    def cancel(job_id:str,body:Empty,request:Request,project_id:str,role=Depends(project_auth),idempotency_key:str=Header()):
        def run():
            j=store.get(store.jobs,project_id,job_id)
            if j.state not in (JobState.SUCCEEDED,JobState.PARTIALLY_SUCCEEDED,JobState.FAILED,JobState.CANCELLED):j.state=JobState.CANCEL_REQUESTED
            return j
        return store.mutation(project_id,request,idempotency_key,body,role,run)
    @app.get(prefix+'/jobs/{job_id}/report',response_model=EvaluationReport,tags=['reports'])
    def report(job_id:str,project_id:str,role=Depends(project_auth)):
        job=store.get(store.jobs,project_id,job_id)
        if job.kind!='EVALUATION':raise Fault(409,'WRONG_JOB_KIND','evaluation report only')
        bench=store.cat(store.requests[job_id].benchmark_release_id,BenchmarkRelease);members=[];numerator=0.;denominator=0.;validtotal=0
        for member in bench.members:
            specs=[store.attempts[a]['spec'] for a in job.attempt_ids if store.attempts[a]['spec'].member_id==member.member_id];planned=len(specs[0].cases)
            rr=[v['result'] for k,v in store.results.items() if k[0]==job_id and k[1]==member.member_id];valid=len(rr);success=sum(x.outcome=='SUCCESS' for x in rr);rate=success/valid if valid else None
            members.append(MemberReport(member_id=member.member_id,compatibility_profile_id=member.compatibility_profile_id,planned=planned,valid=valid,success=success,policy_errors=sum(x.outcome=='POLICY_ERROR' for x in rr),coverage=valid/planned,task_success_rate=rate));validtotal+=valid
            if valid:numerator+=member.weight*rate;denominator+=member.weight
        coverage=validtotal/job.progress_total if job.progress_total else 0.;full=coverage==1.;score=numerator/denominator if denominator else None
        return EvaluationReport(job_id=job_id,state=job.state,members=members,preliminary_score=score,complete_score=score if full else None,coverage=coverage,eligible_for_comparison=False,mock_result=True)
    @app.post(prefix+'/sessions',response_model=SessionRecord,status_code=202,tags=['sessions'])
    def session_create(body:SessionCreate,request:Request,project_id:str,role=Depends(project_auth),idempotency_key:str=Header()):
        def run():
            c=store.cat(body.compatibility_profile_id,CompatibilityProfile)
            if Mode.SESSION not in c.supported_modes:raise Fault(409,'MODE_UNSUPPORTED','profile is not a session profile')
            preset=store.cat(body.training_preset_id,TrainingPreset)
            if c.release_id not in preset.compatibility_profile_ids or c.task_release_id!=preset.task_release_id:raise Fault(409,'PRESET_NOT_AUTHORIZED','unknown or incompatible training preset')
            task,runtime,io,task_binding=store.resolved_profile(c,Mode.SESSION,preset=preset)
            used=sum(s.spec.num_envs for (p,_),s in store.sessions.items() if p==project_id and s.state not in (SessionState.CLOSED,SessionState.EXPIRED,SessionState.FAILED))
            if used+body.num_envs>32:raise Fault(429,'QUOTA_EXCEEDED','mock active-env quota = 32')
            width=min(body.preferred_envs_per_shard,store.cat(c.resource_profile_id,ResourceProfile).envs_per_shard)
            shards=[SessionShard(shard_id=uid('shard'),worker_epoch=uid('epoch'),num_envs=min(width,body.num_envs-i),state='READY') for i in range(0,body.num_envs,width)]
            s=SessionRecord(session_id=uid('session'),project_id=project_id,state=SessionState.READY,spec=body,shards=shards,lease_expires_at=now()+timedelta(seconds=min(body.lease_seconds,body.max_wall_seconds)),hard_deadline=now()+timedelta(seconds=body.max_wall_seconds))
            plans={}
            for shard in shards:
                spec=RunSpec(run_id=s.session_id,project_id=project_id,member_id='training',shard_id=shard.shard_id,
                    attempt_id=uid('attempt'),mode=Mode.SESSION,task=task,runtime=runtime,compatibility=c,io=io,
                    resources=store.cat(c.resource_profile_id,ResourceProfile),session=body,training_preset=preset,
                    session_id=s.session_id,worker_epoch=shard.worker_epoch,task_backend_binding=task_binding)
                plans[(project_id,s.session_id,shard.shard_id)]=spec
            store.sessions[(project_id,s.session_id)]=s;store.session_specs.update(plans)
            return s
        return store.mutation(project_id,request,idempotency_key,body,role,run)
    @app.get(prefix+'/sessions/{session_id}',response_model=SessionRecord,tags=['sessions'])
    def session_get(session_id:str,project_id:str,role=Depends(project_auth)):return store.get(store.sessions,project_id,session_id)
    @app.post(prefix+'/sessions/{session_id}:connection',response_model=ConnectionGrant,tags=['sessions'])
    def connection(session_id:str,project_id:str,role=Depends(project_auth)):
        if role=='viewer':raise Fault(403,'FORBIDDEN','developer role required for actuation')
        s=store.get(store.sessions,project_id,session_id)
        if s.state not in (SessionState.READY,SessionState.RUNNING) or s.lease_expires_at<=now():raise Fault(409,'SESSION_NOT_READY','session is not active')
        return ConnectionGrant(session_id=session_id,shards=[ShardConnection(shard_id=x.shard_id,worker_epoch=x.worker_epoch,endpoint=f'127.0.0.1:{MOCK_GRPC_PORT}',server_name='localhost',bearer_token='dev-data',expires_at=s.lease_expires_at,tls_required=False) for x in s.shards])
    @app.post(prefix+'/sessions/{session_id}:renew',response_model=SessionRecord,tags=['sessions'])
    def renew(session_id:str,body:RenewRequest,request:Request,project_id:str,role=Depends(project_auth),idempotency_key:str=Header()):
        def run():
            s=store.get(store.sessions,project_id,session_id)
            if s.state not in (SessionState.READY,SessionState.RUNNING) or s.lease_expires_at<=now():raise Fault(409,'SESSION_EXPIRED','cannot resurrect expired session')
            s.lease_expires_at=min(s.hard_deadline,now()+timedelta(seconds=body.lease_seconds));return s
        return store.mutation(project_id,request,idempotency_key,body,role,run)
    @app.post(prefix+'/sessions/{session_id}:close',response_model=SessionRecord,status_code=202,tags=['sessions'])
    def close_session(session_id:str,body:Empty,request:Request,project_id:str,role=Depends(project_auth),idempotency_key:str=Header()):
        def run():
            s=store.get(store.sessions,project_id,session_id)
            if s.state not in (SessionState.CLOSED,SessionState.EXPIRED,SessionState.FAILED):s.state=SessionState.DRAINING
            return s
        return store.mutation(project_id,request,idempotency_key,body,role,run)
    @app.get('/internal/v1/attempts/{attempt_id}/run-spec',response_model=RunSpec,tags=['internal'],dependencies=[Depends(worker_auth)])
    def get_spec(attempt_id:str):
        if attempt_id not in store.attempts:raise Fault(404,'NOT_FOUND','attempt')
        return store.attempts[attempt_id]['spec']
    @app.get('/internal/v1/attempts/{attempt_id}/policy-spec',response_model=PolicyWorkerSpec,tags=['internal'],dependencies=[Depends(policy_worker_auth)])
    def get_policy_spec(attempt_id:str):
        a=store.attempts.get(attempt_id)
        if not a:raise Fault(404,'NOT_FOUND','attempt')
        if 'policy_spec' not in a:raise Fault(409,'POLICY_NOT_APPLICABLE','no inference service for generation or training')
        return a['policy_spec']
    @app.post('/internal/v1/attempts/{attempt_id}/policy:connection',response_model=PolicyConnectionGrant,tags=['internal'],dependencies=[Depends(worker_auth)])
    def policy_connection(attempt_id:str,body:PolicyConnectionRequest):
        a=store.live(attempt_id,body.fence_token)
        if a['spec'].mode!=Mode.EVALUATION:raise Fault(409,'POLICY_NOT_APPLICABLE','no inference service')
        # Development grant only. Production waits for the exact Pod/epoch readiness,
        # mints a token bound to instance+lease generation and uses a scoped DNS name.
        return PolicyConnectionGrant(endpoint='127.0.0.1:'+os.environ.get('MOCK_POLICY_PORT','50052'),server_name='localhost',
            bearer_token='dev-policy',expires_at=a['lease'].expires_at,tls_required=False,
            identity=PolicyResultIdentity.from_binding(a['spec'].policy),environment_run_spec_sha256=a['digest'])
    @app.post('/internal/v1/attempts/{attempt_id}/policy/artifacts/{artifact_id}:authorize-download',response_model=DownloadGrant,tags=['internal'],dependencies=[Depends(policy_worker_auth)])
    def policy_artifact(attempt_id:str,artifact_id:str,body:PolicyArtifactRequest):
        a=store.attempts.get(attempt_id)
        if not a or 'policy_spec' not in a:raise Fault(404,'NOT_FOUND','policy work')
        spec=a['policy_spec'];job=store.jobs[(a['project'],a['job_id'])]
        if a['finished'] or job.state in (JobState.CANCEL_REQUESTED,JobState.CANCELLED,JobState.FAILED,JobState.SUCCEEDED,JobState.PARTIALLY_SUCCEEDED):
            raise Fault(409,'POLICY_WORK_CLOSED','policy work is no longer active')
        if body.policy_epoch!=spec.binding.policy_epoch or body.environment_run_spec_sha256!=a['digest']:
            raise Fault(409,'POLICY_IDENTITY_MISMATCH','policy work identity mismatch')
        m=spec.model;refs=[m.weights,m.configuration]+([m.normalization] if m.normalization else [])+[spec.binding.adapter.config_schema_ref]
        ref=next((x for x in refs if x.artifact_id==artifact_id),None)
        if ref is None:raise Fault(403,'FORBIDDEN','only frozen model/adapter inputs are visible to policy')
        store.refs_ready(a['project'],[ref])
        return DownloadGrant(artifact=ref,download_url=f'{MOCK_BASE_URL}/mock/storage/{a["project"]}/{artifact_id}',expires_at=now()+timedelta(minutes=5))
    @app.post('/internal/v1/attempts/{attempt_id}:claim',response_model=LeaseGrant,tags=['internal'],dependencies=[Depends(worker_auth)])
    def claim(attempt_id:str,body:ClaimRequest):
        with store.lock:
            if attempt_id not in store.attempts:raise Fault(404,'NOT_FOUND','attempt')
            a=store.attempts[attempt_id]
            if a['digest']!=body.run_spec_sha256:raise Fault(409,'RUN_SPEC_MISMATCH','unexpected fingerprint')
            job=store.jobs[(a['project'],a['job_id'])]
            if a['finished'] or job.state in (JobState.CANCEL_REQUESTED,JobState.CANCELLED,JobState.SUCCEEDED,JobState.PARTIALLY_SUCCEEDED,JobState.FAILED):raise Fault(409,'JOB_NOT_RUNNABLE',job.state)
            lease=a['lease']
            if lease and lease.expires_at>now():
                if lease.instance_id!=body.instance_id:raise Fault(409,'LEASE_HELD','another instance owns this attempt')
                return lease
            a['generation']+=1;spec=a['spec']
            pending=[c for c in spec.cases if (spec.run_id,spec.member_id,spec.compatibility.release_id,c.case_id,c.repeat_id) not in store.results]
            lease=LeaseGrant(attempt_id=attempt_id,instance_id=body.instance_id,fence_token=uid('fence'),lease_generation=a['generation'],expires_at=now()+timedelta(seconds=90),pending_cases=pending);a['lease']=lease;job.state=JobState.RUNNING;return lease
    @app.post('/internal/v1/attempts/{attempt_id}:heartbeat',response_model=LeaseGrant,tags=['internal'],dependencies=[Depends(worker_auth)])
    def heartbeat(attempt_id:str,body:HeartbeatRequest):
        with store.lock:
            a=store.live(attempt_id,body.fence_token);a['lease'].expires_at=now()+timedelta(seconds=90);return a['lease']
    @app.post('/internal/v1/attempts/{attempt_id}/results:commit',response_model=CommitReceipt,tags=['internal'],dependencies=[Depends(worker_auth)])
    def commit(attempt_id:str,body:CommitRequest):
        with store.lock:
            a=store.live(attempt_id,body.fence_token);spec=a['spec'];r=body.result
            if body.run_spec_sha256!=a['digest']:raise Fault(409,'RUN_SPEC_MISMATCH','commit fingerprint')
            if (r.run_id,r.member_id,r.compatibility_profile_id)!=(spec.run_id,spec.member_id,spec.compatibility.release_id) or (r.case_id,r.repeat_id) not in [(c.case_id,c.repeat_id) for c in spec.cases]:raise Fault(409,'CASE_NOT_ASSIGNED','result is outside attempt assignment')
            if spec.mode!=Mode.EVALUATION or r.policy_identity!=PolicyResultIdentity.from_binding(spec.policy):
                raise Fault(409,'POLICY_IDENTITY_MISMATCH','result policy does not match frozen inference binding')
            store.refs_ready(a['project'],r.artifact_refs)
            key=(r.run_id,r.member_id,r.compatibility_profile_id,r.case_id,r.repeat_id);h=digest(r);old=store.results.get(key)
            if old:
                if old['digest']!=h:raise Fault(409,'RESULT_CONFLICT','logical key already has a different accepted result')
                return CommitReceipt(logical_result_id=old['id'],already_committed=True)
            rid=uid('result');store.results[key]={'id':rid,'result':r,'digest':h};store.jobs[(a['project'],a['job_id'])].progress_completed+=1
            return CommitReceipt(logical_result_id=rid,already_committed=False)
    @app.post('/internal/v1/attempts/{attempt_id}:finish',response_model=Ack,tags=['internal'],dependencies=[Depends(worker_auth)])
    def finish(attempt_id:str,body:FinishRequest):
        with store.lock:
            old=store.attempts.get(attempt_id)
            if old and old.get('finish_digest')==digest(body):return Ack()
            if old and old['finished']:raise Fault(409,'ATTEMPT_FINISHED','terminal finish result is immutable')
            if old and body.dataset_manifest is not None and old['spec'].mode!=Mode.GENERATION:raise Fault(422,'INVALID_ARGUMENT','evaluation must not carry dataset_manifest')
            a=store.live(attempt_id,body.fence_token);j=store.jobs[(a['project'],a['job_id'])]
            if a['spec'].mode==Mode.GENERATION and body.outcome=='COMPLETED':
                raise Fault(409,'REAL_GENERATION_REQUIRED','mock does not validate or publish generated robot data')
            if body.outcome=='COMPLETED':
                spec=a['spec']
                if any((spec.run_id,spec.member_id,spec.compatibility.release_id,c.case_id,c.repeat_id) not in store.results for c in spec.cases):raise Fault(409,'RESULTS_INCOMPLETE','missing assigned results')
                a['finished']=True
                if all(store.attempts[x]['finished'] for x in j.attempt_ids):j.state=JobState.SUCCEEDED
            else:
                a['finished']=True;j.error_code=body.error_code or body.outcome.lower();j.state=JobState.PARTIALLY_SUCCEEDED if j.progress_completed else JobState.FAILED
            a['finish_digest']=digest(body)
            return Ack()
    @app.get('/internal/v1/attempts/{attempt_id}/results/{case_id}/{repeat_id}',response_model=AcceptedEpisode,tags=['internal'],dependencies=[Depends(worker_auth)])
    def accepted_episode(attempt_id:str,case_id:str,repeat_id:int):
        a=store.attempts.get(attempt_id)
        if not a:raise Fault(404,'NOT_FOUND','attempt')
        spec=a['spec'];key=(spec.run_id,spec.member_id,spec.compatibility.release_id,case_id,repeat_id)
        if (case_id,repeat_id) not in [(c.case_id,c.repeat_id) for c in spec.cases]:raise Fault(404,'NOT_FOUND','case not assigned')
        old=store.results.get(key)
        if not old:raise Fault(404,'RESULT_NOT_COMMITTED','no accepted result')
        return AcceptedEpisode(logical_result_id=old['id'],result_sha256=old['digest'],result=old['result'])
    @app.post('/internal/v1/attempts/{attempt_id}/artifacts:prepare-upload',response_model=UploadGrant,status_code=201,tags=['internal'],dependencies=[Depends(worker_auth)])
    def worker_upload(attempt_id:str,body:WorkerArtifactPrepare,request:Request,idempotency_key:str=Header()):
        a=store.live(attempt_id,body.fence_token);p=a['project'];u=body.upload
        if u.purpose not in ('RESULT','DATA_SHARD'):raise Fault(403,'FORBIDDEN','worker artifact purpose restricted')
        def run():
            aid=uid('artifact');record=ArtifactRecord(artifact_id=aid,project_id=p,state='UPLOADING',purpose=u.purpose,sha256=u.sha256,size_bytes=u.size_bytes);store.artifacts[(p,aid)]=record
            return UploadGrant(artifact=record,upload_url=f'{MOCK_BASE_URL}/mock/storage/{p}/{aid}',expires_at=now()+timedelta(minutes=15),required_headers={'Authorization':f'Bearer dev:{p}:developer'})
        return store.mutation(p,request,idempotency_key,body,'worker',run)
    @app.post('/internal/v1/attempts/{attempt_id}/artifacts/{artifact_id}:complete',response_model=ArtifactRecord,status_code=202,tags=['internal'],dependencies=[Depends(worker_auth)])
    def worker_complete(attempt_id:str,artifact_id:str,body:WorkerArtifactComplete,request:Request,idempotency_key:str=Header()):
        a=store.live(attempt_id,body.fence_token);p=a['project']
        def run():
            item=store.get(store.artifacts,p,artifact_id)
            if item.purpose not in ('RESULT','DATA_SHARD'):raise Fault(403,'FORBIDDEN','not a worker output')
            raw=store.bytes.get((p,artifact_id),b'');item.state='READY' if hashlib.sha256(raw).hexdigest()==item.sha256 and len(raw)==item.size_bytes else 'REJECTED';return item
        return store.mutation(p,request,idempotency_key,body,'worker',run)
    @app.post('/internal/v1/attempts/{attempt_id}/artifacts/{artifact_id}:authorize-download',response_model=DownloadGrant,tags=['internal'],dependencies=[Depends(worker_auth)])
    def worker_download(attempt_id:str,artifact_id:str,body:WorkerArtifactComplete):
        a=store.live(attempt_id,body.fence_token);p=a['project']
        # Every allowed artifact_id must actually occur in the frozen spec.
        def ids(x):
            found=set()
            if isinstance(x,dict):
                if 'artifact_id' in x:found.add(x['artifact_id'])
                for v in x.values():found|=ids(v)
            elif isinstance(x,list):
                for v in x:found|=ids(v)
            return found
        if artifact_id not in ids(a['spec'].model_dump(mode='json')):raise Fault(403,'FORBIDDEN','artifact is not in RunSpec')
        item=store.get(store.artifacts,p,artifact_id)
        if item.state!='READY':raise Fault(409,'ARTIFACT_NOT_READY',item.state)
        return DownloadGrant(artifact=ArtifactRef(artifact_id=item.artifact_id,sha256=item.sha256,size_bytes=item.size_bytes),download_url=f'{MOCK_BASE_URL}/mock/storage/{p}/{artifact_id}',expires_at=now()+timedelta(minutes=15))
    return app
app=create_app()
