// Actual task UI and hooks; API promises are isolated and no worker runs.
const assert=require('node:assert/strict'),{test}=require('node:test')
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm')
const source=fs.readFileSync(path.join(__dirname,'polling.test.cjs'),'utf8'),holder={exports:{}}
const prefix=source.slice(0,source.indexOf("test('"))
 .replace("if (dependency === './api')", "if (dependency === './external-models') return load('external-models.ts'); if (dependency === './api')")
 .replace('const context = {', "const context = {Error, fetch:(url,init)=>api(url.replace(/^\\/api/,''),init).then(value=>({ok:!value.httpStatus||value.httpStatus<400,status:value.httpStatus||200,json:async()=>value.httpStatus?value.body:value})),")
 .replace('scrollTo() {},','scrollTo() {}, confirm(){return false},')
vm.runInNewContext(prefix+'\nmodule.exports={harness,nodes,text,find};',{require,module:holder,__dirname,setImmediate,AbortController,URLSearchParams,Event,console,Error})
const {harness,nodes,text,find}=holder.exports
const button=(h,label)=>nodes(h.tree).find(n=>n?.type==='button'&&text(n).trim()===label)
const control=(h,label)=>nodes(h.tree).find(n=>n?.props?.['aria-label']===label)
const startLabel='启动全部未完成配置'
const stream=(id,status='READY',extra={})=>({stream_id:id,task_id:'stack_blocks_two',difficulty:id,eval_seed:0,status,requested_slots:1,full_denominator:100,scored:status==='COMPLETE'?1:0,success:0,failure:status==='COMPLETE'?1:0,rejected:0,unexecuted:status==='COMPLETE'?0:1,reasons:[],can_execute:status==='READY',can_resume:status==='STOPPED',can_cancel:['RUNNING','QUEUED'].includes(status),...extra})
const execution=(streams=[stream('hard'),stream('easy')],extra={})=>({id:'e',name:'Easy/Hard task',plan_id:'p',model_id:'m',model_name:'Fixed model',classification:'official_subset',status:streams.some(s=>s.status==='RUNNING')?'RUNNING':'READY',streams,reasons:[],requested_cases:2,official_denominator:200,scored:streams.reduce((n,s)=>n+s.scored,0),success:0,failure:0,rejected:0,unexecuted:2,created_at:'2026-11-04T00:00:00Z',...extra})
const nav=value=>new URLSearchParams(value)
async function loaded(value=execution(),params={execution:'e',stream:'hard'}){
 const h=harness('RobotwinEvaluationsPanel.tsx',{active:true,navigation:nav(params),routeHash:'#/evaluation/robotwin?'+nav(params)})
 find(h,'/robotwin-executions/'+params.execution)[0].resolve(value);await h.flush();return h
}
const post=h=>h.requests.filter(r=>r.init.method==='POST')

test('one task-level submission queues all remaining configurations and cannot double-submit',async()=>{
 const h=await loaded();assert.equal(button(h,startLabel).props.disabled,false)
 control(h,'每配置候选总预算').props.onChange({target:{value:'12'}});await h.flush()
 button(h,startLabel).props.onClick();button(h,startLabel).props.onClick();await h.flush()
 assert.equal(post(h).length,1);assert.equal(post(h)[0].url,'/robotwin-executions/e/execute')
 assert.deepEqual(JSON.parse(post(h)[0].init.body),{candidate_budget:12,wall_seconds:7200,candidate_wall_seconds:1800})
 assert.equal(button(h,startLabel).props.disabled,true);assert.equal(control(h,'RoboTwin 配置').props.value,'hard')
 post(h)[0].resolve(execution([stream('hard','RUNNING'),stream('easy','QUEUED')],{dispatch:{queued_stream_ids:['hard','easy'],skipped_stream_ids:[]}}));await h.flush()
 assert.match(text(h.tree),/已加入队列 2 个配置.*串行执行/);assert.equal(button(h,startLabel).props.disabled,true)
 assert.equal(find(h,'/robotwin-executions/e').length,2);h.unmount()
})

test('remaining configuration can join an active task; complete, active and cleanup-only tasks cannot repeat',async()=>{
 const h=await loaded(execution([stream('hard','RUNNING'),stream('easy')]))
 assert.equal(button(h,startLabel).props.disabled,false)
 for(const streams of [[stream('hard','COMPLETE'),stream('easy','COMPLETE')],[stream('hard','RUNNING'),stream('easy','QUEUED')],[stream('hard','SUCCEEDED'),stream('easy','CANCELLED')]]){
  h.unmount();const next=await loaded(execution(streams));assert.equal(button(next,startLabel).props.disabled,true);button(next,startLabel).props.onClick();assert.equal(post(next).length,0);next.unmount()
 }
})

test('dispatch confirmation reports actual queued and skipped counts, including no-op responses',async()=>{
 for(const queued of [['easy'],[]]){
  const h=await loaded(execution([stream('hard','COMPLETE'),stream('easy')]))
  button(h,startLabel).props.onClick();post(h)[0].resolve(execution([stream('hard','COMPLETE'),stream('easy','QUEUED')],{dispatch:{queued_stream_ids:queued,skipped_stream_ids:queued.length?['hard']:['hard','easy']}}));await h.flush()
  assert.match(text(h.tree),queued.length?/已加入队列 1 个配置.*跳过 1 个/:/没有新增配置入队.*跳过 2 个/);assert.doesNotMatch(text(h.tree),/全部已启动/);h.unmount()
 }
})

test('blocked preflight displays server detail and never claims a successful launch',async()=>{
 const h=await loaded(execution([stream('hard','STOPPED'),stream('easy','BLOCKED')]))
 button(h,startLabel).props.onClick();post(h)[0].resolve({httpStatus:409,body:{detail:'easy 配置存在永久停止条件，未新增入队'}});await h.flush()
 assert.match(text(h.tree),/easy 配置存在永久停止条件/);assert.doesNotMatch(text(h.tree),/已加入队列/);assert.equal(button(h,startLabel).props.disabled,false);h.unmount()
})

test('a fully scored STOPPED stream still permits task resume until cleanup is complete',async()=>{
 const h=await loaded(execution([stream('hard','COMPLETE'),stream('easy','STOPPED',{scored:1,unexecuted:0,can_resume:true,reasons:['cleanup_error']})]))
 assert.equal(control(h,'任务总体计分进度').props.value,2)
 assert.match(text(control(h,'整个任务执行')),/完成配置\s+1\s+\/\s+2/)
 assert.equal(button(h,startLabel).props.disabled,false)
 button(h,startLabel).props.onClick();assert.equal(post(h)[0].url,'/robotwin-executions/e/execute');h.unmount()
})

test('whole task progress keeps polling when the selected hard configuration is already complete',async()=>{
 const h=await loaded(execution([stream('hard','COMPLETE'),stream('easy','RUNNING')]))
 assert.equal(control(h,'RoboTwin 配置').props.value,'hard');assert.equal(control(h,'任务总体计分进度').props.value,1)
 await h.advance(5000);assert.equal(find(h,'/robotwin-executions/e').length,2)
 find(h,'/robotwin-executions/e')[1].resolve(execution([stream('hard','COMPLETE'),stream('easy','COMPLETE')],{status:'COMPLETE'}));await h.flush()
 assert.equal(control(h,'任务总体计分进度').props.value,2);assert.match(text(control(h,'整个任务执行')),/完成配置\s+2\s+\/\s+2/)
 await h.advance(15000);assert.equal(find(h,'/robotwin-executions/e').length,2);h.unmount()
})

test('task budget is independent from selected-stream cumulative budgets and validates integers',async()=>{
 const old={candidate_budget:2500,wall_seconds:10000,candidate_wall_seconds:90}
 const h=await loaded(execution([stream('hard','STOPPED',{budget:old}),stream('easy')]))
 assert.equal(control(h,'候选总预算').props.value,'2500');assert.equal(control(h,'每配置候选总预算').props.value,'1000')
 control(h,'每配置候选总预算').props.onChange({target:{value:'7'}});await h.flush()
 control(h,'RoboTwin 配置').props.onChange({target:{value:'easy'}});h.update({navigation:nav(h.hash.split('?')[1])});assert.equal(control(h,'每配置候选总预算').props.value,'7')
 control(h,'每配置累计时间上限（秒）').props.onChange({target:{value:'0.5'}});await h.flush();assert.equal(button(h,startLabel).props.disabled,true);assert.match(text(h.tree),/请填写整数/)
 h.update({navigation:nav({execution:'other'})});find(h,'/robotwin-executions/other')[0].resolve(execution(undefined,{id:'other'}));await h.flush();assert.equal(control(h,'每配置候选总预算').props.value,'1000');h.unmount()
})

test('single configuration execution and resume keep the original endpoints and budget',async()=>{
 const h=await loaded();button(h,'启动此配置').props.onClick();assert.equal(post(h)[0].url,'/robotwin-executions/e/streams/hard/execute');h.unmount()
 const resumed=await loaded(execution([stream('hard','STOPPED',{budget:{candidate_budget:2500,wall_seconds:10000,candidate_wall_seconds:90}}),stream('easy')]))
 button(resumed,'恢复此配置').props.onClick();assert.equal(post(resumed)[0].url,'/robotwin-executions/e/streams/hard/resume')
 assert.deepEqual(JSON.parse(post(resumed)[0].init.body),{candidate_budget:2500,wall_seconds:10000,candidate_wall_seconds:90});resumed.unmount()
})

test('deleted records stay read-only and late task dispatch responses cannot replace a different task',async()=>{
 const old=await loaded(execution(undefined,{deleted:true}));assert.equal(button(old,startLabel),undefined);old.unmount()
 const h=await loaded();button(h,startLabel).props.onClick();const request=post(h)[0]
 h.update({navigation:nav({execution:'other'})});assert.equal(request.init.signal.aborted,true)
 find(h,'/robotwin-executions/other')[0].resolve(execution(undefined,{id:'other',name:'New task'}));await h.flush()
 request.resolve(execution(undefined,{dispatch:{queued_stream_ids:['hard','easy'],skipped_stream_ids:[]}}));await h.flush()
 assert.match(text(h.tree),/New task/);assert.doesNotMatch(text(h.tree),/已加入队列/);h.unmount()
})

test('missing dispatch summary does not invent queue acceptance',async()=>{
 const h=await loaded();button(h,startLabel).props.onClick();post(h)[0].resolve(execution());await h.flush()
 assert.match(text(h.tree),/查看各配置最新状态确认入队结果/);assert.doesNotMatch(text(h.tree),/已加入队列/);h.unmount()
})
