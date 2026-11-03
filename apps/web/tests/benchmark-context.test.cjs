const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports: {}}
vm.runInNewContext(source.slice(0, source.indexOf("test('")) + '\nmodule.exports={harness,text};', {require, module: holder, __dirname, setImmediate, AbortController, URLSearchParams, Event, console})
const {harness, text} = holder.exports
const render = value => harness('BenchmarkContext.tsx', {value}, undefined, 'BenchmarkContext')
const context = {
  schema: 'benchmark-context.v1', benchmark_id: 'robocasa', protocol_id: 'target',
  checkpoint: {repository: 'official/source', revision: 'fixed-revision', path: 'pretrain/multitask/75000'},
  training: {track: 'multitask_pretraining', status: 'declared', task_group: null, data_fraction: null},
  evaluation: {splits: ['target'], role: 'pretraining_only_transfer'},
  comparability: {official_score_available: false, official_track_qualified: false, reference_pipeline_conformance: 'NOT_VERIFIED', reasons: ['需要对照验证']},
  sha256: 'frozen-context',
}

test('target pretraining evaluation stays distinct from target fine-tuned results', () => {
  const h = render(context), value = text(h.tree)
  assert.match(value, /仅预训练模型的迁移评测/)
  assert.match(value, /未声明经过 target 数据微调/)
  assert.match(value, /官方成绩资格\s+尚未取得/)
  assert.match(value, /需要对照验证/)
  assert.match(value, /fixed-revision/)
  assert.equal(h.requests.length, 0)
  h.unmount()
})

test('historical records without frozen provenance are not retroactively qualified', () => {
  const h = render(null)
  assert.match(text(h.tree), /历史记录未冻结训练与评测口径/)
  assert.doesNotMatch(text(h.tree), /已核实|可用/)
  h.unmount()
})

test('RoboTwin cotrain checkpoint does not imply verified training data', () => {
  const h = render({...context, training: {...context.training, track: 'cotrain_unspecified'}, evaluation: {splits: ['easy', 'hard'], role: 'cotrain_evaluation'}})
  assert.match(text(h.tree), /联合训练模型 · 训练数据口径待核实/)
  assert.match(text(h.tree), /easy \/ hard/)
  assert.doesNotMatch(text(h.tree), /target 数据微调/)
  h.unmount()
})
