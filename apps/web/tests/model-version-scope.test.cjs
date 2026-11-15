// Run: node --test apps/web/tests/model-version-scope.test.cjs
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const ts = require('../node_modules/typescript')
const {sourceFile, sourceSpecifier} = require('./source-files.cjs')
const modules = new Map()
function load(name) {
  if (modules.has(name)) return modules.get(name).exports
  const mod = {exports: {}}
  modules.set(name, mod)
  const code = ts.transpileModule(fs.readFileSync(sourceFile(name + '.ts'), 'utf8'), {
    compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022},
  }).outputText
  vm.runInNewContext(code, {module: mod, exports: mod.exports, URLSearchParams,
    require(dependency) {
      dependency = sourceSpecifier(name + '.ts', dependency)
      if (dependency === 'react') return {}
      if (dependency === './api') return {api() {throw new Error('Pure scope helpers must not request the API')}}
      if (dependency.startsWith('./')) return load(dependency.slice(2))
      throw new Error('Unexpected dependency: ' + dependency)
    },
  }, {filename: name + '.ts'})
  return mod.exports
}
const {modelVersionScope, modelExecutionHref, modelAdmissionLabel} = load('model-version-scope')
const {currentReadyModels, MODEL_ALGORITHMS, ROBOTWIN_EXECUTION_PROFILE, ROBOCASA_EXECUTION_PROFILE} = load('external-models')
const model = (values = {}) => ({id: 'fixed/version?one&two=three', algorithm: 'pi05-libero', model_kind: 'vision_language_action', status: 'READY', ...values})
const route = href => {
  const [pathname, query] = href.split('?')
  return {pathname, params: new URLSearchParams(query)}
}

test('current native options retain the latest ready registration per algorithm and profile', () => {
  const profile = 'libero-raw-two-camera-v1'
  const items = [
    model({id: 'pending', status: 'VALIDATING', execution_profile: profile}),
    model({id: 'new', execution_profile: profile}),
    model({id: 'old', io_profile_id: profile}),
    model({id: 'dual', execution_profile: ROBOTWIN_EXECUTION_PROFILE}),
    model({id: 'dual-old', io_profile_id: ROBOTWIN_EXECUTION_PROFILE}),
    model({id: 'mobile', execution_profile: ROBOCASA_EXECUTION_PROFILE}),
    model({id: 'groot', algorithm: 'groot17-libero10', execution_profile: profile}),
    model({id: 'oft', algorithm: 'oft-libero10', execution_profile: profile}),
    model({id: 'retired', algorithm: 'retired'}),
    model({id: 'wrong-kind', model_kind: 'other', execution_profile: 'other'}),
  ]
  assert.deepEqual(Array.from(currentReadyModels(items), item => item.id), ['new','dual','mobile','groot','oft'])
})

test('independent external releases remain selectable alongside the current native registration', () => {
  const external = [1,2,3,4,5,6].map(version => model({id: `external-${version}`, model_kind: 'external_policy_v2', version}))
  const selected = currentReadyModels([model({id: 'native'}), ...external, model({id: 'native-old'}), model({id: 'unchecked', model_kind: 'external_policy_v2', status: 'UNVERIFIED'})])
  assert.deepEqual(Array.from(selected, item => item.id), ['native', ...external.map(item => item.id)])
})

test('LIBERO checkpoints retain their fixed version and reject unrelated benchmarks', () => {
  for (const {id} of MODEL_ALGORITHMS) {
    const item = model({algorithm: id, execution_profile: 'libero-raw-two-camera-v1'})
    const scope = modelVersionScope(item)
    assert.equal(scope.view, 'libero')
    assert.equal(scope.benchmarkIds.join(','), 'libero')
    assert.match(scope.description, /LIBERO Panda/)
    assert.doesNotMatch(scope.description, /实验适配|仅控制一臂|保持底盘与躯干/)
    for (const benchmark of [undefined, 'libero']) {
      const destination = route(modelExecutionHref(item, benchmark))
      assert.equal(destination.pathname, '#/evaluation/libero')
      assert.equal(destination.params.get('algorithm'), id)
      assert.equal(destination.params.get('model'), item.id)
      assert.equal(destination.params.get('page'), 'new')
      assert.equal(destination.params.has('benchmark'), false)
      assert.equal(destination.params.has('quick'), false)
    }
    for (const benchmark of ['maniskill', 'simpler', 'robotwin', 'robocasa', 'robodojo'])
      assert.throws(() => modelExecutionHref(item, benchmark), /没有该 Benchmark/)
  }
})

test('native profiles route by either profile field without entering the single-arm adapter', () => {
  for (const [profile, view, robot, dimensions] of [
    [ROBOTWIN_EXECUTION_PROFILE, 'robotwin', 'ALOHA-AgileX', /14 维/],
    [ROBOCASA_EXECUTION_PROFILE, 'robocasa', 'PandaOmron', /12 维/],
  ]) {
    for (const field of ['execution_profile', 'io_profile_id']) {
      const item = model({[field]: profile})
      const scope = modelVersionScope(item)
      assert.equal(scope.view, view)
      assert.equal(scope.robot, robot)
      assert.equal(scope.benchmarkIds.join(','), view)
      assert.match(scope.io, dimensions)
      const destination = route(modelExecutionHref(item))
      assert.equal(destination.pathname, '#/evaluation/' + view)
      assert.equal(destination.params.get('model'), item.id)
      assert.equal(destination.params.get('algorithm'), item.algorithm)
      assert.equal(destination.params.has('benchmark'), false)
      assert.throws(() => modelExecutionHref(item, 'libero'), /没有该 Benchmark/)
    }
  }
})

test('external service declarations cannot expand the implemented physical target scope', () => {
  for (const {id} of MODEL_ALGORITHMS) {
    const item = model({algorithm: id, model_kind: 'external_policy_v2', descriptor: {targets: ['libero-panda-osc-v1', 'future-other-robot']}})
    const scope = modelVersionScope(item)
    assert.equal(scope.benchmarkIds.join(','), 'libero')
    assert.match(scope.description, /不代表任务成功率/)
    const destination = route(modelExecutionHref(item))
    assert.equal(destination.pathname, '#/evaluation/libero')
    assert.equal(destination.params.get('algorithm'), id)
    assert.equal(destination.params.get('model'), item.id)
    assert.equal(destination.params.get('page'), 'new')
    assert.equal(destination.params.has('benchmark'), false)
    assert.throws(() => modelExecutionHref(item, 'robotwin'), /没有该 Benchmark/)
  }
})

test('admission labels distinguish forward validation from deployment IO without implying task success', () => {
  assert.equal(modelAdmissionLabel(model()), '前向验证通过')
  assert.equal(modelAdmissionLabel(model({model_kind: 'external_policy_v2'})), '部署 I/O 检查通过')
  for (const kind of ['vision_language_action', 'external_policy_v2']) {
    for (const status of ['VALIDATING', 'REJECTED', 'UNVERIFIED']) {
      const label = modelAdmissionLabel(model({model_kind: kind, status}))
      assert.ok(label)
      assert.doesNotMatch(label, /可评测|成功率|^(前向验证通过|部署 I\/O 检查通过)$/)
    }
  }
})
