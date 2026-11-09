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

test('retired batch deep links return to current plans without reinterpreting old IDs', () => {
  const h = harness('App.tsx', {routeHash: '#/evaluation/composed?plan=old-batch&run=old-run'})
  assert.doesNotMatch(text(h.tree), /Benchmark 目录/)
  assert.doesNotMatch(text(h.tree), /批量评测/)
  assert.match(text(h.tree), /结果对比/)
  assert.equal(h.hash, '#/evaluation/protocols')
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
