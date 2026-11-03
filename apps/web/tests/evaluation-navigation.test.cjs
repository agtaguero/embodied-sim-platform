// Run: node --test apps/web/tests/evaluation-navigation.test.cjs
// Execute the real components in the shared deterministic hook harness.
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8')
const moduleHarness = {exports: {}}
const harnessSource = source.slice(0, source.indexOf("test('")).replace("if (dependency === './api')", "if (dependency === './external-models') return load('external-models.ts'); if (dependency === './protocol-comparison-state') return load('protocol-comparison-state.ts'); if (dependency === './protocol-plan-status') return load('protocol-plan-status.ts'); if (dependency === './api')").replace('scrollTo() {},', 'scrollTo() {}, confirm() { return false },')
const fetchHarness = harnessSource.replace("const context = {", "const context = {fetch: (url, init) => api(url.replace(/^\\/api/, ''), init).then(value => ({ok: true, status: 200, json: async () => value})),")
vm.runInNewContext(fetchHarness + '\nmodule.exports = {harness,nodes,text,find};', {require, module: moduleHarness, __dirname, setImmediate, AbortController, URLSearchParams, Event, console})
const {harness, nodes, text, find} = moduleHarness.exports
const control = (h, type, label) => nodes(h.tree).find(node => node?.type === type && node.props['aria-label'] === label)

test('the evaluation center forwards global refresh to the plan workspace',()=>{
  const h=harness('ModelCenter.tsx',{routeHash:'#/evaluation/protocols',refreshToken:0,benchmarks:[],showNotice(){},onCreated(){}})
  const workspace=()=>nodes(h.tree).find(n=>n?.type?.name==='ProtocolPlansPanel')
  assert.equal(workspace().props.refreshToken,0);h.update({refreshToken:7});assert.equal(workspace().props.refreshToken,7)
  h.unmount()
})

test('evaluation navigation retains task workflows without the redundant benchmark directory', () => {
  const h = harness('App.tsx', {routeHash: '#/evaluation/composed'})
  assert.doesNotMatch(text(h.tree), /Benchmark 目录/)
  assert.match(text(h.tree), /批量评测/)
  assert.match(text(h.tree), /结果对比/)
  assert.equal(h.hash, '#/evaluation/composed')
  h.unmount()
})

test('retired benchmark directory links open saved plans and preserve encoded context', () => {
  for (const query of ['', '?plan=saved%2Fplan&benchmark=libero']) {
    const h = harness('App.tsx', {routeHash: '#/evaluation/benchmarks' + query})
    assert.equal(h.hash, '#/evaluation/protocols' + query)
    assert.match(text(h.tree), /评测方案/)
    assert.doesNotMatch(text(h.tree), /Benchmark 目录/)
    h.unmount()
  }
})

test('single-model execution pauses reads while hidden and retains the unsubmitted seed', async () => {
  const benchmark = {id: 'libero', name: 'LIBERO', backends: [], tasks: [{id: 'task', name: 'Task', suite: 'libero_10'}]}
  const h = harness('ModelCenter.tsx', {active: false, model: {id: 'model'}, benchmarks: [benchmark], refreshToken: 0, showNotice() {}, onSelectRun() {}}, undefined, 'EvaluationWorkbench')
  assert.equal(h.requests.length, 0)
  h.update({active: true})
  assert.equal(h.requests.length, 1)
  h.requests[0].resolve({items: [{task_id: 'task', level: 'DIRECT', readiness: 'READY', runnable: true}]}); await h.flush()
  const seedLabel = nodes(h.tree).find(node => node?.type === 'label' && text(node).startsWith('起始随机种子'))
  const seed = nodes(seedLabel).find(node => node?.type === 'input')
  assert.ok(seed)
  seed.props.onChange({target: {value: '123'}}); await h.flush()
  h.update({active: false, refreshToken: 1})
  await h.advance(10000)
  assert.equal(h.requests.length, 1)
  h.update({active: true})
  assert.equal(h.requests.length, 2)
  const restored = nodes(h.tree).find(node => node?.type === 'label' && text(node).startsWith('起始随机种子'))
  assert.equal(nodes(restored).find(node => node?.type === 'input').props.value, 123)
  h.update({active: false})
  assert.equal(h.requests[1].init.signal.aborted, true)
  h.unmount()
})

test('fixed execution workspace restores exactly the requested plan and keeps the loaded controller on re-entry', async () => {
  const h = harness('ProtocolExecutionPanel.tsx', {planId: 'saved-plan', active: true, onNavigate() {}}, undefined, 'ProtocolExecutionWorkspace')
  assert.equal(h.requests.map(item => item.url).join(','), '/protocol-plans/saved-plan')
  h.requests[0].resolve({id: 'saved-plan', archived: false, plan: {protocol: {id: 'libero-full130-platform-adapter.v2'}, classification: 'official_subset'}}); await h.flush()
  assert.equal(nodes(h.tree).find(node => node?.type?.name === 'ProtocolExecutionPanel').props.plan.id, 'saved-plan')
  h.update({active: false}); h.update({active: true})
  assert.equal(h.requests.length, 2)
  assert.equal(nodes(h.tree).find(node => node?.type?.name === 'ProtocolExecutionPanel').props.plan.id, 'saved-plan', 're-entry retains the loaded detail while refreshing')
  h.update({planId: 'missing-plan'})
  assert.equal(h.requests[2].url, '/protocol-plans/missing-plan')
  h.requests[2].reject(new Error('not found')); await h.flush()
  assert.match(text(h.tree), /指定计划读取失败/)
  assert.equal(nodes(h.tree).some(node => node?.type?.name === 'ProtocolExecutionPanel'), false)
  h.unmount()
})

test('standalone comparison defaults to all plans and stops reading after leaving', async () => {
  const h = harness('ProtocolComparisonPanel.tsx', {active: false})
  assert.equal(h.requests.length, 0)
  h.update({active: true})
  assert.equal(control(h, 'select', '比较记录范围').props.value, 'all')
  assert.equal(h.requests.length, 1)
  assert.equal(h.requests[0].url.includes('plan_id='), false)
  h.update({active: false})
  assert.equal(h.requests[0].init.signal.aborted, true)
  await h.advance(10000)
  assert.equal(h.requests.length, 1)
  h.unmount()
})

test('RoboCasa URL plan outside the options page remains selected and never falls back to the latest plan', async () => {
  const navigation = new URLSearchParams({plan: 'requested-plan'})
  const h = harness('RobocasaEvaluationsPanel.tsx', {active: true, navigation})
  find(h, '/robocasa-executions/options?offset=0&limit=20')[0].resolve({plans: {items: [{id: 'latest-plan', name: 'Latest', protocol_id: 'robocasa-target50-pretrain.v2', executable: true, archived: false}], total: 21}, models: {items: [], reasons: []}, capacity: {accepting: true, active_count: 0, waiting_count: 0}})
  await h.flush()
  const pinned = find(h, '/protocol-plans/requested-plan')
  assert.equal(pinned.length, 1)
  pinned[0].resolve({id: 'requested-plan', name: 'Requested', archived: false, plan: {sha256: 'exact-digest', protocol: {id: 'robocasa-target50-pretrain.v2'}}}); await h.flush()
  assert.equal(control(h, 'select', 'RoboCasa 固定方案').props.value, 'requested-plan')
  assert.match(text(control(h, 'select', 'RoboCasa 固定方案')), /Requested.*指定方案/)
  control(h, 'input', 'RoboCasa 任务名称').props.onChange({target: {value: 'Unsubmitted draft'}}); await h.flush()
  h.update({active: false}); const before = h.requests.length
  await h.advance(10000)
  assert.equal(h.requests.length, before)
  h.update({active: true})
  assert.equal(control(h, 'input', 'RoboCasa 任务名称').props.value, 'Unsubmitted draft')
  assert.equal(control(h, 'select', 'RoboCasa 固定方案').props.value, 'requested-plan')
  h.unmount()
})

test('a URL execution belonging to another plan is never displayed under the requested plan', async () => {
  const h = harness('ProtocolExecutionPanel.tsx', {active: true, plan: {id:'requested',protocolId:'libero-full130-platform-adapter.v2',archived:false,classification:'custom'}, navigation:new URLSearchParams({execution:'other-execution'})})
  find(h, '/protocol-executions/other-execution')[0].resolve({id:'other-execution',plan_id:'different-plan',status:'succeeded'})
  await h.flush()
  assert.match(text(h.tree), /指定执行不属于此固定计划/)
  assert.equal(nodes(h.tree).some(node=>node?.props?.['aria-label']==='冻结执行详情'),false)
  h.unmount()
})

for (const [entry, base, name, protocol] of [
  ['RobotwinEvaluationsPanel.tsx', '/robotwin-executions', 'RoboTwin', 'robotwin-easy-hard.v2'],
  ['RobocasaEvaluationsPanel.tsx', '/robocasa-executions', 'RoboCasa', 'robocasa-target50-pretrain.v2'],
]) {
  test(`${name} rejects a mismatched native execution and clears it when Back removes its URL id`, async () => {
    const h = harness(entry, {active: true, navigation: new URLSearchParams({plan: 'requested', execution: 'foreign'})})
    find(h, `${base}/foreign`)[0].resolve({id:'foreign',plan_id:'different',name:'Foreign execution',status:'COMPLETE',streams:[]})
    await h.flush()
    assert.match(text(h.tree), /不属于链接中的(?:固定计划|方案)/)
    assert.doesNotMatch(text(h.tree), /Foreign execution/)
    assert.equal(control(h, 'input', '候选总预算'), undefined)
    h.update({navigation:new URLSearchParams({plan:'requested'})})
    await h.flush()
    assert.doesNotMatch(text(h.tree), /不属于链接中的(?:固定计划|方案)/)
    assert.equal(nodes(h.tree).some(node => node?.props?.['aria-label'] === `${name} 执行详情`), false)
    h.unmount()
  })
}
