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
async function creator(onSaved=()=>{}, options=opts) {
 const h=harness('LiberoTasksWorkspace.tsx',{active:true,navigation:nav({page:'new',plan:'plan',model:model.id}),onSaved,routeHash:'#/evaluation/libero?page=new&plan=plan&model='+model.id},undefined,'LiberoTaskCreator')
 find(h,'/protocol-plans?offset=0&limit=20&archived=false')[0].resolve({items:[plan],total:1});find(h,'/protocol-plans/plan')[0].resolve(plan);find(h,'/protocol-executions/options')[0].resolve(options);await h.flush();return h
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
test('Libero task routes distinguish list, create, detail and explicit or legacy quick runs',()=>{
 const page=stateModule.exports.liberoTaskPage
 for(const [values,expected]of [[{},'list'],[{model:'m'},'new'],[{plan:'p'},'new'],[{execution:'e',plan:'p'},'detail'],[{benchmark:'robotwin',model:'m'},'quick'],[{page:'quick'},'quick'],[{page:'list',model:'m'},'list']])assert.equal(page(nav(values)),expected)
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
test('quick-run late plan cannot start GPU work after leaving the quick view',async()=>{
 const benchmark={id:'libero',name:'LIBERO',tasks:[{id:'task',name:'Task',suite:'libero_10'}]}
 const h=harness('ModelCenter.tsx',{active:true,model,benchmarks:[benchmark],refreshToken:0,showNotice(){},onSelectRun(){}},undefined,'EvaluationWorkbench')
 h.requests[0].resolve({items:[{task_id:'task',level:'DIRECT',readiness:'READY',runnable:true}]});await h.flush();button(h,'启动模型评测').props.onClick();await h.flush();const pending=find(h,'/evaluation-plans')[0];assert.ok(pending)
 h.update({active:false});assert.equal(pending.init.signal.aborted,true);pending.resolve({id:'late',runnable_tasks:1});await h.flush();assert.equal(h.requests.some(r=>r.url.endsWith('/runs')),false);h.unmount()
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
test('legacy model-target quick run stays in quick mode when changing the algorithm',async()=>{
 const h=harness('ModelCenter.tsx',{routeHash:'#/evaluation/libero?model=fixed-model&benchmark=robotwin',refreshToken:0,benchmarks:[],showNotice(){},onCreated(){}})
 find(h,'/models')[0].resolve({items:[model]});find(h,'/models/pretrained')[0].resolve({items:[]});await h.flush()
 control(h,'select','执行算法').props.onChange({target:{value:'groot17-libero10'}});await h.flush();assert.match(h.hash,/page=quick/);h.unmount()
})

test('Libero comparison entry carries the selected execution instead of only the plan',async()=>{
 const h=harness('ProtocolExecutionPanel.tsx',{active:true,plan:leafPlan,navigation:nav({execution:'execution'})})
 find(h,'/protocol-executions/options?plan_id=plan')[0].resolve(opts);find(h,'/protocol-executions/execution')[0].resolve(execution);await h.flush()
 const link=nodes(h.tree).find(n=>n?.type==='a'&&text(n)==='加入对比');assert.ok(link)
 const params=new URLSearchParams(link.props.href.split('?')[1]);assert.equal(params.get('executions'),'execution');assert.equal(params.get('plan'),'plan');assert.equal(params.get('source'),'protocol_cases')
 assert.equal(h.requests.some(r=>r.init.method==='POST'),false);h.unmount()
})
