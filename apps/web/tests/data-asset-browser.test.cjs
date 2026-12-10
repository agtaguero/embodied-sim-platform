const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const ts = require('../node_modules/typescript')
const mod = {exports: {}}
vm.runInNewContext(ts.transpileModule(fs.readFileSync(require('./source-files.cjs').sourceFile('data-asset-browser.ts'), 'utf8'), {
  compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022},
}).outputText, {module: mod, exports: mod.exports})
const {datasetRows, sourceRows, assetRow} = mod.exports
const plain = value => JSON.parse(JSON.stringify(value))
const version = (id, extra = {}) => ({id, version: 1, created_at: '2026-11-04', availability: 'REGISTERED', archived: false,
  descriptor: {scope: {benchmark_id: null, task_ids: ['push_cube']}, publication: {kind: 'CUSTOM_SOURCE'}, process: {kind: 'REGISTRATION', method_id: ''}, lineage: {}}, ...extra})
const asset = (v, extra = {}) => ({id: 'a-' + v.id, name: 'dataset-gen-' + v.id, description: '', latest_version: v, ...extra})
const manifest = (id, extra = {}) => ({id, task_id: 'push_cube', created_at: '2026-11-04', status: 'READY', accepted_episodes: 3, recipe_id: 'script-push', ...extra})

test('unifies bound managed, unbound published and model rollout without promoting registration', () => {
  const registered = asset(version('registered'))
  const managed = asset(version('managed', {managed_binding: {dataset_id: 'd-managed'}}))
  const rollout = asset(version('rollout', {rollout_binding: {report: {outcome: 'TASK_FAILURE'}}}))
  const rows = datasetRows([registered, managed, rollout], [manifest('d-managed'), manifest('d-unbound')])
  assert.deepEqual(plain(rows.map(row => row.key).sort()), ['d-unbound', 'managed', 'rollout'])
  assert.equal(rows.find(row => row.key === 'managed').count, 3)
  assert.equal(rows.find(row => row.key === 'rollout').count, 1)
  assert.equal(rows.find(row => row.key === 'rollout').quality, '任务未成功')
  assert.equal(rows.find(row => row.key === 'rollout').datasetId, undefined)
})

test('bound and unbound teleoperation datasets use recorded provenance even with a historical import descriptor', () => {
  const capture = manifest('cap', {trajectory_method: 'HUMAN_TELEOPERATION'})
  const v = version('cap', {managed_binding: {dataset_id: capture.id}, trajectory_method: capture.trajectory_method})
  v.descriptor.process = {kind: 'DIRECT_IMPORT', method_id: 'pick-cube'}
  for (const row of [...datasetRows([asset(v)], []), ...datasetRows([], [capture])]) {
    assert.match(row.title, /遥操采集/)
    assert.match(row.method, /遥操采集/)
    assert.doesNotMatch(row.method, /导入/)
  }
})

test('derived metadata never hides earlier real dataset versions', () => {
  const original = version('v1', {rollout_binding: {report: {outcome: 'SUCCESS'}}})
  const derived = version('v2', {version: 2})
  const rows = datasetRows([asset(derived, {versions: [derived, original]})], [])
  assert.deepEqual(plain(rows.map(row => row.versionId)), ['v1'])
})

test('resolved evidence supplies scope while immutable declarations and publication remain intact', () => {
  const v = version('scope', {resolved_scope: {benchmark_id: 'libero', task_ids: ['open_drawer'], status: 'verified'}})
  const before = JSON.stringify(v), row = assetRow(asset(v), v)
  assert.equal(row.benchmark, 'libero'); assert.equal(row.task, 'open drawer')
  assert.equal(row.publication, 'CUSTOM_SOURCE'); assert.equal(JSON.stringify(v), before)
  const unresolved = {...v, resolved_scope: {benchmark_id: null, task_ids: [], status: 'conflict'}}
  assert.equal(assetRow(asset(unresolved), unresolved).benchmark, '')
})

test('source browser keeps original registration after derivation and excludes platform outputs', () => {
  const original = version('source'), derived = version('derived', {version: 2, descriptor: {...original.descriptor, publication: {kind: 'PLATFORM_DERIVED'}}})
  const rows = sourceRows([asset(derived, {versions: [derived, original]}), asset(derived)], [])
  assert.deepEqual(plain(rows.map(row => row.versionId)), ['source'])
  assert.equal(rows[0].count, null)
})

test('generated failure does not become imported or verified through a presentation fallback', () => {
  const rows = datasetRows([], [manifest('dataset-gen-1', {native_success_verified: false, format_verified: false})])
  assert.match(rows[0].title, /push cube/)
  assert.doesNotMatch(rows[0].title, /dataset-gen|导入/)
  assert.equal(rows[0].quality, '校验状态见清单')
})

test('imported data shows independent format and native-success states', () => {
  const row = datasetRows([], [manifest('import-1', {source_archive_sha256: 'abc', format_verified: true, native_success_verified: false})])[0]
  assert.match(row.title, /导入数据/)
  assert.equal(row.quality, '格式已核验；任务成功未验证')
})
