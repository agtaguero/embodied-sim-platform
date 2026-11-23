const assert = require('node:assert/strict')
const { test } = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = { exports: {} }
vm.runInNewContext(source.slice(0, source.indexOf("test('")) + '\nmodule.exports = {harness,nodes,text,find};', { require, module: holder, __dirname, setImmediate, AbortController, URLSearchParams, console, Error })
const { harness, nodes, text, find } = holder.exports
const plan = { snapshot_sha256: 'a'.repeat(64), files: [], total_bytes: 3, can_add_to_scene: true, can_create_task: true, robot_available: true, reason: 'Native check required' }
const asset = { kind: 'asset', resource_id: 'asset', version_id: 'v1', content_sha256: 'b'.repeat(64) }
const button = (h, label) => nodes(h.tree).find(n => n?.type === 'button' && text(n).includes(label))

test('reference creation pins the reviewed digest and prevents duplicate in-flight requests', async () => {
  const h = harness('BenchmarkReferencePanel.tsx', { benchmark: 'libero', identifier: 'model' })
  assert.equal(h.requests.length, 0)
  button(h, '检查固定引用').props.onClick(); await h.flush()
  find(h, '/benchmark-resources/libero/assets/model/reference-plan')[0].resolve(plan); await h.flush()
  const clicked = button(h, '创建场景与推物任务')
  clicked.props.onClick(); clicked.props.onClick(); await h.flush()
  const writes = h.requests.filter(r => r.init.method === 'POST')
  assert.equal(writes.length, 1)
  assert.deepEqual(JSON.parse(writes[0].init.body), { snapshot_sha256: plan.snapshot_sha256, create_task: true })
  writes[0].resolve({ asset, original: asset, task: {...asset, kind:'task', resource_id:'task'}, scene:{...asset, kind:'scene', resource_id:'scene'} }); await h.flush()
  const taskLink = nodes(h.tree).find(n => n?.type === 'a' && text(n).includes('采样实例并试运行'))
  assert.match(taskLink.props.href, /resource=task&version=v1&digest=b+&panel=validate/)
  assert.equal(h.requests.some(r => /\/sample|\/trials/.test(r.url)), false)
  h.unmount()
})

test('unsupported engines cannot be inserted into a native scene and stale plans can be refreshed', async () => {
  const h = harness('BenchmarkReferencePanel.tsx', { benchmark:'robodojo', identifier:'usd', onReferenced() {} })
  button(h, '检查固定引用').props.onClick(); await h.flush()
  h.requests[0].resolve({...plan, can_add_to_scene:false, can_create_task:false}); await h.flush()
  assert.equal(button(h, '引用并加入场景草稿').props.disabled, true)
  button(h, '重新检查引用').props.onClick(); await h.flush()
  h.requests.at(-1).resolve({...plan, snapshot_sha256:'c'.repeat(64)}); await h.flush()
  button(h, '引用并加入场景草稿').props.onClick(); await h.flush()
  h.requests.at(-1).reject(new Error('官方资产已变化')); await h.flush()
  assert.match(text(h.tree), /官方资产已变化/)
  h.unmount()
})

test('scene picker aborts obsolete catalog reads and preserves selected Benchmark identity', async () => {
  const h = harness('BenchmarkAssetPicker.tsx', { disabled:false, onReferenced() {}, onBusy() {} })
  const old = h.requests[0]
  const selector = nodes(h.tree).find(n => n?.props?.['aria-label'] === '引用资产的 Benchmark')
  selector.props.onChange({target:{value:'robocasa'}}); await h.flush()
  assert.equal(old.init.signal.aborted, true)
  old.resolve({items:[{id:'old',name:'Old LIBERO'}],total:1,total_pages:1}); await h.flush()
  assert.doesNotMatch(text(h.tree), /Old LIBERO/)
  h.requests.at(-1).resolve({items:[{id:'current',name:'Current RoboCasa',format:'xml'}],total:1,total_pages:1}); await h.flush()
  nodes(h.tree).find(n => n?.props?.['aria-label'] === 'Benchmark 资产选择').props.onChange({target:{value:'current'}}); await h.flush()
  const preview = nodes(h.tree).find(n => n?.type === 'a')
  assert.match(preview.props.href, /benchmark=robocasa&kind=asset&id=current/)
  h.unmount()
})
