const assert = require('node:assert/strict'), {test} = require('node:test')
const {webcrypto} = require('node:crypto')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports: {}}
const prefix = source.slice(0, source.indexOf("test('")).replace('const context = {', 'const context = {crypto: webcrypto,')
vm.runInNewContext(prefix + '\nmodule.exports={harness,nodes,text};',
  {require,module:holder,__dirname,setImmediate,AbortController,URLSearchParams,webcrypto,Error,console})
const {harness,nodes,text} = holder.exports
const make = () => harness('TrainingPanel.tsx',{datasetId:'dataset-test'},null,'TrainingPanel')
const button = (h, label) => nodes(h.tree).find(n => n?.type === 'button' && text(n).includes(label))
const toggle = async(h,open) => { const event={open}; nodes(h.tree).find(n=>n?.type==='details').props.onToggle({target:event,currentTarget:event});await h.flush() }
const options = {observation_keys:['observation.joints'], action_keys:['action'], episodes:1, frames:71,
  observation_widths:{'observation.joints':7},max_observation_width:512,
  input_identity:{sha256:'a'.repeat(64),dataset_sha256:'b'.repeat(64)}, robot_control:{robot_id:'Panda'},
  resources:{cpu_slots:2,memory_mib:4096,gpu_memory_mib:0,ephemeral_storage_mib:2048}}
const prepared=async(inspection=options)=>{
 const h=make();await toggle(h,true);h.requests[0].resolve({items:[]});await h.flush()
 nodes(h.tree).find(n=>n?.type==='input').props.onChange({target:{value:'export-'+'a'.repeat(32)}});await h.flush()
 button(h,'检查训练输入').props.onClick();await h.flush();h.requests[1].resolve(inspection);await h.flush();return h
}

test('training inspection is lazy and shows declared resources before submission',async()=>{
 const h=make();assert.equal(h.requests.length,0);await toggle(h,true)
 assert.equal(h.requests[0].url,'/trainings?dataset_id=dataset-test');h.requests[0].resolve({items:[]});await h.flush()
 assert.equal(button(h,'检查训练输入').props.disabled,true);h.unmount()
 const ready=await prepared();assert.match(text(ready.tree),/2\s+CPU、\s*4096\s+MiB/);assert.match(text(ready.tree),/不训练视觉策略/)
 assert.equal(button(ready,'提交最小训练').props.disabled,false);ready.unmount()
})

test('same-turn double clicks submit one frozen training and network retry reuses its key',async()=>{
 const h=await prepared(), submit=button(h,'提交最小训练').props.onClick
 submit();submit();await h.flush();assert.equal(h.requests.length,3)
 const first=h.requests[2];assert.equal(first.url,'/trainings')
 assert.equal(JSON.parse(first.init.body).steps,20)
 first.reject(new Error('network lost'));await h.flush();assert.match(text(h.tree),/network lost/)
 button(h,'提交最小训练').props.onClick();await h.flush()
 assert.equal(h.requests[3].init.headers['idempotency-key'],first.init.headers['idempotency-key'])
 h.requests[3].resolve({task_id:'task-one',status:'QUEUED',revision:1});await h.flush()
 assert.match(text(h.tree),/task-one/)
 h.requests[4].resolve({items:[{task_id:'task-one',status:'RUNNING',revision:2}]});await h.flush()
 await h.advance(1500);assert.equal(h.requests.length,6)
 h.requests[5].resolve({items:[{task_id:'task-one',status:'SUCCEEDED',revision:3,report:{steps:20,frames:71,losses:[{step:20,loss:.2}],reload_forward:{passed:true}},files:[{name:'checkpoint.pt',download_url:'/api/trainings/task-one/files/checkpoint.pt',sha256:'c',size_bytes:42,version_id:'fixed-v1'}]}]});await h.flush()
 assert.match(text(h.tree),/20\s+次真实优化更新/);assert.match(text(h.tree),/step=20 loss=0.2/);assert.match(text(h.tree),/fixed-v1/)
 await h.advance(4000);assert.equal(h.requests.length,6);h.unmount()
})

test('closing training cancels polling and late inspection cannot update an unmounted dataset',async()=>{
 const h=make();await toggle(h,true);const recent=h.requests[0];await toggle(h,false)
 assert.equal(recent.init.signal.aborted,true)
 recent.resolve({items:[{task_id:'late',status:'RUNNING'}]});await h.advance(5000);assert.equal(h.requests.length,1);h.unmount()
 const second=make();await toggle(second,true);second.requests[0].resolve({items:[]});await second.flush()
 nodes(second.tree).find(n=>n?.type==='input').props.onChange({target:{value:'export-'+'a'.repeat(32)}});await second.flush()
 button(second,'检查训练输入').props.onClick();await second.flush();second.unmount()
 assert.equal(second.requests[1].init.signal.aborted,true)
 second.requests[1].resolve(options);await second.flush();assert.equal(second.requests.length,2)
})

test('a confirmed submission followed by a terminal result starts a new identical training',async()=>{
 for(const status of ['SUCCEEDED','FAILED','CANCELLED','EXPIRED']){
  const h=await prepared();button(h,'提交最小训练').props.onClick();await h.flush()
  const first=h.requests[2]
  first.resolve({task_id:'first',status:'QUEUED',revision:1});await h.flush()
  h.requests[3].resolve({items:[{task_id:'first',status,revision:2}]});await h.flush()
  button(h,'提交最小训练').props.onClick();await h.flush()
  const second=h.requests[4]
  assert.equal(second.init.body,first.init.body)
  assert.notEqual(second.init.headers['idempotency-key'],first.init.headers['idempotency-key'])
  second.resolve({task_id:'second',status:'QUEUED',revision:1});await h.flush()
  assert.match(text(h.tree),/second/);h.unmount()
 }
})

test('recovery-required training remains cancellable and polls through finalization to its files',async()=>{
 const h=make();await toggle(h,true)
 h.requests[0].resolve({items:[{task_id:'recovering',status:'RECOVERY_REQUIRED',stop_reason:'STOP_AFTER_COMPLETE',revision:4}]});await h.flush()
 assert.equal(button(h,'取消训练').props.disabled,false)
 await h.advance(1500);assert.equal(h.requests.length,2)
 h.requests[1].resolve({items:[{task_id:'recovering',status:'FINALIZING',revision:5}]});await h.flush()
 await h.advance(1500)
 h.requests[2].resolve({items:[{task_id:'recovering',status:'SUCCEEDED',revision:6,files:[{name:'checkpoint.pt',download_url:'/api/trainings/recovering/files/checkpoint.pt',size_bytes:9,sha256:'fixed',version_id:'v2'}]}]});await h.flush()
 assert.equal(button(h,'取消训练'),undefined)
 assert.ok(nodes(h.tree).find(n=>n?.type==='a' && text(n)==='checkpoint.pt'))
 await h.advance(5000);assert.equal(h.requests.length,3);h.unmount()
})

test('a transient polling error retries one read and disappears after recovery, including manual refresh',async()=>{
 const h=make();await toggle(h,true)
 h.requests[0].resolve({items:[{task_id:'working',status:'RUNNING',revision:1}]});await h.flush()
 await h.advance(1500);h.requests[1].reject(new Error('temporary read failure'));await h.flush()
 assert.match(text(h.tree),/temporary read failure/)
 await h.advance(1500);assert.equal(h.requests.length,3)
 await h.advance(5000);assert.equal(h.requests.length,3,'no overlapping reads while a retry is pending')
 h.requests[2].resolve({items:[{task_id:'working',status:'SUCCEEDED',revision:2}]});await h.flush()
 assert.doesNotMatch(text(h.tree),/temporary read failure/)
 button(h,'刷新训练记录').props.onClick();await h.flush()
 h.requests[3].reject(new Error('manual read failure'));await h.flush()
 button(h,'刷新训练记录').props.onClick();await h.flush()
 h.requests[4].resolve({items:[]});await h.flush()
 assert.doesNotMatch(text(h.tree),/manual read failure/)
 await h.advance(5000);assert.equal(h.requests.length,5);h.unmount()
})

test('successful background reads do not erase an uncertain submit error or change its retry key',async()=>{
 const h=await prepared();button(h,'提交最小训练').props.onClick();await h.flush()
 const submit=h.requests[2];submit.reject(new Error('submission response lost'));await h.flush()
 button(h,'刷新训练记录').props.onClick();await h.flush()
 h.requests[3].resolve({items:[]});await h.flush()
 assert.match(text(h.tree),/submission response lost/)
 button(h,'提交最小训练').props.onClick();await h.flush()
 assert.equal(h.requests[4].init.headers['idempotency-key'],submit.init.headers['idempotency-key'])
 h.unmount()
})

test('closing after a poll failure cancels its retry and ignores a late old read',async()=>{
 const h=make();await toggle(h,true)
 h.requests[0].resolve({items:[{task_id:'active',status:'RUNNING'}]});await h.flush();await h.advance(1500)
 h.requests[1].reject(new Error('offline'));await h.flush()
 await toggle(h,false);await h.advance(5000);assert.equal(h.requests.length,2)
 await toggle(h,true);const old=h.requests[2]
 await toggle(h,false);old.resolve({items:[{task_id:'late',status:'RUNNING'}]})
 await h.advance(5000);assert.equal(h.requests.length,3);h.unmount()
})

test('an initial read failure without a monitored task waits for explicit refresh',async()=>{
 const h=make();await toggle(h,true)
 h.requests[0].reject(new Error('no known task'));await h.flush()
 await h.advance(30000);assert.equal(h.requests.length,1)
 button(h,'刷新训练记录').props.onClick();await h.flush()
 h.requests[1].resolve({items:[]});await h.flush()
 assert.doesNotMatch(text(h.tree),/no known task/);h.unmount()
})

test('a recovering task can still be cancelled while its polling error is visible',async()=>{
 const h=make();await toggle(h,true)
 h.requests[0].resolve({items:[{task_id:'recovering',status:'RECOVERY_REQUIRED',revision:7}]});await h.flush()
 await h.advance(1500);h.requests[1].reject(new Error('status temporarily unavailable'));await h.flush()
 assert.match(text(h.tree),/status temporarily unavailable/)
 assert.equal(button(h,'取消训练').props.disabled,false)
 button(h,'取消训练').props.onClick();await h.flush()
 assert.equal(h.requests[2].url,'/trainings/recovering/cancel')
 assert.equal(JSON.parse(h.requests[2].init.body).expected_revision,7)
 h.requests[2].resolve({});await h.flush()
 h.requests[3].resolve({items:[{task_id:'recovering',status:'CANCELLED',revision:8}]});await h.flush()
 assert.equal(button(h,'取消训练'),undefined)
 assert.doesNotMatch(text(h.tree),/status temporarily unavailable/)
 await h.advance(3000);assert.equal(h.requests.length,4);h.unmount()
})

test('a list read started before submission cannot erase its receipt before effect cleanup',async()=>{
 const h=await prepared();button(h,'刷新训练记录').props.onClick();await h.flush()
 const oldList=h.requests[2]
 button(h,'提交最小训练').props.onClick();await h.flush()
 h.requests[3].resolve({task_id:'newly-queued',status:'QUEUED',revision:1})
 oldList.resolve({items:[]})
 await h.flush()
 assert.match(text(h.tree),/newly-queued/)
 h.requests[4].reject(new Error('first new list failed'));await h.flush()
 await h.advance(1500);assert.equal(h.requests.length,6,'the confirmed active task remains monitored')
 h.unmount()
})

test('observation widths choose a valid default and block a wider user selection before submission',async()=>{
 const h=await prepared({...options,observation_keys:['joints','state','tcp'],
  observation_widths:{joints:400,state:200,tcp:112},max_observation_width:512})
 const boxes=()=>nodes(h.tree).filter(n=>n?.type==='input' && n.props.type==='checkbox')
 assert.deepEqual(Array.from(boxes(),n=>n.props.checked),[true,false,true])
 assert.match(text(h.tree),/512\s*\/\s*512\s*维/)
 assert.equal(button(h,'提交最小训练').props.disabled,false)
 boxes()[1].props.onChange({target:{checked:true}});await h.flush()
 assert.match(text(h.tree),/712\s*\/\s*512\s*维/)
 assert.match(text(h.tree),/所选观测超过训练器上限/)
 assert.equal(button(h,'提交最小训练').props.disabled,true)
 boxes()[0].props.onChange({target:{checked:false}});await h.flush()
 assert.equal(button(h,'提交最小训练').props.disabled,false)
 button(h,'提交最小训练').props.onClick();await h.flush()
 assert.deepEqual(JSON.parse(h.requests[2].init.body).observation_keys,['tcp','state']);h.unmount()
})

test('one unavailable result remains on its own row while another task keeps polling and can be cancelled',async()=>{
 const h=make();await toggle(h,true)
 const unavailable={task_id:'finished',status:'SUCCEEDED',revision:4,result_error:'训练产物暂时不可读取，请刷新重试'}
 h.requests[0].resolve({items:[unavailable,{task_id:'other',status:'RECOVERY_REQUIRED',revision:2}]});await h.flush()
 assert.match(text(h.tree),/finished\s*·\s*SUCCEEDED/)
 assert.match(text(h.tree),/训练产物暂时不可读取/)
 assert.equal(nodes(h.tree).filter(n=>n?.type==='button' && text(n)==='取消训练').length,1)
 await h.advance(1500);assert.equal(h.requests.length,2)
 h.requests[1].resolve({items:[unavailable,{task_id:'other',status:'SUCCEEDED',revision:3,files:[{name:'report.json',download_url:'/api/trainings/other/files/report.json',size_bytes:12,sha256:'fixed',version_id:'v3'}]}]});await h.flush()
 assert.ok(nodes(h.tree).find(n=>n?.type==='a' && text(n)==='report.json'))
 assert.match(text(h.tree),/训练产物暂时不可读取/)
 assert.equal(button(h,'取消训练'),undefined)
 button(h,'刷新训练记录').props.onClick();await h.flush()
 h.requests[2].resolve({items:[{task_id:'finished',status:'SUCCEEDED',revision:4,files:[{name:'checkpoint.pt',download_url:'/api/trainings/finished/files/checkpoint.pt',size_bytes:9,sha256:'fixed',version_id:'v4'}]}]});await h.flush()
 assert.doesNotMatch(text(h.tree),/训练产物暂时不可读取/);h.unmount()
})
