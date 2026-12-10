const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), moduleHarness = {exports: {}}
const prefix = source.slice(0, source.indexOf("test('")).replace('const context = {', 'const context = {fetch: api,')
vm.runInNewContext(prefix + '\nmodule.exports={harness,nodes,text,find};', {require, module: moduleHarness, __dirname, setImmediate, AbortController, URLSearchParams, Event, console})
const {harness, nodes, text, find} = moduleHarness.exports
const nav = values => new URLSearchParams(values)
const button = (h, label) => nodes(h.tree).find(n => n?.type === 'button' && text(n).replace(/\s/g, '') === label.replace(/\s/g, ''))
const control = (h, type, label) => nodes(h.tree).find(n => n?.type === type && n.props['aria-label'] === label)
const response = (value, status = 200) => ({ok: status >= 200 && status < 300, status, json: async () => value})
const choice = (id, source_kind = 'libero_native', plan_id = 'p') => ({id, plan_id, plan_name: 'Plan ' + plan_id, model_id: 'model-' + id, model_name: 'Model ' + id, source_kind, status: source_kind === 'libero_native' ? 'succeeded' : 'INCOMPLETE', protocol: {id: 'protocol'}, classification: 'custom', capture: false, created_at: '2026-11-03T00:00:00Z', counts: {}, denominators: {}, progress: {completed_cases: 2, finished_cases: 2, successes: 1, denominator: 2, coverage: 1, success_rate: 0.5}})
const snapshotId = 'pcr-' + 'a'.repeat(64)
const snapshot = (source = 'libero_native') => ({id: snapshotId, sha256: 'a'.repeat(64), execution_ids: ['old-120', 'old-250'], created_at: '2026-11-03T00:00:00Z', expires_at: '2099-11-03T00:00:00Z', download_url: '/api/protocol-comparisons/' + snapshotId + '/export', bytes: 100, schema_version: 'protocol-comparison-snapshot.v1', report_schema_version: 'protocol-execution-comparison.v2', score_comparison_available: true, same_conditions: true, conditions_complete: true, condition_issues: {}, differences: [], reasons: [], pairwise: [{left_execution_id: 'old-120', right_execution_id: 'old-250', success_rate_difference: 0.1}], executions: ['old-120', 'old-250'].map(id => ({...choice(id, source), results_complete: true, task_failures: 1, case_count: 2, comparison_scope: 'reference_saved_protocol_cases', group_summaries: {suites: [], tasks: []}}))})
function panel(values = {}, planId = 'p') {
  const changes = [], navigationModes = []
  const h = harness('ProtocolComparisonPanel.tsx', {active: true, planId, navigation: nav(values), onNavigate: (patch, replace) => {changes.push(patch); navigationModes.push(replace)}})
  h.changes = changes
  h.navigationModes = navigationModes
  return h
}
async function resolveSelections(h, source = 'libero_native') {
  for (const id of ['old-120', 'old-250']) find(h, '/protocol-comparison-sources/executions/' + id).at(-1).resolve(choice(id, source))
  await h.flush()
}

test('URL restores exact selected records beyond all list pages without scanning and reports missing IDs', async () => {
  const h = panel({executions: 'old-120,old-250'})
  assert.equal(h.requests.filter(r => r.url.startsWith('/protocol-comparison-sources/native/libero_native?')).length, 1)
  find(h, '/protocol-comparison-sources/executions/old-120')[0].resolve(choice('old-120'))
  find(h, '/protocol-comparison-sources/executions/old-250')[0].reject(new Error('记录不存在'))
  await h.flush()
  assert.match(text(h.tree), /old-250/); assert.match(text(h.tree), /不会替换为其他记录/)
  assert.equal(button(h, '生成比较报告').props.disabled, true)
  assert.equal(h.requests.some(r => r.init.method === 'POST'), false)
  h.unmount()
})

test('source mismatch never silently substitutes a saved selection', async () => {
  const h = panel({source: 'robotwin_serial_native', executions: 'old-120'})
  find(h, '/protocol-comparison-sources/executions/old-120')[0].resolve(choice('old-120'))
  await h.flush(); assert.match(text(h.tree), /执行身份或来源与链接不符/); h.unmount()
})

test('source changes clear selected records and report before navigation', async () => {
  const h = panel({executions: 'old-120,old-250', report: snapshotId})
  control(h, 'select', '比较执行来源').props.onChange({target: {value: 'robotwin_serial_native'}})
  assert.equal(h.changes[0].source, 'robotwin_serial_native'); assert.equal(h.navigationModes[0], false); assert.equal(h.changes[0].executions, undefined); assert.equal(h.changes[0].report, undefined)
  h.unmount()
})

test('plan changes clear carried selections, while explicit new deep links and back navigation restore exact records', async () => {
  const h = panel({executions: 'old-120,old-250'})
  const old = find(h, '/protocol-comparison-sources/executions/old-120')[0]
  h.update({planId: 'other'}); assert.equal(old.init.signal.aborted, true)
  assert.ok(h.changes.some(patch => Object.hasOwn(patch, 'executions') && patch.executions === undefined)); assert.equal(h.navigationModes[0], true)
  h.update({navigation: nav({})}); await h.flush(); assert.match(text(h.tree), /已选择\s+0/)
  h.update({planId: 'p', navigation: nav({executions: 'old-120,old-250'})})
  assert.equal(find(h, '/protocol-comparison-sources/executions/old-120').length >= 2, true)
  old.resolve(choice('old-120')); await h.flush(); assert.doesNotMatch(text(h.tree), /Model old-120/)
  await resolveSelections(h); assert.match(text(h.tree), /Model old-120/); h.unmount()
})

test('scope and list pagination preserve selections and snapshot locator', async () => {
  const values = {executions: 'old-120,old-250', report: snapshotId}
  const h = panel(values); await resolveSelections(h)
  button(h, '调整选择').props.onClick(); await h.flush()
  control(h, 'select', '比较记录范围').props.onChange({target: {value: 'all'}})
  assert.equal(Object.hasOwn(h.changes[0], 'executions'), false); assert.equal(Object.hasOwn(h.changes[0], 'report'), false)
  h.update({navigation: nav({...values, scope: 'all', offset: '10'})})
  assert.equal(find(h, '/protocol-comparison-sources/executions/old-120').length, 1)
  assert.ok(find(h, '/protocol-comparison-sources/native/libero_native?offset=10&limit=10')[0]); assert.match(text(h.tree), /已选择\s+2/); h.unmount()
})

test('refresh restores the saved snapshot with GET only and no eager case reads', async () => {
  const h = panel({executions: 'old-120,old-250', report: snapshotId})
  find(h, '/api/protocol-comparisons/' + snapshotId)[0].resolve(response(snapshot()))
  await h.flush()
  const report = nodes(h.tree).find(n => n?.type?.name === 'Report')
  assert.equal(report.props.report.id, snapshotId); assert.equal(report.props.area, 'summary')
  assert.equal(h.requests.some(r => r.url.includes('/cases') || r.init.method === 'POST'), false); h.unmount()
})

test('expired or mismatched reports are explicit and never replaced automatically', async () => {
  for (const status of [404, 410]) {
    const h = panel({executions: 'old-120,old-250', report: snapshotId})
    find(h, '/api/protocol-comparisons/' + snapshotId)[0].resolve(response({detail: '快照不存在'}, status))
    await h.flush(); assert.match(text(h.tree), /当前链接保留，不自动生成替代报告/)
    assert.equal(h.requests.some(r => r.init.method === 'POST'), false); assert.equal(h.changes.length, 0); h.unmount()
  }
  const h = panel({executions: 'old-120,old-250', report: snapshotId})
  find(h, '/api/protocol-comparisons/' + snapshotId)[0].resolve(response({...snapshot(), execution_ids: ['foreign', 'old-250']}))
  await h.flush(); assert.match(text(h.tree), /快照与链接中的执行选择不一致/); h.unmount()
})

test('hiding cancels pending reads and comparison creation; late report cannot write old navigation', async () => {
  const h = panel({executions: 'old-120,old-250'}); await resolveSelections(h)
  button(h, '生成比较报告').props.onClick(); await h.flush()
  const pending = find(h, '/api/protocol-comparisons')[0]
  assert.deepEqual(JSON.parse(pending.init.body), {execution_ids: ['old-120', 'old-250']})
  h.update({active: false}); assert.equal(pending.init.signal.aborted, true)
  assert.equal(h.requests.every(r => r.init.signal.aborted), true)
  pending.resolve(response(snapshot())); await h.flush(); assert.equal(h.changes.length, 0); assert.equal(h.tree, null); h.unmount()
})

test('new snapshot creation stores its ID and selected IDs in navigation', async () => {
  const h = panel({executions: 'old-120,old-250'}); await resolveSelections(h)
  button(h, '生成比较报告').props.onClick(); await h.flush()
  find(h, '/api/protocol-comparisons')[0].resolve(response(snapshot())); await h.flush()
  assert.equal(h.changes[0].report, snapshotId); assert.equal(h.changes[0].executions, 'old-120,old-250'); assert.equal(h.navigationModes[0], false); h.unmount()
})

test('attempt history counts retries and shows each attempt reason', () => {
  const attempts = [
    {ordinal: 1, attempt: 1, status: 'interrupted', outcome: 'timeout', metadata: {reason: '超时恢复'}, run_id: 'r1'},
    {ordinal: 2, attempt: 2, status: 'failed', events: [{metadata: {reason: '执行异常'}}], run_id: 'r2'},
    {ordinal: 3, attempt: 3, status: 'succeeded', run_id: 'r3'},
  ]
  const h = harness('ProtocolComparisonPanel.tsx', {attempts}, undefined, 'AttemptHistory')
  const rendered = text(h.tree)
  assert.match(rendered, /3\s*次尝试，\s*2\s*次重试/)
  for (const value of ['超时恢复', '执行异常', 'r1', 'r3']) assert.ok(rendered.includes(value), value)
  assert.doesNotMatch(rendered, /候选/); h.unmount()
})

test('native internal differences follow frozen evidence without claiming official conformance', () => {
  const h = panel({source: 'robotwin_serial_native'}); assert.match(text(h.tree), /不代表官方成绩/); h.unmount()
  const report = snapshot('robotwin_serial_native'); report.executions[0].reference_pipeline_conformance = 'NOT_VERIFIED'
  const r = harness('ProtocolComparisonPanel.tsx', {report, area: 'summary', evidenceId: '', onNavigate() {}}, undefined, 'Report')
  assert.match(text(r.tree), /个百分点/); assert.match(text(r.tree), /不提供官方基准分数/)
  assert.equal(nodes(r.tree).some(n => n?.type?.name === 'CaseTable'), false)
  const href = nodes(r.tree).find(n => n?.type === 'a' && text(n) === '返回具体任务').props.href
  assert.equal(href, '#/evaluation/robotwin?plan=p&execution=old-120')
  r.update({report: {...report, score_comparison_available: false, conditions_complete: false}})
  assert.doesNotMatch(text(r.tree), /个百分点/); r.unmount()
})

test('retired sources only read saved reports and never list or create old executions', async () => {
  const h = panel({source: 'protocol_cases', executions: 'old-120,old-250', report: snapshotId})
  await resolveSelections(h, 'protocol_cases')
  find(h, '/api/protocol-comparisons/' + snapshotId)[0].resolve(response(snapshot('protocol_cases')))
  await h.flush(); button(h, '调整选择').props.onClick(); await h.flush()
  assert.match(text(h.tree), /此来源已退役/)
  assert.equal(button(h, '更新比较快照').props.disabled, true)
  assert.equal(h.requests.some(r => r.url.startsWith('/protocol-executions?') || r.url.includes('/native/')), false)
  assert.equal(h.requests.some(r => r.init.method === 'POST'), false); h.unmount()
})

test('case evidence is lazy and exact, while pagination and hiding cancel stale page requests', async () => {
  const report = snapshot()
  const r = harness('ProtocolComparisonPanel.tsx', {report, area: 'cases', evidenceId: 'old-250', onNavigate() {}}, undefined, 'Report')
  assert.equal(nodes(r.tree).find(n => n?.type?.name === 'CaseTable').props.execution.id, 'old-250')
  r.update({evidenceId: 'missing'}); assert.equal(nodes(r.tree).some(n => n?.type?.name === 'CaseTable'), false); assert.match(text(r.tree), /不会替换成其他执行/); r.unmount()
  const execution = {...report.executions[0], case_count: 21}
  const h = harness('ProtocolComparisonPanel.tsx', {snapshotId, execution, expired: false, onExpired() {}}, undefined, 'CaseTable')
  const first = h.requests[0]
  button(h, '下一页比较案例').props.onClick(); await h.flush(); assert.equal(first.init.signal.aborted, true)
  first.resolve(response({offset: 0, total: 21, items: []})); await h.flush()
  assert.equal(h.requests[1].url.endsWith('?offset=20&limit=20'), true)
  h.requests[1].resolve(response({offset: 0, total: 21, items: []})); await h.flush(); assert.match(text(h.tree), /案例分页与快照不一致/)
  h.unmount(); assert.equal(h.requests[1].init.signal.aborted, true)
})


test('report-only native link restores its frozen execution IDs and source without creating a replacement', async () => {
  const h = panel({report: snapshotId})
  find(h, '/api/protocol-comparisons/' + snapshotId)[0].resolve(response(snapshot('robotwin_serial_native')))
  await h.flush(); assert.equal(h.changes[0].executions, 'old-120,old-250'); assert.equal(h.changes[0].source, 'robotwin_serial_native'); assert.equal(h.navigationModes[0], true)
  assert.equal(h.requests.some(r => r.init.method === 'POST'), false); h.unmount()
})

test('changing selected IDs hides the previous snapshot immediately and cancels its restoration', async () => {
  const h = panel({executions: 'old-120,old-250', report: snapshotId})
  const old = find(h, '/api/protocol-comparisons/' + snapshotId)[0]
  old.resolve(response(snapshot())); await h.flush()
  assert.equal(nodes(h.tree).some(n => n?.type?.name === 'Report'), true)
  h.update({navigation: nav({executions: 'another,old-250', report: snapshotId})})
  assert.equal(nodes(h.tree).some(n => n?.type?.name === 'Report'), false); assert.equal(old.init.signal.aborted, true); h.unmount()
})


test('controlled comparison selection updates before asynchronous hash delivery and URL back takes priority', async () => {
  const h = panel({executions: 'old-120'})
  find(h, '/protocol-comparison-sources/native/libero_native?offset=0&limit=10&plan_id=p')[0].resolve({items: [choice('old-120'), choice('old-250')], total: 2})
  await h.flush()
  control(h, 'input', '比较选择 Model old-250 old-250').props.onChange()
  await h.flush()
  assert.equal(control(h, 'input', '比较选择 Model old-250 old-250').props.checked, true)
  assert.equal(h.changes[0].executions, 'old-120,old-250')
  h.update({navigation: nav({executions: 'old-120,old-250'})})
  assert.equal(control(h, 'input', '比较选择 Model old-250 old-250').props.checked, true)
  h.update({navigation: nav({executions: 'old-120'})})
  assert.equal(control(h, 'input', '比较选择 Model old-250 old-250').props.checked, false); h.unmount()
})


test('two rapid selections accumulate before hash callbacks; missing callback and plan change discard optimistic state', async () => {
  const h = panel({})
  find(h, '/protocol-comparison-sources/native/libero_native?offset=0&limit=10&plan_id=p')[0].resolve({items: [choice('old-120'), choice('old-250')], total: 2})
  await h.flush()
  control(h, 'input', '比较选择 Model old-120 old-120').props.onChange(); await h.flush()
  control(h, 'input', '比较选择 Model old-250 old-250').props.onChange(); await h.flush()
  assert.equal(h.changes.at(-1).executions, 'old-120,old-250')
  assert.equal(control(h, 'input', '比较选择 Model old-120 old-120').props.checked, true)
  assert.equal(control(h, 'input', '比较选择 Model old-250 old-250').props.checked, true)
  await h.advance(250)
  assert.equal(control(h, 'input', '比较选择 Model old-120 old-120').props.checked, false)
  assert.equal(control(h, 'input', '比较选择 Model old-250 old-250').props.checked, false)
  control(h, 'input', '比较选择 Model old-120 old-120').props.onChange(); await h.flush()
  h.update({planId: 'another'})
  assert.match(text(h.tree), /已选择\s+0/)
  assert.equal(h.timers.size, 0); h.unmount()
})


test('saved report collapses the picker, reads choices only for editing, and never recomputes on expand', async () => {
  const h = panel({executions: 'old-120,old-250', report: snapshotId})
  find(h, '/api/protocol-comparisons/' + snapshotId)[0].resolve(response(snapshot())); await h.flush()
  assert.equal(control(h, 'div', '比较记录选择区').props.hidden, true)
  assert.equal(h.requests.some(r => r.url.startsWith('/protocol-comparison-sources/native/libero_native?')), false)
  button(h, '调整选择').props.onClick(); await h.flush()
  assert.equal(control(h, 'div', '比较记录选择区').props.hidden, false)
  assert.equal(h.requests.filter(r => r.url.startsWith('/protocol-comparison-sources/native/libero_native?')).length, 1)
  assert.equal(h.requests.some(r => r.init.method === 'POST'), false)
  assert.equal(nodes(h.tree).find(n => n?.type?.name === 'Report').props.report.id, snapshotId)
  button(h, '收起选择').props.onClick(); await h.flush()
  assert.equal(find(h, '/protocol-comparison-sources/native/libero_native?offset=0&limit=10&plan_id=p')[0].init.signal.aborted, true); h.unmount()
})


test('current picker and return links cover all six native namespaces without retired entries', async () => {
  const pairs = [['libero_native','libero'],['robodojo_native','robodojo'],['maniskill_native','maniskill'],['simpler_native','simpler'],['robotwin_serial_native','robotwin'],['robocasa_serial_native','robocasa']]
  for (const [source, view] of pairs) {
    const h = panel({source})
    const picker = control(h, 'select', '比较执行来源')
    assert.deepEqual(Array.from(nodes(picker).filter(n => n?.type === 'option'), n => n.props.value), pairs.map(p => p[0]))
    find(h, '/protocol-comparison-sources/native/' + source + '?offset=0&limit=10&plan_id=p')[0].resolve({items:[choice('one',source)],total:1}); await h.flush()
    assert.equal(nodes(h.tree).find(n => n?.type === 'a' && text(n) === '查看任务').props.href, '#/evaluation/' + view + '?plan=p&execution=one')
    h.unmount()
  }
})

test('case evidence exposes native success metric and camera URL bound to its invocation', async () => {
  const execution = {...snapshot('maniskill_native').executions[0], comparison_scope:'native_frozen_invocations'}
  const h = harness('ProtocolComparisonPanel.tsx', {snapshotId, execution, expired:false,onExpired() {}}, undefined, 'CaseTable')
  const url='/api/maniskill-executions/m1/streams/s1/attempts/r1/cases/c1/videos/native_render'
  h.requests[0].resolve(response({offset:0,total:2,items:[{case_id:'c1',task_id:'t',configuration_id:'config',scenario:{episode_index:0},conditions:{actual:{native_episode_seed:11}},condition_issues:[],status:'succeeded',blockers:[],attempts:[],run_id:'r1',run_deleted:false,run_record_available:true,result:{execution_status:'completed',success:true,metric:'success_once',videos:{native_render:{url,sha256:'a'.repeat(64),size_bytes:123}}}}]}))
  await h.flush()
  assert.match(text(h.tree), /回合内曾成功（success_once）/); assert.match(text(h.tree), /按整段原生调用重试/)
  assert.equal(nodes(h.tree).find(n=>n?.type==='a'&&text(n).includes('查看案例录像')).props.href,url)
  h.unmount()
})

test('task matrix shares all four model columns, reports fixed denominators and suppresses unsafe deltas', async () => {
  const models = ['first', 'second', 'third', 'fourth'].map((id, i) => {
    const model = choice(id)
    return {...model, checkpoint_versions: [String(i).repeat(64)], group_summaries: {tasks: [
      {id: 'pick', robot: 'Google Robot', progress: {...model.progress, successes: 2 - i % 2, success_rate: 1 - i % 2 / 2}},
      ...(i ? [] : [{id: 'other', progress: model.progress}]),
    ]}}
  })
  const h = harness('ComparisonTasks.tsx', {models, reportId: snapshotId, canCompare: true, indexed: true, expired: false, onExpired() {}})
  assert.equal(h.requests.length, 0)
  assert.match(text(h.tree), /Google Robot/); assert.match(text(h.tree), /差值\s*\+\s*50\s*个百分点/); assert.match(text(h.tree), /未选此任务/)
  button(h, 'pick').props.onClick(); await h.flush()
  assert.equal(nodes(h.tree).find(n => n?.type?.name === 'TaskEpisodes').props.task, 'pick')
  h.update({canCompare: false}); assert.doesNotMatch(text(h.tree), /个百分点/)
  h.update({indexed: false}); assert.equal(button(h, 'pick'), undefined)
  assert.match(text(h.tree), /更新比较快照/)
  h.update({models: models.map(({group_summaries, ...old}) => old)}); assert.equal(h.tree, null); h.unmount()
})

test('episode evidence uses the selected task and can open videos only from the matched execution', async () => {
  const report = snapshot()
  const h = harness('ComparisonTasks.tsx', {reportId: snapshotId, task: 'pick / mug', models: report.executions, expired: false, onExpired() {}}, undefined, 'TaskEpisodes')
  const request = h.requests[0]
  const params = new URL(request.url, 'http://localhost').searchParams
  assert.equal(params.get('task_id'), 'pick / mug')
  const evidence = {case_id:'exact-case', configuration_id:'config', status:'succeeded', success:false, actual:{native_episode_seed:7}, videos:{wrist:{url:'/api/exact-media'}}}
  request.resolve(response({task_id:'pick / mug', offset:0, total:11, items:[{key:'one', eval_seed:7, episode_index:4, cases:{'old-250':evidence}}]}))
  await h.flush()
  assert.match(text(h.tree), /任务失败/); assert.match(text(h.tree), /无匹配回合/)
  button(h, '回合 5 · 查看录像').props.onClick(); await h.flush()
  assert.equal(nodes(h.tree).filter(n=>n?.type?.name==='EpisodeMedia').length,1)
  const media = harness('ComparisonTasks.tsx', {evidence}, undefined, 'EpisodeMedia')
  assert.equal(nodes(media.tree).find(n=>n?.type==='video').props.src, '/api/exact-media')
  media.update({evidence:{...evidence,run_deleted:true}}); assert.equal(nodes(media.tree).some(n=>n?.type==='video'), false); media.unmount()
  button(h, '下一页回合').props.onClick(); await h.flush()
  assert.ok(h.requests[1].url.includes('offset=10')); const pending = h.requests[1]; h.unmount(); assert.ok(pending.init.signal.aborted)
})
