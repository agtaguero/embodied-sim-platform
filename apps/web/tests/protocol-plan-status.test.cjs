// Run: node --test apps/web/tests/protocol-plan-status.test.cjs
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const ts = require('../node_modules/typescript')
const mod = {exports: {}}
const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/protocol-plan-status.ts'), 'utf8'), {
  compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022},
}).outputText
vm.runInNewContext(code, {module: mod, exports: mod.exports}, {filename: 'protocol-plan-status.ts'})
const {protocolInfo, planAvailability} = mod.exports
const supported = [
  ['libero-benchmark-default.v1', 'libero', '基准作者默认规则'],
  ['libero-full130-reference.v1', 'libero', '历史自定义实验'],
  ['libero-full130-platform-adapter.v2', 'libero', '历史自定义实验'],
  ['robotwin-serial-native.v3', 'robotwin', '官方原生流程 · 待完整验收'],
  ['robocasa-target50-pretrain.v3', 'robocasa', '原生同划分评测'],
  ['robocasa-target50-target.v3', 'robocasa', '原生迁移测试'],
  ['robodojo-simulation42.v1', 'robodojo', '原生验收待完成'],
  ['maniskill-ppo-readme-example.v1', 'maniskill', '官方示例 · 待原生验收'],
  ['maniskill-ppo-checkpoints.v1', 'maniskill', '自定义 · 待原生验收'],
]
const record = (id = supported[0][0], overrides = {}) => ({
  archived: false, binding: {catalog_status: 'current', planner_status: 'current'},
  plan: {protocol: {id}}, ...overrides,
})

test('Simpler navigates to input checks without claiming native qualification', () => {
  const info = protocolInfo('simpler-octo-bridge.v1')
  assert.equal(info.canCreatePlan, true)
  assert.equal(info.view, 'simpler')
  assert.match(info.reason, /576例/)
  assert.match(info.reason, /不作为环境reset seed/)
  assert.equal(planAvailability(record('simpler-octo-bridge.v1')).canExecute, true)
})

test('only exact current protocols offer their own qualification workspace', () => {
  for (const [id, view, label] of supported) {
    const info = protocolInfo(id)
    assert.equal(info.view, view)
    assert.equal(info.label, label)
    assert.ok(info.title && info.benchmark && info.modelScope && info.reason)
    const status = planAvailability(record(id))
    assert.equal(status.canExecute, true)
    assert.equal(status.view, view)
    assert.equal(status.label, '待检查执行资格')
    assert.doesNotMatch(status.label, /可执行|READY|已通过/)
    assert.match(status.reason, /不表示执行资格通过/)
    for (const unknown of [id + '.future', id.toUpperCase(), ' ' + id, id + ' ']) {
      assert.equal(protocolInfo(unknown).view, null)
      assert.equal(planAvailability(record(unknown)).canExecute, false)
    }
  }
})

test('historical and unknown protocols never fall back to LIBERO', () => {
  for (const id of ['libero-full130-platform-adapter.v1', 'robotwin-easy-hard.v1', 'robotwin-easy-hard.v2',
    'robocasa-target50-pretrain.v1', 'robocasa-target50-target.v1',
    'robocasa-target50-pretrain.v2', 'robocasa-target50-target.v2']) {
    assert.equal(protocolInfo(id).label, '历史协议')
    assert.equal(protocolInfo(id).view, null)
    const status = planAvailability(record(id))
    assert.equal(status.canExecute, false)
    assert.equal(status.view, null)
    assert.match(status.reason, /不能自动升级/)
  }
  for (const id of ['', 'future.v1', 'libero-full130-reference.v2', 'robodojo-simulation42.v2', 'constructor', '__proto__']) {
    assert.equal(protocolInfo(id).label, '未知协议')
    assert.equal(protocolInfo(id).canCreatePlan, false)
    assert.equal(planAvailability(record(id)).view, null)
    assert.equal(planAvailability(record(id)).canExecute, false)
  }
})

test('ManiSkill metadata distinguishes the official example from custom candidates without granting native admission', () => {
  for (const id of ['maniskill-ppo-readme-example.v1', 'maniskill-ppo-checkpoints.v1']) {
    const info = protocolInfo(id)
    assert.equal(info.benchmark, 'ManiSkill')
    assert.equal(info.canCreatePlan, true)
    assert.equal(info.view, 'maniskill')
    assert.equal(planAvailability(record(id)).canExecute, true)
    assert.match(info.label, /待原生验收/)
  }
  assert.match(protocolInfo('maniskill-ppo-readme-example.v1').label, /官方示例/)
  assert.match(protocolInfo('maniskill-ppo-checkpoints.v1').label, /自定义/)
})

test('archive and any missing or noncurrent binding close qualification navigation', () => {
  const archived = planAvailability(record(undefined, {archived: true}))
  assert.equal(archived.label, '已归档')
  assert.equal(archived.canExecute, false)
  assert.equal(archived.view, null)
  for (const id of supported.map(item => item[0])) {
    const missing = planAvailability(record(id, {binding: undefined}))
    assert.equal(missing.canExecute, false)
    assert.match(missing.reason, /协议目录身份状态未知/)
    assert.match(missing.reason, /规划器身份状态未知/)
    for (const catalog of ['current', 'changed', 'unavailable', 'future', '', undefined]) {
      for (const planner of ['current', 'changed', 'unavailable', 'future', '', undefined]) {
        if (catalog === 'current' && planner === 'current') continue
        const status = planAvailability(record(id, {binding: {catalog_status: catalog, planner_status: planner}}))
        assert.equal(status.canExecute, false, `${id}: ${catalog}/${planner}`)
        assert.equal(status.view, null)
        assert.doesNotMatch(status.label, /可执行|READY/)
      }
    }
  }
})

test('changed and unavailable identities remain explicit even for archived or historical snapshots', () => {
  for (const archived of [false, true]) {
    for (const id of [supported[0][0], 'robocasa-target50-target.v1', 'robodojo-simulation42.v1']) {
      for (const [catalog, planner] of [['changed', 'unavailable'], ['unavailable', 'changed']]) {
        const value = record(id, {archived, binding: {catalog_status: catalog, planner_status: planner}})
        const before = JSON.stringify(value)
        const status = planAvailability(value)
        assert.match(status.reason, new RegExp(`协议目录身份${catalog === 'changed' ? '已变化' : '不可用'}`))
        assert.match(status.reason, new RegExp(`规划器身份${planner === 'changed' ? '已变化' : '不可用'}`))
        assert.equal(status.canExecute, false)
        assert.equal(status.view, null)
        assert.equal(JSON.stringify(value), before, 'reading availability must preserve the saved snapshot')
      }
    }
  }
})

test('protocol descriptions preserve reference limitations and native model boundaries', () => {
  assert.match(protocolInfo('libero-benchmark-default.v1').reason, /20 回合.*0–19.*128×128.*5 步.*600 步.*2600/)
  assert.match(protocolInfo('libero-full130-reference.v1').reason, /不代表已复现官方评测流水线/)
  assert.match(protocolInfo('libero-full130-platform-adapter.v2').reason, /不代表官方排行榜成绩/)
  assert.match(protocolInfo('robotwin-serial-native.v3').modelScope, /π0.5.*Aloha-AgileX.*独立 checkpoint/)
  assert.match(protocolInfo('robotwin-serial-native.v3').reason, /不能复用LIBERO单臂模型资格/)
  assert.match(protocolInfo('robocasa-target50-pretrain.v3').modelScope, /PandaOmron.*pretrain checkpoint/)
  const target = protocolInfo('robocasa-target50-target.v3')
  assert.match(target.modelScope, /pretrain checkpoint.*迁移测试/)
  assert.match(target.reason, /不表示已使用 target 专属训练权重/)
})
