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
const url = id => `/${id}-executions/model-options`
const options = rows => ({items:rows})
const binding = {id:'checkpoint',task_id:'task-one',robot_ids:['panda'],control_mode:'pd_joint_delta_pos',
  checkpoint_sha256:'a'.repeat(64),execution_profile:'native-profile',status:'NATIVE_VALIDATION_PENDING'}
const start = props => harness('NativeModelBindings.tsx', {active:true,benchmarkId:'maniskill',refreshToken:0,onBenchmark(){},...props})

test('native catalog shows task/robot/control/hash and never turns a pending binding into admission', async () => {
  const h=start();assert.match(text(h.tree),/正在读取固定检查点/)
  find(h,url('maniskill'))[0].resolve(options([binding]));await h.flush()
  for(const value of ['task-one','panda','pd_joint_delta_pos','a'.repeat(64),'待原生验收']) assert.ok(text(h.tree).includes(value))
  assert.doesNotMatch(text(h.tree), /组策略/)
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
  h.requests[1].resolve({items:[],error:'镜像目录暂不可用'});await h.flush()
  assert.match(text(h.tree),/镜像目录暂不可用/);assert.doesNotMatch(text(h.tree),/个固定检查点|尚无登记/)
  h.update({refreshToken:2});h.requests[2].resolve(options([]));await h.flush();assert.match(text(h.tree),/尚无登记/)
  h.update({refreshToken:3});const pending=h.requests[3];h.update({active:false})
  assert.equal(pending.init.signal.aborted,true);h.unmount()
})

test('Octo appears once with separate weights, installed policies and all Bridge task bindings', async () => {
  const h = start({benchmarkId: 'simpler'})
  const ids = ['octo-small', 'octo-base']
  const tasks = ['one', 'two', 'three', 'four']
  const rows = ids.flatMap(id => [
    {
      id, name: id, robots: ['Google Robot', 'WidowX'],
      status: 'INSTALLED', execution_profile: 'simpler-visual-matching.v1',
    },
    ...tasks.map(task => ({...binding, id, task_id: task, configuration_id: id + '/' + task})),
  ])
  h.requests[0].resolve(options(rows))
  await h.flush()

  const headings = nodes(h.tree).filter(node => node?.type === 'h3')
  assert.deepEqual(Array.from(headings, text), ['Octo 1.0'])
  assert.match(text(h.tree), /1\s+组策略，\s*2\s+个固定检查点，\s*10\s+项登记/)
  const weights = nodes(h.tree).filter(node => node?.type === 'details')
  assert.equal(weights.length, 2)
  for (const [index, weight] of weights.entries()) {
    assert.ok(text(weight).includes(ids[index]))
    assert.match(text(weight), /已登记，待核验安装/)
    const pending = nodes(weight).filter(node => node?.props?.['data-status'] === 'NATIVE_VALIDATION_PENDING')
    assert.equal(pending.length, 4)
    for (const task of tasks) assert.ok(text(weight).includes(ids[index] + '/' + task))
  }
  h.unmount()
})

test('PPO groups by native profile and keeps each task weight and custom visual model distinct', async () => {
  const h = start()
  const ppo = {...binding, execution_profile: 'maniskill-ppo-state.v1', task_id: 'PickCube-v1'}
  const rgb = {
    id: 'rgb-sac', name: 'PickCube RGB SAC', tasks: ['PickCube-v1'],
    status: 'INSTALLED', execution_profile: 'maniskill-visual.v1',
  }
  h.requests[0].resolve(options([
    rgb,
    {...ppo, id: 'ppo-joint'},
    {...ppo, id: 'ppo-ee', control_mode: 'pd_ee_delta_pos', checkpoint_sha256: 'b'.repeat(64)},
    {...rgb, id: 'another-model'},
  ]))
  await h.flush()

  const articles = nodes(h.tree).filter(node => node?.type === 'article')
  assert.equal(articles.length, 3)
  const family = articles.find(article => nodes(article).some(node => node?.type === 'h3' && text(node) === 'PPO'))
  assert.match(text(family), /1\s+个任务的\s+2\s+份权重/)
  const weights = nodes(family).filter(node => node?.props?.className === 'native-model-weight')
  assert.equal(weights.length, 2)
  assert.match(text(weights[0]), /ppo-joint/)
  assert.ok(text(weights[0]).includes('a'.repeat(64)))
  assert.match(text(weights[1]), /pd_ee_delta_pos/)
  assert.ok(text(weights[1]).includes('b'.repeat(64)))
  assert.match(text(articles[0]), /rgb-sac/)
  assert.match(text(articles[2]), /another-model/)
  h.unmount()
})
