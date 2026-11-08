const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source=fs.readFileSync(path.join(__dirname,'polling.test.cjs'),'utf8'),moduleHarness={exports:{}}
const prefix=source.slice(0,source.indexOf("test('")).replace("if (dependency === './api')", "if (['./libero-task-state','./protocol-plan-types','./protocol-plan-status','./external-models'].includes(dependency)) return load(dependency.slice(2)+'.ts'); if (dependency === './ProtocolExecutionPanel') return load('ProtocolExecutionPanel.tsx'); if (dependency === './api')").replace('scrollTo() {},','scrollTo() {}, confirm() {return false},').replace('const context = {','const context = {crypto: {randomUUID: () => "request-key"},')
vm.runInNewContext(prefix+'\nmodule.exports={harness,nodes,text,find,loadState:()=>{}};',{require,module:moduleHarness,__dirname,setImmediate,AbortController,URLSearchParams,Event,console})
const {harness,nodes,text,find}=moduleHarness.exports
const nav=values=>new URLSearchParams(values)
const control=(h,type,label)=>nodes(h.tree).find(n=>n?.type===type&&n.props['aria-label']===label)
const button=(h,label)=>nodes(h.tree).find(n=>n?.type==='button'&&text(n).replace(/\s/g,'')===label.replace(/\s/g,''))
const model={id:'fixed-model',name:'Model',algorithm:'pi05-libero',model_kind:'vision_language_action',status:'READY'}
const plan={id:'plan',name:'Saved plan',created_at:'2026-11-03T00:00:00Z',archived:false,binding:{catalog_status:'current',planner_status:'current'},plan:{protocol:{id:'libero-full130-platform-adapter.v2',sha256:'protocol-hash'},classification:'custom',reference_selected_cases:50,protocol_expected_cases:6500,requested_cases:2,requested_base_tasks:1,deviations:[]}}
const opts={models:[model],defaults:{capture:true},supported_protocol_ids:['libero-full130-platform-adapter.v2']}
const binding={plan_id:'plan',model_id:model.id,model_name:model.name,capture:true,status:'READY',reasons:[],requested_cases:2,effective_case_denominator:2,runnable_cases:2,blocked_cases:0,protocol:plan.plan.protocol,plan_sha256:'plan-hash',case_set_sha256:'cases-hash',classification:'custom',execution_available:true}
const execution={...binding,id:'execution',created_at:'2026-11-03T00:00:00Z',started:false,can_resume:false,counts:{},progress:{completed_cases:0,finished_cases:0,successes:0,denominator:2,coverage:0,success_rate:null}}
const leafPlan={id:'plan',name:plan.name,archived:false,protocolId:plan.plan.protocol.id,classification:'custom'}
async function creator(onSaved=()=>{}, options=opts, selectedPlan=plan) {
 const h=harness('LiberoTasksWorkspace.tsx',{active:true,navigation:nav({page:'new',plan:'plan',model:model.id}),onSaved,routeHash:'#/evaluation/libero?page=new&plan=plan&model='+model.id},undefined,'LiberoTaskCreator')
 find(h,'/protocol-plans?offset=0&limit=20&archived=false')[0].resolve({items:[selectedPlan],total:1});find(h,'/protocol-plans/plan')[0].resolve(selectedPlan);find(h,'/protocol-executions/options')[0].resolve(options);await h.flush();return h
}

test('Libero fixed model choices exclude repeated registrations and native profiles for other tasks',async()=>{
 const current=[model,{...model,id:'groot',algorithm:'groot17-libero10'},{...model,id:'oft',algorithm:'oft-libero10'}]
 const history=Array.from({length:18},(_,i)=>({...current[i%3],id:'old-'+i}))
 const h=await creator(undefined,{...opts,models:[{...model,id:'validating',status:'VALIDATING'},...current,...history,{...model,id:'dual',execution_profile:'robotwin-aloha-agilex-joint.v1'},{...model,id:'mobile',execution_profile:'robocasa-pandaomron-pi05.v1'}]})
 const options=nodes(control(h,'select','Libero 模型版本')).filter(n=>n?.type==='option'&&n.props.value&&!n.props.disabled)
 assert.deepEqual(Array.from(options,n=>n.props.value),current.map(item=>item.id))
 assert.equal(control(h,'select','Libero 模型版本').props.value,model.id);h.unmount()
})

test('historical model deep links cannot silently switch identity or create a new task',async()=>{
 const h=await creator(undefined,{...opts,models:[{...model,id:'new-model'},model]})
 const select=control(h,'select','Libero 模型版本')
 assert.equal(select.props.value,model.id)
 assert.equal(nodes(select).find(n=>n?.type==='option'&&n.props.value===model.id).props.disabled,true)
 assert.match(text(h.tree),/指定版本不在当前可选版本中/)
 assert.equal(button(h,'下一步：检查资格').props.disabled,true)
 select.props.onChange({target:{value:'new-model'}});await h.flush()
 assert.equal(control(h,'select','Libero 模型版本').props.value,'new-model')
 assert.equal(button(h,'下一步：检查资格').props.disabled,false)
 assert.equal(h.requests.some(request=>request.init.method==='POST'),false);h.unmount()
})
const stateModule={exports:{}}
vm.runInNewContext(require('../node_modules/typescript').transpileModule(fs.readFileSync(path.join(__dirname,'../src/libero-task-state.ts'),'utf8'),{compilerOptions:{module:1,target:9}}).outputText,{exports:stateModule.exports,URLSearchParams})
test('Libero routes support fixed tasks and retired quick links cannot open a quick runner',()=>{
 const page=stateModule.exports.liberoTaskPage
 for(const [values,expected]of [[{},'list'],[{model:'m'},'new'],[{plan:'p'},'new'],[{execution:'e',plan:'p'},'detail'],[{benchmark:'robotwin',model:'m'},'new'],[{page:'quick'},'list'],[{page:'quick',model:'m'},'list'],[{page:'list',model:'m'},'list']])assert.equal(page(nav(values)),expected)
})
test('task list uses exact server pagination without loading models or cases',async()=>{
 const h=harness('LiberoTasksWorkspace.tsx',{active:true,navigation:nav({})})
 assert.equal(h.requests.length,1);assert.equal(h.requests[0].url,'/protocol-executions?offset=0&limit=20')
 h.requests[0].resolve({items:[execution],total:21});await h.flush();assert.match(text(h.tree),/Model/)
 button(h,'下一页任务').props.onClick();await h.flush();assert.match(h.hash,/offset=20/);h.unmount()
})
test('task list errors are distinct from empty records and hidden workspace stops reads',async()=>{
 const h=harness('LiberoTasksWorkspace.tsx',{active:true,navigation:nav({})})
 h.requests[0].reject('offline');await h.flush();assert.match(text(h.tree),/任务目录读取失败/);assert.doesNotMatch(text(h.tree),/尚无任务记录/)
 h.update({active:false});assert.equal(h.requests[0].init.signal.aborted,true);await h.advance(20000);assert.equal(h.requests.length,1);h.unmount()
})
test('record-only deep link resolves exact plan while explicit mismatches are blocked',async()=>{
 const h=harness('LiberoTasksWorkspace.tsx',{active:true,navigation:nav({execution:'execution'})})
 h.requests[0].resolve(execution);await h.flush();assert.equal(nodes(h.tree).find(n=>n?.type?.name==='ProtocolExecutionWorkspace').props.planId,'plan')
 h.update({navigation:nav({execution:'execution',plan:'other'})});assert.match(text(h.tree),/指定执行不属于链接中的固定方案/);assert.equal(nodes(h.tree).some(n=>n?.type?.name==='ProtocolExecutionWorkspace'),false);h.unmount()
})
test('three-step creation checks before saving and never starts the task',async()=>{
 let saved;const h=await creator(value=>{saved=value})
 assert.equal(button(h,'下一步：检查资格').props.disabled,false);button(h,'下一步：检查资格').props.onClick();await h.flush()
 assert.equal(h.requests.some(r=>r.init.method==='POST'),false)
 button(h,'检查执行资格').props.onClick();await h.flush();const request=find(h,'/protocol-executions/preview')[0];assert.equal(JSON.parse(request.init.body).model_id,model.id)
 request.resolve(binding);await h.flush();button(h,'下一步：确认创建').props.onClick();await h.flush();button(h,'创建任务记录').props.onClick();await h.flush()
 const save=find(h,'/protocol-executions')[0];assert.equal(save.init.headers['Idempotency-Key'],'request-key');save.resolve(execution);await h.flush();assert.equal(saved.id,'execution');assert.equal(h.requests.some(r=>r.url.endsWith('/execute')),false);h.unmount()
})
test('hiding a creation cancels a late qualification response without advancing the draft',async()=>{
 const h=await creator();button(h,'下一步：检查资格').props.onClick();await h.flush();button(h,'检查执行资格').props.onClick();await h.flush()
 const request=find(h,'/protocol-executions/preview')[0];h.update({active:false});assert.equal(request.init.signal.aborted,true);request.resolve(binding);await h.flush();assert.equal(button(h,'下一步：确认创建').props.disabled,true);h.unmount()
})
test('changing selected model invalidates old qualification and cancels pending creation',async()=>{
 const h=await creator();button(h,'下一步：检查资格').props.onClick();await h.flush();button(h,'检查执行资格').props.onClick();await h.flush()
 const request=find(h,'/protocol-executions/preview')[0];h.update({navigation:nav({page:'new',plan:'plan',model:'different'})});assert.equal(request.init.signal.aborted,true);request.resolve(binding);await h.flush();assert.equal(button(h,'下一步：检查资格').props.disabled,true);h.unmount()
})
test('creator requires current fixed identity and never silently chooses another explicit model',async()=>{
 const h=await creator();h.update({navigation:nav({page:'new',plan:'plan',model:'missing'})});await h.flush();assert.equal(control(h,'select','Libero 模型版本').props.value,'missing');assert.equal(button(h,'下一步：检查资格').props.disabled,true);h.unmount()
 const old=await creator();old.update({active:false});old.update({active:true});find(old,'/protocol-plans/plan').at(-1).resolve({...plan,binding:{catalog_status:'changed',planner_status:'current'}});await old.flush();assert.equal(button(old,'下一步：检查资格').props.disabled,true);assert.match(text(old.tree),/身份已变化/);old.unmount()
})
test('detail reads cases only on the cases tab and cancels their read when leaving',async()=>{
 const changes=[];const h=harness('ProtocolExecutionPanel.tsx',{active:true,plan:leafPlan,navigation:nav({execution:'execution'}),onNavigate:p=>changes.push(p)})
 assert.equal(h.requests.length,2);find(h,'/protocol-executions/options?plan_id=plan')[0].resolve(opts);find(h,'/protocol-executions/execution')[0].resolve(execution);await h.flush();assert.equal(h.requests.some(r=>r.url.includes('/cases')),false)
 button(h,'案例与结果').props.onClick();await h.flush();assert.equal(changes[0].execution,'execution');assert.equal(changes[0].plan,'plan')
 h.update({navigation:nav({execution:'execution',area:'cases'})});const cases=find(h,'/protocol-executions/execution/cases?offset=0&limit=25')[0];assert.ok(cases)
 h.update({navigation:nav({execution:'execution',area:'run'})});assert.equal(cases.init.signal.aborted,true);h.unmount()
})
test('wrong-plan execution never loads or displays its cases',async()=>{
 const h=harness('ProtocolExecutionPanel.tsx',{active:true,plan:leafPlan,navigation:nav({execution:'foreign',area:'cases'})})
 find(h,'/protocol-executions/foreign')[0].resolve({...execution,id:'foreign',plan_id:'other'});await h.flush();assert.match(text(h.tree),/指定执行不属于此固定计划/);assert.equal(h.requests.some(r=>r.url.includes('/cases')),false);h.unmount()
})
test('evidence deep link reads exact case, no first-page assumptions, and hidden response is ignored',async()=>{
 const h=harness('ProtocolExecutionPanel.tsx',{active:true,plan:leafPlan,navigation:nav({execution:'execution',area:'evidence',case:'case/250'})})
 find(h,'/protocol-executions/execution')[0].resolve(execution);await h.flush();const request=find(h,'/protocol-executions/execution/cases/case%2F250')[0];assert.ok(request);assert.equal(h.requests.some(r=>r.url.includes('/cases?')),false)
 h.update({active:false});assert.equal(request.init.signal.aborted,true);request.resolve({case_id:'case/250'});await h.flush();assert.equal(nodes(h.tree).some(n=>n?.props?.['aria-label']==='案例完整证据'),false);h.unmount()
})
test('leaving fixed task creation ignores a late saved record without launching or navigating',async()=>{
 let saved=false;const h=await creator(()=>{saved=true})
 button(h,'下一步：检查资格').props.onClick();await h.flush();button(h,'检查执行资格').props.onClick();await h.flush()
 find(h,'/protocol-executions/preview')[0].resolve(binding);await h.flush()
 button(h,'下一步：确认创建').props.onClick();await h.flush();button(h,'创建任务记录').props.onClick();await h.flush()
 const pending=find(h,'/protocol-executions')[0];assert.ok(pending)
 h.update({active:false});assert.equal(pending.init.signal.aborted,true)
 pending.resolve(execution);await h.flush();assert.equal(saved,false)
 assert.equal(h.requests.some(r=>r.url.endsWith('/execute')||r.url.endsWith('/runs')),false);h.unmount()
})
test('initial task and fixed plan failures each expose a working local retry',async()=>{
 const h=harness('LiberoTasksWorkspace.tsx',{active:true,navigation:nav({execution:'execution'})})
 h.requests[0].reject('offline');await h.flush();button(h,'重新读取任务').props.onClick();await h.flush();assert.equal(find(h,'/protocol-executions/execution').length,2);h.unmount()
 const w=harness('ProtocolExecutionPanel.tsx',{active:true,planId:'plan',onNavigate(){}},undefined,'ProtocolExecutionWorkspace')
 w.requests[0].reject('offline');await w.flush();button(w,'重新读取方案').props.onClick();await w.flush();assert.equal(find(w,'/protocol-plans/plan').length,2);w.unmount()
})
test('changing case page cancels a late open-run navigation',async()=>{
 let opened=false
 const h=harness('ProtocolExecutionPanel.tsx',{active:true,plan:leafPlan,navigation:nav({execution:'execution',area:'cases'}),onSelectRun(){opened=true}})
 find(h,'/protocol-executions/execution')[0].resolve(execution);await h.flush()
 find(h,'/protocol-executions/execution/cases?offset=0&limit=25')[0].resolve({items:[{case_id:'first',configuration_id:'config',episode_index:0,scenario:{},status:'READY',blockers:[],attempts:[],run_id:'run',run_deleted:false,result:null}],total:26});await h.flush()
 button(h,'打开关联运行').props.onClick();await h.flush();const pending=find(h,'/runs/run')[0];h.update({navigation:nav({execution:'execution',area:'cases',caseOffset:'25'})});assert.equal(pending.init.signal.aborted,true);pending.resolve({id:'run'});await h.flush();assert.equal(opened,false);h.unmount()
})
test('legacy cross-benchmark model link mounts the fixed LIBERO workspace without compatibility or launch requests',async()=>{
 const h=harness('ModelCenter.tsx',{routeHash:'#/evaluation/libero?model=fixed-model&benchmark=robotwin',refreshToken:0,benchmarks:[],showNotice(){},onCreated(){}})
 const workspace=nodes(h.tree).find(n=>n?.type?.name==='LiberoTasksWorkspace')
 assert.ok(workspace);assert.equal(workspace.props.navigation.get('model'),model.id)
 assert.equal(stateModule.exports.liberoTaskPage(workspace.props.navigation),'new')
 assert.equal(h.requests.length,0);assert.equal(control(h,'select','执行算法'),undefined)
 h.route('#/evaluation/libero?page=quick');await h.flush()
 assert.equal(stateModule.exports.liberoTaskPage(nodes(h.tree).find(n=>n?.type?.name==='LiberoTasksWorkspace').props.navigation),'list')
 assert.equal(h.requests.length,0);h.unmount()
})

test('Libero comparison entry carries the selected execution instead of only the plan',async()=>{
 const h=harness('ProtocolExecutionPanel.tsx',{active:true,plan:leafPlan,navigation:nav({execution:'execution'})})
 find(h,'/protocol-executions/options?plan_id=plan')[0].resolve(opts);find(h,'/protocol-executions/execution')[0].resolve(execution);await h.flush()
 const link=nodes(h.tree).find(n=>n?.type==='a'&&text(n)==='加入对比');assert.ok(link)
 const params=new URLSearchParams(link.props.href.split('?')[1]);assert.equal(params.get('executions'),'execution');assert.equal(params.get('plan'),'plan');assert.equal(params.get('source'),'protocol_cases')
 assert.equal(h.requests.some(r=>r.init.method==='POST'),false);h.unmount()
})


const stateFile={path:'libero/libero/init_files/libero_10/task.pruned_init',sha256:'f'.repeat(64),count:50}
const configuredPlan={...plan,plan:{...plan.plan,configurations:[{id:'config',task_id:'task',initial_state_indices:[3,17],initial_states:stateFile}]}}
const fullStateEpisode={steps:2,init_state_index:17,initial_state_file_sha256:stateFile.sha256,reference_state_sha256:'a'.repeat(64),restored_full_state:{sha256:'a'.repeat(64)},initial_full_state:{sha256:'b'.repeat(64)},warmup_control_steps:5,warmup_simulation_time_seconds:.25}
const stateCase={case_id:'state-case',configuration_id:'config',episode_index:1,scenario:{kind:'saved_initial_states',init_state_index:17,initial_state_file_sha256:stateFile.sha256},status:'succeeded',blockers:[],attempts:[{ordinal:1,run_id:'state-run',status:'succeeded'}],execution_seed_binding:{policy_seed:42},run_id:'state-run',run_deleted:false,result:{execution_status:'completed',episodes:[fullStateEpisode],frozen_configuration:{initial_states:stateFile}}}
async function evidenceCase(value=stateCase) {
 const h=harness('ProtocolExecutionPanel.tsx',{active:true,plan:leafPlan,navigation:nav({execution:'execution',area:'evidence',case:value.case_id})})
 find(h,'/protocol-executions/execution')[0].resolve(execution);await h.flush()
 find(h,'/protocol-executions/execution/cases/'+value.case_id)[0].resolve(value);await h.flush();return h
}
test('creation shows saved state indices and source bytes independently of advanced randomness',async()=>{
 const referencePlan={...configuredPlan,plan:{...configuredPlan.plan,protocol:{id:'libero-full130-reference.v1'}}}
 const h=await creator(undefined,{...opts,supported_protocol_ids:['libero-full130-reference.v1']},referencePlan)
 assert.match(text(h.tree),/3、17/);assert.match(text(h.tree),/task.pruned_init/);assert.match(text(h.tree),/不选择或替代预存储初态/)
 const advanced=nodes(h.tree).find(n=>n?.type==='details'&&text(n).includes('高级：策略与环境随机性'));assert.ok(advanced);assert.notEqual(advanced.props.open,true)
 control(h,'input','策略与环境种子').props.onChange({target:{value:'81'}});await h.flush()
 button(h,'下一步：检查资格').props.onClick();await h.flush();button(h,'检查执行资格').props.onClick();await h.flush()
 const body=JSON.parse(find(h,'/protocol-executions/preview')[0].init.body)
 assert.equal(body.reference_seed,81);assert.equal(body.capture_mode,'video');assert.equal('capture' in body,false);assert.equal('initial_state_indices' in body,false);assert.equal(body.plan_id,'plan');h.unmount()
})

test('benchmark default execution uses the frozen seed unless explicitly overridden and invalidates qualification',async()=>{
 const id='libero-benchmark-default.v1'
 const selectedPlan={...configuredPlan,plan:{...configuredPlan.plan,protocol:{id},configurations:[{...configuredPlan.plan.configurations[0],initial_state_indices:Array.from({length:20},(_,i)=>i)}]}}
 const h=await creator(undefined,{...opts,supported_protocol_ids:[id]},selectedPlan)
 const seed=control(h,'input','策略与环境种子')
 assert.equal(seed.props.value,'');assert.match(seed.props.placeholder,/10000/)
 assert.match(text(h.tree),/0–19（20 个）/);assert.match(text(h.tree),/每任务开始时设种一次/);assert.match(text(h.tree),/回合不重新设种/)
 button(h,'下一步：检查资格').props.onClick();await h.flush();button(h,'检查执行资格').props.onClick();await h.flush()
 assert.equal(JSON.parse(find(h,'/protocol-executions/preview')[0].init.body).reference_seed,null)
 find(h,'/protocol-executions/preview')[0].resolve({...binding,protocol:{id},reference_seed:10000});await h.flush()
 button(h,'返回修改').props.onClick();await h.flush();control(h,'input','策略与环境种子').props.onChange({target:{value:'71'}});await h.flush()
 button(h,'下一步：检查资格').props.onClick();await h.flush();assert.equal(button(h,'下一步：确认创建').props.disabled,true)
 button(h,'检查执行资格').props.onClick();await h.flush();assert.equal(JSON.parse(find(h,'/protocol-executions/preview')[1].init.body).reference_seed,71)
 h.unmount()
})

test('benchmark task resume describes prefix verification and preserves completed case history',async()=>{
 const id='libero-benchmark-default.v1'
 const h=harness('ProtocolExecutionPanel.tsx',{active:true,plan:{...leafPlan,protocolId:id},navigation:nav({execution:'execution'})})
 find(h,'/protocol-executions/options?plan_id=plan')[0].resolve({...opts,supported_protocol_ids:[id]})
 find(h,'/protocol-executions/execution')[0].resolve({...execution,protocol:{id},started:true,can_resume:true,status:'cancelled'});await h.flush()
 assert.match(text(h.tree),/从任务起点校验已完成前缀，接续未完成回合/)
 assert.match(text(h.tree),/前缀校验不重复计分/);assert.match(text(h.tree),/不标记为官方成绩/)
 assert.equal(button(h,'恢复取消／异常案例'),undefined)
 button(h,'校验并接续未完成任务').props.onClick();await h.flush()
 assert.equal(find(h,'/protocol-executions/execution/resume').length,1)
 assert.equal(h.requests.filter(r=>r.init.method==='POST').length,1)
 h.unmount()
})
test('changing recording mode invalidates qualification and sends explicit preview or none',async()=>{
 const h=await creator(undefined,opts,configuredPlan)
 assert.equal(control(h,'select','Libero 画面保存').props.value,'video')
 button(h,'下一步：检查资格').props.onClick();await h.flush();button(h,'检查执行资格').props.onClick();await h.flush();find(h,'/protocol-executions/preview')[0].resolve(binding);await h.flush()
 button(h,'返回修改').props.onClick();await h.flush();control(h,'select','Libero 画面保存').props.onChange({target:{value:'preview'}});await h.flush()
 assert.match(text(h.tree),/保存最新预览与首尾图像，不生成录像/);button(h,'下一步：检查资格').props.onClick();await h.flush();assert.equal(button(h,'下一步：确认创建').props.disabled,true)
 button(h,'检查执行资格').props.onClick();await h.flush();assert.equal(JSON.parse(find(h,'/protocol-executions/preview')[1].init.body).capture_mode,'preview');h.unmount()
})
test('case evidence displays real restoration digests and mounts media from its exact run',async()=>{
 const h=await evidenceCase();assert.match(text(h.tree),/已恢复，完整状态回读摘要/);assert.match(text(h.tree),/5 步 \/ 0.25 秒/)
 const request=find(h,'/runs/state-run')[0];assert.ok(request);request.resolve({id:'state-run',status:'succeeded',capture_mode:'video'});await h.flush()
 const media=nodes(h.tree).find(n=>n?.type?.name==='RunMedia');assert.equal(media.props.run.id,'state-run');assert.equal(media.props.run.capture_mode,'video')
 const images=nodes(h.tree).find(n=>n?.type==='details'&&text(n).includes('首尾相机图像'));assert.equal(images,undefined);h.unmount()
})
test('legacy records and mismatched readback do not claim a video or verified restoration',async()=>{
 const legacy={...stateCase,result:{...stateCase.result,episodes:[{...fullStateEpisode,restored_full_state:{sha256:'different'}}]}}
 const h=await evidenceCase(legacy);find(h,'/runs/state-run')[0].resolve({id:'state-run',status:'succeeded',capture_mode:'none'});await h.flush()
 assert.doesNotMatch(text(h.tree),/已恢复，完整状态回读摘要/);assert.match(text(h.tree),/没有匹配的完整状态回读证据/);assert.match(text(h.tree),/此运行未录制视频/);assert.equal(nodes(h.tree).some(n=>n?.type?.name==='RunMedia'),false);h.unmount()
})
test('deleted media never reads a run and switching cases aborts stale playback data',async()=>{
 const deleted=await evidenceCase({...stateCase,run_deleted:true});assert.equal(find(deleted,'/runs/state-run').length,0);assert.match(text(deleted.tree),/媒体文件不可用/);deleted.unmount()
 const h=await evidenceCase();const request=find(h,'/runs/state-run')[0]
 h.update({navigation:nav({execution:'execution',area:'evidence',case:'next'})});assert.equal(request.init.signal.aborted,true)
 request.resolve({id:'state-run',status:'succeeded',capture_mode:'video'});await h.flush();assert.equal(nodes(h.tree).some(n=>n?.type?.name==='RunMedia'),false);h.unmount()
})

test('old protocol preview with only PNG evidence does not show an interrupted recorder',async()=>{
 const h=await evidenceCase();find(h,'/runs/state-run')[0].resolve({id:'state-run',status:'succeeded',capture_mode:'preview'});await h.flush()
 assert.match(text(h.tree),/此历史记录仅保存首尾图像，未录制视频/);assert.equal(nodes(h.tree).some(n=>n?.type?.name==='RunMedia'),false);h.unmount()
 const current=await evidenceCase({...stateCase,result:{...stateCase.result,capture_mode:'preview'}});find(current,'/runs/state-run')[0].resolve({id:'state-run',status:'succeeded',capture_mode:'preview'});await current.flush()
 assert.equal(nodes(current.tree).find(n=>n?.type?.name==='RunMedia').props.run.capture_mode,'preview');current.unmount()
})


test('media completion marks a running evidence snapshot stale until manually refreshed',async()=>{
 const h=await evidenceCase({...stateCase,status:'running',result:null});find(h,'/runs/state-run')[0].resolve({id:'state-run',status:'succeeded',capture_mode:'video'});await h.flush()
 assert.match(text(h.tree),/此案例状态已变化/);assert.match(text(h.tree),/请刷新证据查看最新尝试/);assert.equal(nodes(h.tree).find(n=>n?.type?.name==='RunMedia').props.run.status,'succeeded');h.unmount()
})
