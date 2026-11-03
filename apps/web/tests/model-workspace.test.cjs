// Real components with deterministic hooks, promises, navigation and timers.
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8')
const moduleHarness = {exports: {}}
const prefix = source.slice(0, source.indexOf("test('")).replace("if (dependency === './api')", "if (dependency === './external-models') return load('external-models.ts'); if (dependency === './model-version-scope') return load('model-version-scope.ts'); if (dependency === './api')")
vm.runInNewContext(prefix + '\nmodule.exports = {harness,nodes,text,find};', {require, module: moduleHarness, __dirname, setImmediate, AbortController, URLSearchParams, Event, console})
const {harness, nodes, text, find} = moduleHarness.exports
const button = (h, name) => nodes(h.tree).find(node => node?.type === 'button' && text(node).trim() === name)
const child = (h, name) => nodes(h.tree).find(node => node?.type?.name === name)
const ready = (id, algorithm, profile) => ({id, name: id, algorithm, status:'READY', model_kind:'vision_language_action', execution_profile:profile, created_at:'2026-11-03T01:00:00Z'})
const models = [ready('single','pi05-libero'), ready('dual','pi05-libero','robotwin-aloha-agilex-joint.v1'), ready('mobile','pi05-libero','robocasa-pandaomron-pi05.v1'), ready('groot','groot17-libero10')]
async function center(routeHash = '#/evaluation/models') {
  const h = harness('ModelCenter.tsx', {routeHash, refreshToken:0, benchmarks:[], showNotice(){}, onCreated(){}})
  find(h, '/models')[0].resolve({items:models}); find(h, '/models/pretrained')[0].resolve({items:[]}); await h.flush()
  return h
}

test('version catalog includes every native profile and routes preserve the exact selection', async () => {
  const h = await center()
  assert.equal(child(h, 'ModelVersionCatalog').props.models.map(item => item.id).join(','), 'single,dual,mobile')
  child(h, 'ModelVersionCatalog').props.onSelect('dual'); await h.flush()
  assert.equal(new URLSearchParams(h.hash.split('?')[1]).get('model'), 'dual')
  assert.equal(child(h, 'ModelVersionCatalog').props.selectedId, 'dual')
  h.route('#/evaluation/models?algorithm=groot17-libero10&model=groot'); await h.flush()
  assert.equal(child(h, 'ModelVersionCatalog').props.models.map(item => item.id).join(','), 'groot')
  assert.equal(child(h, 'ModelVersionCatalog').props.selectedId, 'groot')
  h.route('#/evaluation/models?algorithm=pi05-libero&model=dual'); await h.flush()
  assert.equal(child(h, 'ModelVersionCatalog').props.selectedId, 'dual')
  h.unmount()
})

test('URL restores management page and distinct algorithm instances survive round trips', async () => {
  const h = await center('#/evaluation/models?algorithm=pi05-libero&tab=external')
  assert.equal(button(h, '外部模型接入').props['aria-pressed'], true)
  const algorithm = id => nodes(h.tree).find(node => node?.type === 'button' && nodes(node).some(item => item?.type === 'strong' && text(item) === id))
  algorithm('GR00T N1.7').props.onClick(); await h.flush()
  let registries = nodes(h.tree).filter(node => node?.type?.name === 'ExternalModelRegistry')
  assert.equal(registries.length, 2)
  assert.equal(registries.find(node => node.props.algorithm.id === 'pi05-libero').props.active, false)
  assert.equal(registries.find(node => node.props.algorithm.id === 'groot17-libero10').props.active, true)
  algorithm('π0.5').props.onClick(); await h.flush()
  registries = nodes(h.tree).filter(node => node?.type?.name === 'ExternalModelRegistry')
  assert.equal(registries.length, 2)
  assert.equal(registries.find(node => node.props.algorithm.id === 'pi05-libero').props.active, true)
  button(h, '安装与验证').props.onClick(); await h.flush()
  assert.equal(new URLSearchParams(h.hash.split('?')[1]).get('tab'), 'install')
  assert.equal(nodes(h.tree).filter(node => node?.type?.name === 'ExternalModelRegistry').every(node => !node.props.active), true)
  h.unmount()
})

test('leaving model workspace stops catalog polling and aborts pending reads', async () => {
  const h = await center(); const count = h.requests.length
  h.route('#/evaluation/protocols'); await h.advance(10000)
  assert.equal(h.requests.length, count)
  assert.equal(h.requests[0].init.signal.aborted, true)
  h.unmount()
})

test('missing explicit version never falls back to an executable model', () => {
  const h = harness('ModelVersionCatalog.tsx', {models, selectedId:'missing', loading:false, benchmarks:[], benchmarkId:'libero', onSelect(){}, onInstall(){}, onBenchmark(){}})
  assert.match(text(h.tree), /指定版本当前不可用/)
  assert.equal(nodes(h.tree).some(node => node?.type === 'a'), false)
  h.unmount()
})

test('catalog hides full evidence by default and preserves selected target in the action', () => {
  const h = harness('ModelVersionCatalog.tsx', {models:[models[0]], selectedId:'single', loading:false, benchmarks:[], benchmarkId:'robotwin', onSelect(){}, onInstall(){}, onBenchmark(){}})
  const link = nodes(h.tree).find(node => node?.type === 'a' && node.props.className === 'button primary')
  const params = new URLSearchParams(link.props.href.split('?')[1])
  assert.equal(params.get('model'), 'single'); assert.equal(params.get('benchmark'), 'robotwin')
  assert.match(text(h.tree), /单臂策略控制一侧/)
  const evidence = nodes(h.tree).find(node => node?.type === 'details' && node.props.className === 'model-version-evidence')
  assert.equal(evidence.props.open, undefined)
  h.unmount()
})

test('target from the model selection URL initializes execution compatibility without a LIBERO request', () => {
  const h = harness('ModelCenter.tsx', {active:true, initialBenchmark:'robotwin', model:models[0], benchmarks:[{id:'libero',tasks:[]},{id:'robotwin',tasks:[]}], refreshToken:0, showNotice(){}, onSelectRun(){}}, undefined, 'EvaluationWorkbench')
  assert.equal(h.requests.length, 1)
  assert.match(h.requests[0].url, /benchmark_id=robotwin/)
  h.unmount()
})


test('native versions expose their inline forward evidence without unavailable single-arm artifacts', () => {
  for (const model of models.slice(1, 3)) {
    const h = harness('ModelVersionCatalog.tsx', {models:[{...model, validation:{valid:true}}], selectedId:model.id, loading:false, benchmarks:[], benchmarkId:'', onSelect(){}, onInstall(){}, onBenchmark(){}})
    assert.match(text(h.tree), /模型前向检查记录/)
    assert.equal(nodes(h.tree).filter(node => node?.type === 'a' && node.props.download).length, 0)
    h.unmount()
  }
})

test('leaving during external selection aborts its response and cannot return to the former algorithm', async () => {
  const h = await center('#/evaluation/models?algorithm=pi05-libero&tab=external')
  child(h, 'ExternalModelRegistry').props.onSelect('external-version')
  const request = find(h, '/model-registry/versions/external-version')[0]
  h.route('#/evaluation/models?algorithm=groot17-libero10&tab=external'); await h.flush()
  assert.equal(request.init.signal.aborted, true)
  request.resolve({...ready('external-version','pi05-libero'), model_kind:'external_policy_v2'}); await h.flush()
  assert.match(h.hash, /algorithm=groot17-libero10/)
  assert.equal(child(h, 'ModelVersionCatalog').props.models.map(item => item.id).join(','), 'groot')
  h.unmount()
})
