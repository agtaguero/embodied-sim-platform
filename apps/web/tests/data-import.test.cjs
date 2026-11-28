// Import uses isolated fetch promises; no files reach a real server.
const assert = require('node:assert/strict'), {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const base = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports: {}}
const prefix = base.slice(0, base.indexOf("test('"))
  .replace('const context = {', 'const context = {Error, fetch:api, crypto:require("node:crypto").webcrypto,')
vm.runInNewContext(prefix + '\nmodule.exports = {harness,nodes,text};', {require,module:holder,__dirname,setImmediate,AbortController,URLSearchParams,console,Error})
const {harness,nodes,text} = holder.exports
const create = (props = {}) => {
  const notices = []
  const h = harness('DataImportPanel.tsx', {routeHash:'#/data/sources?action=import&return_to=%23%2Fdata%2Ftasks%3Fkind%3Dbatch%26batch_id%3Db1',showNotice:value=>notices.push(value), ...props})
  return {h,notices}
}
const select = (h, file) => nodes(h.tree).find(n=>n?.type==='input').props.onChange({target:{files:file?[file]:[]}})
const submit = h => nodes(h.tree).find(n=>n?.type==='button').props.onClick()
const zip = {name:'demo.zip',size:1024}
const trialId = 'import-' + 'b'.repeat(64)
const trialLocation = '/api/dataset-imports/' + trialId
const trialSession = (statusUrl) => Response.json({ access_mode: 'trial_dataset_import', trial_import_status_url: statusUrl })

test('accepted import polls its durable identity after refresh and never posts again', async () => {
  const {h} = create()
  select(h, zip); await h.flush(); submit(h); await h.flush()
  const post = h.requests[0], id = 'import-' + 'f'.repeat(64)
  assert.equal(post.init.headers.Prefer, 'respond-async')
  assert.ok(post.init.headers['Idempotency-Key'])
  post.resolve({ok:true,status:202,json:async()=>({id,task_id:'task',status:'QUEUED',status_url:'/api/dataset-imports/'+id})})
  await h.flush()
  assert.equal(new URLSearchParams(h.hash.split('?')[1]).get('import_id'), id)
  const saved = h.hash
  h.unmount()
  const reload = harness('DataImportPanel.tsx', {routeHash:saved, showNotice(){}})
  await reload.flush()
  assert.equal(reload.requests[0].url, '/api/dataset-imports/'+id)
  reload.requests[0].resolve({ok:true,json:async()=>({id,status:'RUNNING'})})
  await reload.flush(); assert.match(text(reload.tree),/正在检查轨迹/)
  await reload.advance(450)
  reload.requests[1].resolve({ok:true,json:async()=>({id,status:'READY',dataset_id:'dataset-new'})})
  await reload.flush()
  assert.equal(new URLSearchParams(reload.hash.split('?')[1]).get('dataset_id'), 'dataset-new')
  assert.ok(reload.requests.every(r=>r.init?.method !== 'POST'))
  reload.unmount()
})

test('selecting a ZIP previews it; only explicit confirmation uploads once',async()=>{
  const {h,notices}=create()
  select(h,zip); await h.flush()
  assert.match(text(h.tree),/demo.zip/);assert.equal(h.requests.length,0)
  submit(h);submit(h);await h.flush()
  assert.equal(h.requests.length,1);assert.equal(h.requests[0].url,'/api/datasets/import')
  assert.equal(h.requests[0].init.method,'POST');assert.equal(h.requests[0].init.body,zip)
  h.requests[0].resolve({ok:true,json:async()=>({id:'dataset-fixed'})});await h.flush()
  const params=new URLSearchParams(h.hash.split('?')[1])
  assert.equal(h.hash.split('?')[0],'#/data/datasets');assert.equal(params.get('dataset_id'),'dataset-fixed')
  const parent=params.get('return_to')
  assert.match(parent,/^#\/data\/sources\?action=import/)
  assert.equal(new URLSearchParams(parent.split('?')[1]).get('return_to'),'#/data/tasks?kind=batch&batch_id=b1')
  assert.match(notices[0],/原生任务结果尚未验证/);h.unmount()
})

test('invalid or oversized selection cannot leave a previously valid file uploadable',async()=>{
  const {h}=create()
  for(const file of [{name:'demo.txt',size:12},{name:'large.zip',size:512*1024**2+1}]) {
    select(h,zip);await h.flush();select(h,file);await h.flush()
    assert.equal(nodes(h.tree).find(n=>n?.type==='button').props.disabled,true)
    submit(h);assert.equal(h.requests.length,0)
  }
  h.unmount()
})

test('server rejection stays visible and retry requires another confirmation',async()=>{
  const {h}=create();select(h,zip);await h.flush();submit(h)
  h.requests[0].resolve({ok:false,json:async()=>({detail:'示范清单缺失'})});await h.flush()
  assert.match(text(h.tree),/示范清单缺失/);assert.equal(h.requests.length,1)
  assert.match(h.hash,/^#\/data\/sources/);submit(h);assert.equal(h.requests.length,2);h.unmount()
})

const oversizedZipMessage =
  'ZIP 文件超过当前上传入口的大小限制。请减少包内轨迹，或拆成可分别导入的较小 ZIP 后重试。'

for (const [label, status, contentType, body, expected] of [
  ['an HTML 413', 413, 'text/html', '<html><p>Edge response</p></html>', oversizedZipMessage],
  ['a text 413', 413, 'text/plain', 'Request Entity Too Large', oversizedZipMessage],
  ['an empty 413', 413, 'text/plain', null, oversizedZipMessage],
  ['a structured JSON 413', 413, 'application/json', '{"detail":"导入文件上限为 512 MiB"}', '导入文件上限为 512 MiB'],
  ['an HTML 502', 502, 'text/html', '<html><p>Upstream response</p></html>', '导入响应无法解析（HTTP 502）。请在数据集列表核对导入结果。'],
]) {
  test(`upload displays a safe error for ${label} and creates no receipt`, async () => {
    const { h, notices } = create()
    const start = h.hash
    select(h, zip)
    await h.flush()
    submit(h)
    h.requests[0].resolve(new Response(body, { status, headers: { 'Content-Type': contentType } }))
    await h.flush()

    const alert = nodes(h.tree).find((node) => node?.props?.role === 'alert')
    assert.equal(alert?.props.children, expected)
    assert.equal(h.hash, start)
    assert.equal(h.requests.length, 1)
    assert.deepEqual(notices, [])
    assert.equal(nodes(h.tree).find((node) => node?.type === 'button').props.disabled, false)
    h.unmount()
  })
}

test('leaving an upload aborts and a late success cannot redirect or notify',async()=>{
  const {h,notices}=create();select(h,zip);await h.flush();submit(h);h.unmount()
  assert.equal(h.requests[0].init.signal.aborted,true)
  h.requests[0].resolve({ok:true,json:async()=>({id:'late'})});await h.flush()
  assert.equal(notices.length,0);assert.match(h.hash,/^#\/data\/sources/)
})

test('a success without dataset identity is not presented as a completed import',async()=>{
  const {h,notices}=create();select(h,zip);await h.flush();submit(h)
  h.requests[0].resolve({ok:true,json:async()=>({})});await h.flush()
  assert.match(text(h.tree),/没有返回有效数据集/);assert.equal(notices.length,0);h.unmount()
})

test('a published import with failed asset association warns and opens the preserved dataset',async()=>{
  const {h,notices}=create();select(h,zip);await h.flush();submit(h)
  h.requests[0].resolve({ok:true,json:async()=>({id:'preserved',data_asset_registration_error:'registry unavailable'})});await h.flush()
  assert.match(notices[0],/资产关联失败.*registry unavailable/)
  assert.match(notices[0],/无需重复导入/)
  assert.equal(new URLSearchParams(h.hash.split('?')[1]).get('dataset_id'),'preserved')
  h.unmount()
})

test('an expired session on ZIP upload requests login instead of trapping the user in retries', async () => {
  const {h,notices}=create();select(h,zip);await h.flush();submit(h)
  h.requests[0].resolve({ok:false,status:401,json:async()=>({detail:'需要登录：请提供平台访问令牌'})});await h.flush()
  assert.deepEqual(Array.from(h.events), ['sim-platform:auth-required'])
  assert.equal(notices.length,0)
  h.unmount()
})

for (const [status, detail] of [[409, '本次试用已有一次导入提交'], [422, '示范清单缺失'], [503, '写操作结果待确认']]) {
  test(`trial HTTP ${status} opens its scoped receipt and retries only its status GET`, async () => {
    const {h} = create({singleImportTrial:true})
    assert.equal(h.requests[0].url, '/api/auth/session')
    assert.equal(nodes(h.tree).find(n => n?.type === 'input').props.disabled, true)
    h.requests[0].resolve(trialSession())
    await h.flush()
    select(h, zip)
    submit(h)
    const post = h.requests[1]
    assert.equal(post.init.method, 'POST')
    post.resolve(Response.json({ detail }, { status, headers: { Location: trialLocation } }))
    await h.flush()
    assert.equal(new URLSearchParams(h.hash.split('?')[1]).get('import_id'), trialId)
    assert.equal(h.requests[2].url, trialLocation)
    h.requests[2].resolve(Response.json({}, { status: 404 }))
    await h.flush()
    assert.ok(text(h.tree).includes(detail))
    assert.match(text(h.tree), /暂未查到导入记录/)
    assert.equal(nodes(h.tree).find(n => n?.type === 'input').props.disabled, true)
    nodes(h.tree).find(n => n?.type === 'button' && n.props.children === '重新读取状态').props.onClick()
    await h.flush()
    assert.equal(h.requests[3].url, trialLocation)
    h.requests[3].resolve(Response.json({ id: trialId, status: 'READY', dataset_id: 'dataset-trial' }))
    await h.flush()
    const params = new URLSearchParams(h.hash.split('?')[1])
    assert.equal(params.get('dataset_id'), 'dataset-trial')
    assert.equal(params.get('return_to'), '#/data/sources')
    assert.deepEqual(Array.from(h.requests, r => r.init.method || 'GET'), ['GET', 'POST', 'GET', 'GET'])
    h.unmount()
  })
}

test('a trial reload after a lost upload response finds the receipt from the scoped session', async () => {
  const {h} = create({singleImportTrial:true})
  h.requests[0].resolve(trialSession())
  await h.flush()
  select(h, zip)
  submit(h)
  h.requests[1].reject(new TypeError('network failed'))
  await h.flush()
  assert.deepEqual(Array.from(h.requests, r => r.init.method || 'GET'), ['GET', 'POST', 'GET'])
  assert.equal(h.requests[2].url, '/api/auth/session')
  assert.equal(new URLSearchParams(h.hash.split('?')[1]).has('import_id'), false)

  const saved = h.hash
  h.unmount()
  const {h: reload} = create({routeHash:saved, singleImportTrial:true})
  reload.requests[0].resolve(trialSession(trialLocation))
  await reload.flush()
  assert.equal(new URLSearchParams(reload.hash.split('?')[1]).get('import_id'), trialId)
  assert.equal(reload.requests[1].url, trialLocation)
  assert.ok(reload.requests.every(r => r.init.method !== 'POST'))
  reload.unmount()
})


test('a navigation guard lets trial users read their accepted receipt again', async () => {
  const h = harness('DataImportPanel.tsx', {routeHash:'#/data/sources?action=import',singleImportTrial:true,showNotice(){}})
  const allow = h.guard(() => false)
  const id = trialId
  const session = {access_mode:'trial_dataset_import',trial_import_status_url:'/api/dataset-imports/'+id}
  const reply = {ok:true,status:200,json:async()=>session}
  h.requests[0].resolve(reply); await h.flush()
  assert.match(text(h.tree), new RegExp(id))
  const retry = nodes(h.tree).find(n=>n?.type==='button' && text(n).includes('重新读取'))
  assert.ok(retry)
  allow()
  retry.props.onClick(); await h.flush()
  assert.equal(h.requests[1].url, trialLocation)
  assert.equal(new URLSearchParams(h.hash.split('?')[1]).get('import_id'), id)
  h.unmount()
})
