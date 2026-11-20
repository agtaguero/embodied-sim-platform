// Real TSX and request lifecycles; fixture metadata does not qualify models.
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), moduleHarness = {exports: {}}
const prefix = source.slice(0, source.indexOf("test('")).replace("if (dependency === './api')",
  "if (dependency === './external-models') return load('external-models.ts'); if (dependency === './api')")
vm.runInNewContext(prefix + '\nmodule.exports={harness,nodes,text,find};',
  {require,module:moduleHarness,__dirname,setImmediate,AbortController,URLSearchParams,Event,console})
const {harness,nodes,text,find} = moduleHarness.exports
const url = id => `/${id}-executions/options?limit=1`
const options = rows => ({models:{items:rows},protocol_ids:['fixed-protocol']})
const binding = {id:'checkpoint',task_id:'task-one',robot_ids:['panda'],control_mode:'pd_joint_delta_pos',
  checkpoint_sha256:'a'.repeat(64),execution_profile:'native-profile',status:'NATIVE_VALIDATION_PENDING'}
const start = props => harness('NativeModelBindings.tsx', {active:true,benchmarkId:'maniskill',refreshToken:0,onBenchmark(){},...props})

test('native catalog shows task/robot/control/hash and never turns a pending binding into admission', async () => {
  const h=start();assert.match(text(h.tree),/正在读取固定检查点/)
  find(h,url('maniskill'))[0].resolve(options([binding]));await h.flush()
  for(const value of ['task-one','panda','pd_joint_delta_pos','a'.repeat(64),'待原生验收']) assert.ok(text(h.tree).includes(value))
  assert.match(text(h.tree),/登记不代表安装完成/)
  const links=nodes(h.tree).filter(node=>node?.type==='a').map(node=>node.props.href)
  assert.ok(links.includes('#/evaluation/maniskill'));assert.ok(links.includes('#/evaluation/protocols?page=new&protocol=maniskill-visual-default.v1'))
  assert.equal(h.requests.some(request=>request.init.method==='POST'),false);h.unmount()
})

test('switching benchmark aborts previous read and late bindings cannot contaminate the current catalog', async () => {
  const h=start(), old=h.requests[0];h.update({benchmarkId:'simpler'})
  assert.equal(old.init.signal.aborted,true)
  find(h,url('simpler'))[0].resolve(options([{...binding,id:'octo-small',task_id:'bridge-task',configuration_id:'bridge'}]));await h.flush()
  old.resolve(options([{...binding,id:'late-panda'}]));await h.flush()
  assert.match(text(h.tree),/bridge-task/);assert.doesNotMatch(text(h.tree),/late-panda/);h.unmount()
})

test('refresh recovers a failed read and leaving the panel aborts the replacement request', async () => {
  const h=start();h.requests[0].reject(new Error('offline'));await h.flush()
  assert.ok(nodes(h.tree).some(node=>node?.props?.role==='alert'))
  h.update({refreshToken:1});assert.equal(h.requests.length,2)
  h.requests[1].resolve(options([]));await h.flush();assert.match(text(h.tree),/尚无登记/)
  h.update({refreshToken:2});const pending=h.requests[2];h.update({active:false})
  assert.equal(pending.init.signal.aborted,true);h.unmount()
})

test('shared Octo weights retain both task bindings instead of deduplicating meaningful combinations', async () => {
  const h=start({benchmarkId:'simpler'})
  h.requests[0].resolve(options([{...binding,id:'octo-small',configuration_id:'a'},
    {...binding,id:'octo-small',configuration_id:'b',task_id:'task-two'}]));await h.flush()
  assert.match(text(h.tree),/1\s+个固定检查点 ·\s+2\s+项登记/)
  assert.match(text(h.tree),/task-one/);assert.match(text(h.tree),/task-two/);h.unmount()
})
