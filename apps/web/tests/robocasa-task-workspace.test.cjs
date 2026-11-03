// Real TSX and hooks, deterministic API and navigation; no worker is started.
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), moduleHarness = {exports:{}}
const prefix = source.slice(0, source.indexOf("test('"))
 .replace("if (dependency === './api')", "if (dependency === './external-models') return load('external-models.ts'); if (dependency === './api')")
 .replace('module, exports: module.exports, AbortController', "crypto: require('node:crypto').webcrypto, Error, module, exports: module.exports, AbortController")
 .replace('scrollTo() {},', 'scrollTo() {}, confirm() {return false},')
vm.runInNewContext(prefix+'\nmodule.exports={harness,nodes,text,find};',{require,module:moduleHarness,__dirname,setImmediate,Error,AbortController,URLSearchParams,Event,console})
const {harness,nodes,text,find}=moduleHarness.exports
const control=(h,label)=>nodes(h.tree).find(n=>['select','input','button'].includes(n?.type)&&n.props['aria-label']===label)
const button=(h,label)=>nodes(h.tree).find(n=>n?.type==='button'&&text(n).trim()===label)
const plan={id:'p',name:'固定方案',protocol_id:'robocasa-target50-pretrain.v2',plan_sha256:'sha',executable:true,archived:false}
const model={id:'model-qualified-123',name:'同名模型',algorithm:'pi05-libero',execution_profile:'robocasa-pandaomron-pi05.v1',status:'READY',identity_sha256:'model-sha',qualification_sha256:'qual-sha'}
const options={plans:{items:[plan],total:1},models:{items:[model],configured:true,reasons:[]},capacity:{accepting:true,active_count:0,waiting_count:0}}
const snapshot={id:'p',name:'固定方案',archived:false,binding:{catalog_status:'current',planner_status:'current'},plan:{sha256:'sha',protocol:{id:plan.protocol_id},requested_cases:2,requested_base_tasks:1}}
const stream=(id='s')=>({stream_id:id,eval_seed:42,task_count:1,status:'STOPPED',reasons:[],can_execute:false,can_resume:true,can_cancel:false,state:{cursor:1},requested_cases:2,official_denominator:50,scored:1,success:1,failure:0,unexecuted:1})
const execution=(id='e')=>({id,plan_id:'p',model_id:model.id,name:'同名任务',created_at:'2026-11-03T00:00:00Z',protocol_id:plan.protocol_id,model_name:model.name,classification:'official_subset',status:'INCOMPLETE',reasons:[],streams:[stream(),stream('s2')],requested_cases:4,official_denominator:100,scored:1,success:1,failure:0})
const preview={plan_id:'p',plan_name:plan.name,model_id:model.id,model_name:model.name,protocol_id:plan.protocol_id,classification:'official_subset',ready:true,reasons:[],streams:[{eval_seed:42,task_count:1,requested_cases:2}],requested_cases:2,official_denominator:50}
function start(values={}) {
 let h,params=new URLSearchParams(values),moves=[]
 const onNavigate=patch=>{moves.push(patch);const next=new URLSearchParams(params);Object.entries(patch).forEach(([k,v])=>v?next.set(k,v):next.delete(k));params=next;h.update({navigation:params})}
 h=harness('RobocasaEvaluationsPanel.tsx',{active:true,navigation:params,onNavigate,routeHash:'#/evaluation/robocasa'+(params.size?'?'+params:'')})
 return Object.assign(h,{moves,getParams:()=>params})
}
async function loadedNew(values={}) {
 const h=start({page:'new',plan:'p',model:model.id,...values})
 find(h,'/robocasa-executions/options?offset=0&limit=20')[0].resolve(options)
 find(h,'/protocol-plans/p')[0].resolve(snapshot);await h.flush();return h
}
async function loadedDetail(values={}) {
 const h=start({execution:'e',...values});find(h,'/robocasa-executions/e')[0].resolve(execution());await h.flush();return h
}

test('Robocasa defaults to a paginated task list without loading creation or case resources',async()=>{
 const h=start();assert.equal(h.requests.length,1);assert.equal(h.requests[0].url,'/robocasa-executions?offset=0&limit=20')
 h.requests[0].resolve({items:[execution()],total:21});await h.flush();assert.match(text(h.tree),/同名任务/);assert.match(text(h.tree),/model-qualif/)
 const pager=nodes(h.tree).find(n=>n?.type?.name==='Pager');pager.props.change(20);await h.flush();assert.equal(h.getParams().get('offset'),'20');assert.equal(find(h,'/robocasa-executions?offset=20&limit=20').length,1)
 h.unmount()
})

test('failed options are unknown, never paused capacity or an empty model directory',async()=>{
 const h=start({page:'new'});h.requests[0].reject(new Error('offline'));await h.flush()
 assert.match(text(h.tree),/目录读取失败.*offline/);assert.doesNotMatch(text(h.tree),/暂停接单|当前页没有可用|暂无模型|活动 0/)
 h.unmount()
})

test('explicit plan outside the catalog remains pinned and includes frozen scope',async()=>{
 const h=start({plan:'p',model:model.id});find(h,'/robocasa-executions/options?offset=0&limit=20')[0].resolve({...options,plans:{items:[],total:0}});find(h,'/protocol-plans/p')[0].resolve(snapshot);await h.flush()
 assert.equal(control(h,'RoboCasa 固定方案').props.value,'p');assert.match(text(control(h,'RoboCasa 固定方案')),/固定方案.*指定方案/);assert.match(text(h.tree),/1\s+个基础任务.*2\s+个案例/)
 control(h,'RoboCasa 任务名称').props.onChange({target:{value:'保留的草稿'}});await h.flush();h.update({active:false});await h.advance(6000);h.update({active:true});assert.equal(control(h,'RoboCasa 任务名称').props.value,'保留的草稿')
 h.unmount()
})

test('new task from history clears every old record and evidence context',async()=>{
 const h=await loadedDetail({plan:'p',stream:'s',attempt:'a',area:'evidence'})
 button(h,'新建任务').props.onClick();await h.flush();assert.equal(h.getParams().get('page'),'new')
 for(const key of ['execution','plan','model','stream','attempt','area'])assert.equal(h.getParams().has(key),false)
 assert.equal(nodes(h.tree).some(n=>n?.props?.['aria-label']==='RoboCasa 执行详情'),false);find(h,'/robocasa-executions/options?offset=0&limit=20')[0].resolve(options);await h.flush();assert.equal(control(h,'RoboCasa 任务名称').props.value,'Robocasa任务')
 h.unmount()
})

test('opening evidence carries the derived default stream and restores on reload',async()=>{
 const h=await loadedDetail({area:'cases'});const attempt={attempt_id:'a',case_id:'case',case_index:0,status:'completed',completed:true,outcome:'success',steps:10,success:true}
 find(h,'/robocasa-executions/e/streams/s/attempts?offset=0&limit=20')[0].resolve({items:[attempt],total:1});await h.flush()
 control(h,'查看案例 1 尝试 a 证据').props.onClick();await h.flush();assert.equal(h.getParams().get('stream'),'s');assert.equal(h.getParams().get('area'),'evidence')
 const response={attempt,initial:null,final:null,observations:{},trajectory:{},media:[]};find(h,'/robocasa-executions/e/streams/s/attempts/a')[0].resolve(response);await h.flush();assert.equal(control(h,'RoboCasa 评测种子流').props.value,'s')
 const restored=start(Object.fromEntries(h.getParams()));find(restored,'/robocasa-executions/e')[0].resolve(execution());await restored.flush();assert.equal(find(restored,'/robocasa-executions/e/streams/s/attempts/a').length,1)
 h.unmount();restored.unmount()
})

test('run page reads no case ledger and leaving cases aborts the pending page',async()=>{
 const h=await loadedDetail();assert.equal(h.requests.length,1)
 button(h,'案例与结果').props.onClick();await h.flush();const pending=find(h,'/robocasa-executions/e/streams/s/attempts?offset=0&limit=20')[0];assert.ok(pending)
 button(h,'运行与进度').props.onClick();await h.flush();assert.equal(pending.init.signal.aborted,true)
 await h.advance(12000);assert.equal(find(h,'/robocasa-executions/e').length,1,'stopped streams do not keep polling');h.unmount()
})

test('late qualification cannot overwrite a different task after navigation',async()=>{
 const h=await loadedNew({step:'2'});button(h,'检查执行资格').props.onClick();await h.flush();const pending=find(h,'/robocasa-executions/preview')[0]
 h.update({navigation:new URLSearchParams({execution:'other'})});await h.flush();assert.equal(pending.init.signal.aborted,true);pending.resolve(preview);await h.flush();assert.equal(nodes(h.tree).some(n=>n?.props?.['aria-label']==='RoboCasa 执行预览'),false)
 h.unmount()
})

test('three steps freeze one new task and never start a native stream implicitly',async()=>{
 const h=await loadedNew();button(h,'下一步：检查资格').props.onClick();await h.flush();button(h,'检查执行资格').props.onClick();await h.flush()
 find(h,'/robocasa-executions/preview')[0].resolve(preview);await h.flush();button(h,'下一步：确认创建').props.onClick();await h.flush();button(h,'创建任务记录').props.onClick();await h.flush()
 const create=find(h,'/robocasa-executions')[0];assert.equal(JSON.parse(create.init.body).model_id,model.id);assert.ok(create.init.headers['Idempotency-Key'])
 create.resolve(execution('created'));await h.flush();assert.equal(h.getParams().get('execution'),'created');assert.equal(h.getParams().get('plan'),'p');assert.equal(h.requests.some(r=>r.url.endsWith('/execute')),false)
 h.unmount()
})

test('stream changes reset per-invocation budgets and stale details cannot replace current task',async()=>{
 const h=await loadedDetail();control(h,'本次动作预算').props.onChange({target:{value:'34567'}});await h.flush();control(h,'RoboCasa 评测种子流').props.onChange({target:{value:'s2'}});await h.flush();assert.equal(control(h,'本次动作预算').props.value,'20000')
 h.update({navigation:new URLSearchParams({execution:'next'})});await h.flush();const pending=find(h,'/robocasa-executions/next')[0];h.update({navigation:new URLSearchParams({execution:'last'})});await h.flush();assert.equal(pending.init.signal.aborted,true);pending.resolve(execution('next'));await h.flush();assert.equal(nodes(h.tree).some(n=>n?.props?.['aria-label']==='RoboCasa 执行详情'),false);h.unmount()
})

test('a mismatched plan link does not expose the foreign task or its controls',async()=>{
 const h=start({plan:'wrong-plan',execution:'e'});find(h,'/robocasa-executions/e')[0].resolve(execution());await h.flush();assert.match(text(h.tree),/指定执行不属于链接中的固定计划/);assert.equal(control(h,'RoboCasa 评测种子流'),undefined);h.unmount()
})

test('Robocasa comparison entry carries the exact historical execution and plan',async()=>{
 const h=await loadedDetail({plan:'p'})
 const link=nodes(h.tree).find(n=>n?.type==='a'&&text(n)==='加入对比');assert.ok(link)
 const params=new URLSearchParams(link.props.href.split('?')[1]);assert.equal(params.get('executions'),'e');assert.equal(params.get('plan'),'p');assert.equal(params.get('source'),'robocasa_native_stream')
 assert.equal(h.requests.some(r=>r.init.method==='POST'),false);h.unmount()
})
