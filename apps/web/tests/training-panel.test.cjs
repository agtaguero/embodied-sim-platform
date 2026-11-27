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
  input_identity:{sha256:'a'.repeat(64),dataset_sha256:'b'.repeat(64)}, robot_control:{robot_id:'Panda'},
  resources:{cpu_slots:2,memory_mib:4096,gpu_memory_mib:0,ephemeral_storage_mib:2048}}
const prepared=async()=>{
 const h=make();await toggle(h,true);h.requests[0].resolve({items:[]});await h.flush()
 nodes(h.tree).find(n=>n?.type==='input').props.onChange({target:{value:'export-'+'a'.repeat(32)}});await h.flush()
 button(h,'检查训练输入').props.onClick();await h.flush();h.requests[1].resolve(options);await h.flush();return h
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
