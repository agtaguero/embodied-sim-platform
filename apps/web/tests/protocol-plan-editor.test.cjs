// Actual TSX/hooks with deterministic requests; no model or simulation starts.
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8')
const moduleHarness = {exports: {}}
const prefix = source.slice(0, source.indexOf("test('"))
  .replace("if (dependency === './api')", "if (dependency === './protocol-plan-types') return load('protocol-plan-types.ts'); if (dependency === './protocol-plan-status') return load('protocol-plan-status.ts'); if (dependency === './api')")
  .replace('module, exports: module.exports, AbortController', "crypto: require('node:crypto').webcrypto, Error, module, exports: module.exports, AbortController")
vm.runInNewContext(prefix + '\nmodule.exports = {harness,nodes,text,find};', {require, module: moduleHarness, __dirname, setImmediate, Error, AbortController, URLSearchParams, Event, console})
const {harness, nodes, find} = moduleHarness.exports
const text = tree => moduleHarness.exports.text(tree).replace(/\s+/g, ' ')
const button = (h, name) => nodes(h.tree).find(node => node?.type === 'button' && text(node).trim() === name)
const input = (h, label) => nodes(h.tree).find(node => ['input', 'select'].includes(node?.type) && node.props['aria-label'] === label)
const radio = (h, index) => nodes(h.tree).filter(node => node?.type === 'input' && node.props.type === 'radio')[index]
const checkbox = h => nodes(h.tree).find(node => node?.type === 'input' && node.props.type === 'checkbox' && !node.props['aria-label'])
const protocol = (id = 'libero-vla-default.v1') => ({
  id, name: id, benchmark_id: 'libero', sha256: 'digest-' + id, expected_cases: 2250, blockers: [],
  configurations: Array.from({length: 45}, (_, index) => ({id: 'c' + index, task_id: 'task' + index,
    groups: {suite: index < 30 ? 'suite-a' : 'suite-b'}, robot_id: 'Panda', max_steps: 600, episodes: 50, eval_seeds: [42], warmup_steps: 10, controller: 'OSC_POSE'})),
  initialization: {kind: 'saved_initial_states', state_indices: [0, 1, 2]},
})
const p = protocol()
const catalog = [p, protocol('robotwin-serial-native.v4'), protocol('robodojo-simulation42.v2'), protocol('robocasa-target50-pretrain.v1')]
const summary = (changes = {}) => ({sha256:'a'.repeat(64),blockers: [{code:'metadata',detail:'规划说明'}], protocol:{id:p.id,sha256:p.sha256}, classification:'custom', protocol_expected_cases:2250, reference_selected_cases:2250, requested_cases:2250, blocked_cases:2250, selected_configurations:45, requested_base_tasks:45, case_set_sha256:'cases-digest', deviations:[], incomplete_aggregation_groups:[], ...changes})
const saved = (changes = {}) => ({id:'pp-source',name:'固定来源',created_at:'2026-11-03',archived:false,
  selection:{protocol_id:p.id,expected_sha256:p.sha256,configuration_ids:p.configurations.map(item => item.id),overrides:{}}, plan:summary(), ...changes})
function editor(props = {}) {
  return harness('ProtocolPlanEditor.tsx', {catalog,active:true,onSaved(){},onCancel(){},onDirtyChange(){},...props})
}
async function loaded(props = {}) {
  const h = editor(props); find(h, '/evaluation-protocols/' + p.id)[0].resolve(p); await h.flush(); return h
}
async function scope(h) {button(h, '下一步：范围与参数').props.onClick(); await h.flush()}
async function parameters(h) {button(h, '参数设置').props.onClick(); await h.flush()}
async function range(h) {button(h, '任务范围').props.onClick(); await h.flush()}
async function preview(h, value = summary()) {
  button(h, '生成确认预览').props.onClick(); find(h, '/protocol-plans/preview').at(-1).resolve(value); await h.flush()
}

test('a benchmark entry opens its default protocol even when LIBERO is first', async () => {
  const target = protocol('maniskill-visual-default.v1')
  const h = editor({catalog: [p, target], preferredProtocol: target.id})
  find(h, '/evaluation-protocols/' + target.id)[0].resolve(target)
  await h.flush()
  assert.equal(input(h, '版本化协议').props.value, target.id)
  h.unmount()
})

test('three-step draft separates protocol nature, coverage and opt-in parameters', async () => {
  const h = await loaded()
  assert.match(text(h.tree), /未保存草稿/)
  for (const id of ['robocasa-target50-pretrain.v1']) {
    assert.equal(nodes(h.tree).find(node => node?.type === 'option' && node.props.value === id).props.disabled, true)
  }
  await scope(h)
  await parameters(h)
  assert.match(text(h.tree), /协议默认参数/); assert.match(text(h.tree), /600/)
  assert.equal(input(h, '调整每配置回合数'), undefined)
  await preview(h)
  assert.match(text(h.tree), /覆盖范围： 完整协议目录/)
  assert.doesNotMatch(text(h.tree), /规划快照待适配|等待适配|阻塞案例/)
  const body = JSON.parse(find(h, '/protocol-plans/preview')[0].init.body)
  assert.equal(body.configuration_ids, undefined); assert.equal(body.overrides, undefined)
  assert.ok(button(h, '保存为新方案')); assert.ok(button(h, '保存为任务集'))
  h.unmount()
})

test('reference protocol scope permits planning while fixed controls remain visible and immutable', async () => {
  const ms = {...protocol('simpler-octo-bridge.v1'), benchmark_id:'simpler',
    allowed_overrides:['episodes','eval_seeds']}
  const h = editor({catalog:[ms]})
  find(h, '/evaluation-protocols/' + ms.id)[0].resolve(ms); await h.flush()
  assert.match(text(h.tree), /官方脚本范围/)
  await scope(h); await parameters(h)
  assert.match(text(h.tree), /评分步数上限 600/)
  checkbox(h).props.onChange({target:{checked:true}}); await h.flush()
  assert.ok(input(h, '调整每配置回合数') && input(h, '调整策略 RNG'))
  assert.equal(input(h, '调整评分步数上限'), undefined)
  assert.equal(input(h, '调整机器人本体'), undefined)
  assert.equal(input(h, '调整控制方式'), undefined)
  input(h, '调整每配置回合数').props.onChange({target:{value:'2'}}); await h.flush()
  button(h, '生成确认预览').props.onClick()
  assert.deepEqual(JSON.parse(find(h, '/protocol-plans/preview')[0].init.body).overrides, {episodes:2})
  h.unmount()
})

test('new drafts prefer native defaults and retired descriptors cannot be selected', async () => {
  const historical=protocol('libero-full130-reference.v1')
  const fresh=editor({catalog:[historical,...catalog]})
  assert.equal(find(fresh,'/evaluation-protocols/'+p.id).length,1)
  assert.equal(find(fresh,'/evaluation-protocols/'+historical.id).length,0)
  find(fresh,'/evaluation-protocols/'+p.id)[0].resolve(p);await fresh.flush()
  assert.equal(input(fresh,'版本化协议').props.value,p.id)
  assert.equal(nodes(fresh.tree).find(node=>node?.type==='option'&&node.props.value===historical.id).props.disabled,true)
  assert.match(text(fresh.tree),/已确认 VLA 默认协议/)
  fresh.unmount()
})

test('subset begins empty, paginates, filters groups and selects all matching pages', async () => {
  const h = await loaded(); await scope(h)
  radio(h, 1).props.onChange(); await h.flush()
  assert.match(text(h.tree), /已选 0/)
  assert.equal(button(h, '生成确认预览').props.disabled, true)
  assert.equal(nodes(h.tree).filter(node => node?.type === 'input' && node.props['aria-label']?.startsWith('选择配置')).length, 20)
  input(h, '套件').props.onChange({target:{value:'suite-a'}}); await h.flush()
  button(h, '选中全部筛选结果').props.onClick(); await h.flush()
  assert.match(text(h.tree), /已选 30/)
  button(h, '下一页配置').props.onClick(); await h.flush()
  assert.equal(nodes(h.tree).filter(node => node?.type === 'input' && node.props['aria-label']?.startsWith('选择配置')).length, 10)
  await preview(h, summary({reference_selected_cases:1500, requested_cases:1500, selected_configurations:30}))
  const body = JSON.parse(find(h, '/protocol-plans/preview')[0].init.body)
  assert.equal(body.configuration_ids.length, 30); assert.equal(body.configuration_ids.includes('c30'), false)
  assert.match(text(h.tree), /覆盖范围： 协议子集/)
  h.unmount()
})

test('changing coverage never seeds subset with the complete catalog and turning overrides off omits them', async () => {
  const h = await loaded(); await scope(h); await parameters(h)
  checkbox(h).props.onChange({target:{checked:true}}); await h.flush()
  input(h, '调整每配置回合数').props.onChange({target:{value:'2'}}); await h.flush()
  checkbox(h).props.onChange({target:{checked:false}}); await h.flush()
  await range(h)
  radio(h, 1).props.onChange(); await h.flush()
  assert.match(text(h.tree), /已选 0/)
  radio(h, 0).props.onChange(); await h.flush()
  await preview(h)
  assert.equal(JSON.parse(find(h, '/protocol-plans/preview')[0].init.body).overrides, undefined)
  button(h, '返回修改范围与参数').props.onClick(); await h.flush()
  await parameters(h)
  checkbox(h).props.onChange({target:{checked:true}}); await h.flush()
  assert.equal(input(h, '调整每配置回合数').props.value, '2')
  input(h, '调整评测种子').props.onChange({target:{value:'1,1'}}); await h.flush()
  button(h, '生成确认预览').props.onClick(); await h.flush()
  assert.match(text(h.tree), /互不重复/)
  assert.equal(find(h, '/protocol-plans/preview').length, 1)
  h.unmount()
})

test('late protocol loads cannot replace a newer selection; hidden drafts retain their selection', async () => {
  const h = editor(), first = find(h, '/evaluation-protocols/' + p.id)[0]
  input(h, '版本化协议').props.onChange({target:{value:'robotwin-serial-native.v4'}}); await h.flush()
  assert.equal(first.init.signal.aborted, true)
  first.resolve(p); find(h, '/evaluation-protocols/robotwin-serial-native.v4')[0].resolve(protocol('robotwin-serial-native.v4')); await h.flush()
  assert.equal(input(h, '版本化协议').props.value, 'robotwin-serial-native.v4')
  await scope(h); radio(h, 1).props.onChange(); await h.flush()
  input(h, '选择配置 c1').props.onChange({target:{checked:true}}); await h.flush()
  const count = h.requests.length
  h.update({active:false}); await h.flush(); h.update({active:true}); await h.flush()
  assert.match(text(h.tree), /已选 1/); assert.equal(h.requests.length, count)
  h.unmount()
})

test('aborting an initial protocol read allows reopening and never retains a loading lock', async () => {
  const h = editor(), first = h.requests[0]
  h.update({active:false}); await h.flush()
  assert.equal(first.init.signal.aborted, true)
  first.resolve(p); await h.flush(); h.update({active:true}); await h.flush()
  assert.equal(find(h, '/evaluation-protocols/' + p.id).length, 2)
  h.requests[1].resolve(p); await h.flush()
  assert.equal(button(h, '下一步：范围与参数').props.disabled, false)
  h.unmount()
})

test('source initializes a distinct draft once and freezes identity instead of upgrading it', async () => {
  const h = await loaded({source:saved({selection:{protocol_id:p.id,expected_sha256:p.sha256,configuration_ids:['c2'],overrides:{episodes:2}}})})
  h.update({source:saved({id:'pp-other',name:'其他记录'})}); await h.flush(); await scope(h)
  assert.match(text(h.tree), /已选 1/); await parameters(h); assert.equal(input(h, '调整每配置回合数').props.value, '2')
  assert.doesNotMatch(text(h.tree), /其他记录/)
  assert.match(text(h.tree), /来源记录保持只读/)
  h.unmount()
  const stale = await loaded({source:saved({selection:{protocol_id:p.id,expected_sha256:'old-digest'}})})
  assert.match(text(stale.tree), /固定协议身份已与当前目录不同/)
  assert.equal(button(stale, '下一步：范围与参数').props.disabled, true)
  stale.unmount()
})

test('hidden preview response never moves the draft to confirmation, and retry can finish', async () => {
  const h = await loaded(); await scope(h)
  button(h, '生成确认预览').props.onClick(); const request = find(h, '/protocol-plans/preview')[0]
  h.update({active:false}); await h.flush(); assert.equal(request.init.signal.aborted, true)
  request.resolve(summary()); await h.flush(); h.update({active:true}); await h.flush()
  assert.equal(button(h, '保存为新方案'), undefined)
  assert.equal(button(h, '生成确认预览').props.disabled, false)
  await preview(h); assert.ok(button(h, '保存为新方案'))
  h.unmount()
})

test('changing a dirty protocol requires explicit discard; cancelling preserves range and overrides', async () => {
  const h = await loaded(); await scope(h)
  radio(h, 1).props.onChange(); await h.flush()
  input(h, '选择配置 c1').props.onChange({target:{checked:true}}); await h.flush()
  await parameters(h); checkbox(h).props.onChange({target:{checked:true}}); await h.flush()
  input(h, '调整每配置回合数').props.onChange({target:{value:'2'}}); await h.flush()
  button(h, '上一步：协议').props.onClick(); await h.flush()
  input(h, '版本化协议').props.onChange({target:{value:'robotwin-serial-native.v4'}}); await h.flush()
  assert.match(text(h.tree), /切换将放弃当前协议的任务范围、参数调整和预览/)
  assert.equal(input(h, '版本化协议').props.value, p.id)
  assert.equal(find(h, '/evaluation-protocols/robotwin-serial-native.v4').length, 0)
  assert.equal(button(h, '下一步：范围与参数').props.disabled, true)
  button(h, '保留当前草稿').props.onClick(); await h.flush(); await scope(h)
  assert.equal(input(h, '调整每配置回合数').props.value, '2')
  await range(h); assert.equal(input(h, '选择配置 c1').props.checked, true)
  button(h, '上一步：协议').props.onClick(); await h.flush()
  input(h, '版本化协议').props.onChange({target:{value:'robotwin-serial-native.v4'}}); await h.flush()
  button(h, '放弃范围与参数并切换协议').props.onClick(); await h.flush()
  find(h, '/evaluation-protocols/robotwin-serial-native.v4')[0].resolve(protocol('robotwin-serial-native.v4')); await h.flush()
  assert.equal(input(h, '版本化协议').props.value, 'robotwin-serial-native.v4')
  await scope(h); radio(h, 1).props.onChange(); await h.flush(); assert.match(text(h.tree), /已选 0/)
  await parameters(h); assert.equal(checkbox(h).props.checked, false)
  h.unmount()
})

test('range and parameter areas are mutually visible and retain filter, page, choices and parameter text', async () => {
  const h = await loaded(); await scope(h)
  assert.equal(checkbox(h), undefined)
  radio(h, 1).props.onChange(); await h.flush()
  input(h, '套件').props.onChange({target:{value:'suite-a'}}); await h.flush()
  button(h, '下一页配置').props.onClick(); await h.flush()
  input(h, '选择配置 c20').props.onChange({target:{checked:true}}); await h.flush()
  await parameters(h)
  assert.equal(input(h, '筛选任务或配置'), undefined)
  checkbox(h).props.onChange({target:{checked:true}}); await h.flush()
  input(h, '调整每配置回合数').props.onChange({target:{value:'3'}}); await h.flush()
  h.update({active:false}); await h.flush(); h.update({active:true}); await h.flush()
  assert.equal(input(h, '调整每配置回合数').props.value, '3')
  await range(h)
  assert.equal(input(h, '调整每配置回合数'), undefined)
  assert.equal(input(h, '套件').props.value, 'suite-a')
  assert.equal(input(h, '选择配置 c20').props.checked, true)
  assert.match(text(h.tree), /2 \/ 2 页/)
  await parameters(h); assert.equal(input(h, '调整每配置回合数').props.value, '3')
  const buttons = nodes(h.tree).filter(node => node?.type === 'button')
  assert.ok(buttons.indexOf(button(h, '生成确认预览')) < buttons.indexOf(button(h, '参数设置')))
  await preview(h)
  const selection = JSON.parse(find(h, '/protocol-plans/preview')[0].init.body)
  assert.deepEqual(selection.configuration_ids, ['c20']); assert.equal(selection.overrides.episodes, 3)
  h.unmount()
})

test('saved-state defaults use declared protocol indices and never infer them from an asset count', async () => {
  const descriptor = JSON.parse(fs.readFileSync(path.resolve(__dirname, '../../../config/evaluation-protocols/libero-vla-default.v1.json'), 'utf8'))
  const h = editor()
  h.requests[0].resolve({...p, initialization:descriptor.initialization}); await h.flush(); await scope(h); await parameters(h)
  assert.match(text(h.tree), /0–49（共 50 个）/)
  h.unmount()
  const missing = editor()
  missing.requests[0].resolve({...p, initialization:undefined, configurations:p.configurations.map(item => ({...item,initial_states:{count:50}}))})
  await missing.flush(); await scope(missing); await parameters(missing)
  assert.match(text(missing.tree), /协议未声明初态索引/)
  assert.doesNotMatch(text(missing.tree), /0–19/)
  missing.unmount()
})

test('save uses create endpoints, reuses idempotency on retry and ignores completion after hiding', async () => {
  const notifications = []
  const h = await loaded({source:saved(), onSaved:(record, kind) => notifications.push([record, kind])})
  await scope(h); await preview(h)
  button(h, '保存为新方案').props.onClick(); const first = find(h, '/protocol-plans')[0]
  first.reject(new Error('暂时不可用')); await h.flush()
  assert.match(text(h.tree), /暂时不可用/)
  button(h, '保存为新方案').props.onClick(); const second = find(h, '/protocol-plans')[1]
  assert.equal(first.init.headers['Idempotency-Key'], second.init.headers['Idempotency-Key'])
  assert.equal(JSON.parse(second.init.body).selection.expected_sha256, p.sha256)
  h.update({active:false}); await h.flush(); assert.equal(second.init.signal.aborted, true)
  second.resolve(saved({id:'pp-new'})); await h.flush(); assert.equal(notifications.length, 0)
  h.update({active:true}); await h.flush(); button(h, '保存为新方案').props.onClick()
  find(h, '/protocol-plans')[2].resolve(saved({id:'pp-new'})); await h.flush()
  assert.equal(notifications[0][0].id, 'pp-new'); assert.equal(notifications[0][1], 'plan')
  assert.equal(h.requests.some(item => /copy|archive|execution|run/.test(item.url)), false)
  h.unmount()
})

test('derived plan and task-set saves freeze the original source kind, id and plan digest', async () => {
  for (const sourceKind of ['plan','task_set']) {
    for (const targetKind of ['plan','task_set']) {
      const source=saved({id:sourceKind==='plan'?'pp-origin':'pts-origin',kind:sourceKind})
      const h=await loaded({source,sourceKind});await scope(h);await preview(h)
      h.update({source:saved({id:'different-response',plan:summary({sha256:'b'.repeat(64)})})});await h.flush()
      button(h,targetKind==='plan'?'保存为新方案':'保存为任务集').props.onClick();await h.flush()
      const body=JSON.parse(find(h,targetKind==='plan'?'/protocol-plans':'/protocol-task-sets')[0].init.body)
      assert.deepEqual(body.source,{kind:sourceKind,id:source.id,plan_sha256:'a'.repeat(64)})
      assert.equal(body.source.protocol_id,undefined,'server computes lineage metadata')
      h.unmount()
    }
  }
})

test('missing source digest blocks derived saving instead of silently dropping lineage', async () => {
  const h=await loaded({source:saved({plan:summary({sha256:undefined})})});await scope(h);await preview(h)
  button(h,'保存为新方案').props.onClick();await h.flush()
  assert.match(text(h.tree),/来源记录缺少可核对的方案摘要/)
  assert.equal(find(h,'/protocol-plans').length,0);h.unmount()
})

test('explicit protocol replacement clears lineage, while cancelling preserves it', async () => {
  const h=await loaded({source:saved({id:'pts-origin'}),sourceKind:'task_set'})
  input(h,'版本化协议').props.onChange({target:{value:'robotwin-serial-native.v4'}});await h.flush()
  button(h,'保留当前草稿').props.onClick();await h.flush();assert.match(text(h.tree),/来源\s*任务集/)
  input(h,'版本化协议').props.onChange({target:{value:'robotwin-serial-native.v4'}});await h.flush()
  button(h,'放弃范围与参数并切换协议').props.onClick();await h.flush()
  const next=protocol('robotwin-serial-native.v4');find(h,'/evaluation-protocols/'+next.id)[0].resolve(next);await h.flush()
  assert.doesNotMatch(text(h.tree),/来源\s*任务集/);await scope(h);await preview(h,summary({protocol:{id:next.id,sha256:next.sha256}}))
  button(h,'保存为新方案').props.onClick();await h.flush()
  assert.equal(JSON.parse(find(h,'/protocol-plans')[0].init.body).source,undefined);h.unmount()
})

test('native LIBERO parallel parameters preserve boolean semantics and reject ambiguous text', async () => {
  const value={...protocol('libero-vla-default.v1'),allowed_overrides:['episodes','eval_seeds','max_steps','use_mp','num_procs']}
  value.configurations=value.configurations.map(row=>({...row,use_mp:true,num_procs:20,episodes:20,warmup_steps:5}))
  const h=editor({catalog:[value]})
  find(h,'/evaluation-protocols/'+value.id)[0].resolve(value);await h.flush()
  await scope(h);await parameters(h)
  assert.match(text(h.tree),/并行环境（true\/false） true/)
  checkbox(h).props.onChange({target:{checked:true}});await h.flush()
  input(h,'调整并行环境（true/false）').props.onChange({target:{value:'maybe'}});await h.flush()
  button(h,'生成确认预览').props.onClick();await h.flush()
  assert.match(text(h.tree),/请填写true或false/)
  assert.equal(find(h,'/protocol-plans/preview').length,0)
  input(h,'调整并行环境（true/false）').props.onChange({target:{value:'false'}})
  input(h,'调整最大并行环境数').props.onChange({target:{value:'2'}});await h.flush()
  button(h,'生成确认预览').props.onClick();await h.flush()
  assert.deepEqual(JSON.parse(find(h,'/protocol-plans/preview')[0].init.body).overrides,{use_mp:false,num_procs:2})
  h.unmount()
})
