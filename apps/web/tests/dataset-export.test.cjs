const assert = require('node:assert/strict'), {test} = require('node:test')
const {createHash, webcrypto} = require('node:crypto')
const {setTimeout: wait} = require('node:timers/promises')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports: {}}
const prefix = source.slice(0, source.indexOf("test('"))
  .replace('const context = {', 'const context = {fetch: api, Blob, URL, Error, crypto: webcrypto,')
  .replace("if (dependency === './api')", `
    if (dependency === './TrainingExportDownload') return load('TrainingExportDownload.tsx')
    if (dependency === './downloads') return load('downloads.ts')
    if (dependency === './api')`)
vm.runInNewContext(prefix + '\nmodule.exports={harness,nodes,text};',
  {require,module:holder,__dirname,setImmediate,AbortController,URLSearchParams,Blob,URL,Error,webcrypto,console})
const {harness,nodes,text} = holder.exports
const priorId = 'export-' + 'a'.repeat(32)
const exportPath = `/api/dataset-exports/${priorId}`
const options = (changes={}) => ({hdf5_available:false,
  robomimic_hdf5:{supported:false,reasons:['密集控制'],action_keys:[],fields:{},profiles:[],limitation:''},
  lerobot_v3:{supported:true,available:true,version:'0.4.4',reasons:[],preserves:'官方 v3 写入和逐帧读回',...changes}})
const dataset = (id='native-data') => harness('DatasetOperations.tsx',{id,onDeleted(){}},null,'DatasetOperations')
const training = h => nodes(h.tree).find(n => n?.type === 'details' && text(n.props.children[0]) === '训练格式导出')
const toggle = async (h, open) => {
  const element = {open}
  training(h).props.onToggle({target:element, currentTarget:element})
  await h.flush()
}
const create = async value => {
  const h=dataset()
  await toggle(h,true)
  h.requests[0].resolve(value);await h.flush()
  nodes(h.tree).find(n=>n?.type==='select').props.onChange({target:{value:'lerobot_v3'}})
  await h.flush();return h
}
const exportButton=h=>nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('生成导出文件'))

test('a data-only cluster explains disabled exports and preserves download access', async () => {
  const h = dataset()
  await toggle(h, true)
  const reason = '请先启用专用导出镜像并核对任务路由。'
  h.requests[0].resolve({...options(), unavailable_reason: reason})
  await h.flush()
  assert.ok(text(training(h)).includes(reason))
  assert.equal(exportButton(h), undefined)
  assert.ok(nodes(training(h)).some(node => node?.type?.name === 'TrainingExportDownload'))
  await h.advance(2400)
  assert.equal(h.requests.length, 1)
  h.unmount()
})

test('browsing a dataset does not probe training exports until the disclosure opens', async () => {
  const h = dataset()
  await h.advance(2400)
  assert.equal(h.requests.length, 0)
  await toggle(h, true)
  await toggle(h, true)
  assert.deepEqual(Array.from(h.requests, r => r.url), ['/datasets/native-data/export-options'])
  training(h).props.onToggle({target:{open:false},currentTarget:{open:true}})
  await h.flush()
  assert.equal(h.requests[0].init.signal.aborted, false)
  h.requests[0].resolve(options({check:{task_id:'read',phase:'QUEUED',refreshing:true}}))
  await h.flush()
  await toggle(h, false)
  assert.equal(h.requests[0].init.signal.aborted, true)
  await h.advance(2400)
  assert.equal(h.requests.length, 1)
  h.unmount()
})

test('late capability reads cannot restart polling after close or dataset replacement', async () => {
  const first = dataset()
  await toggle(first, true)
  const stale = first.requests[0]
  await toggle(first, false)
  await toggle(first, true)
  const current = first.requests[1]
  current.resolve(options())
  await first.flush()
  stale.resolve(options({check:{task_id:'stale',phase:'RUNNING',refreshing:true}}))
  await first.advance(2400)
  assert.equal(first.requests.length, 2)
  first.unmount()
  assert.equal(current.init.signal.aborted, true)
  const second = dataset('other-data')
  assert.equal(second.requests.length, 0)
  await toggle(second, true)
  assert.equal(second.requests[0].url, '/datasets/other-data/export-options')
  second.unmount()
})

test('official CPU export is independent of HDF5 and exposes its receipt only after success',async()=>{
  const h=await create(options())
  assert.equal(exportButton(h).props.disabled,false)
  assert.match(text(h.tree),/原始时间以纳秒字段为准/)
  exportButton(h).props.onClick();await h.flush()
  assert.equal(exportButton(h).props.disabled,true)
  assert.equal(h.requests[1].url,'/datasets/native-data/exports')
  assert.deepEqual(JSON.parse(h.requests[1].init.body),{format:'lerobot_v3'})
  assert.equal(nodes(h.tree).filter(n=>n?.type==='a').length,0)
  h.requests[1].resolve({download_url:exportPath, size_bytes:4});await h.flush()
  const {receipt} = nodes(h.tree).find(node => node?.type?.name === 'TrainingExportDownload').props
  assert.equal(receipt.id, priorId)
  assert.equal(receipt.size, 4)
  assert.equal(receipt.format, 'lerobot_v3')
  assert.equal(h.requests.length, 2)
  h.unmount()

  const download = harness('TrainingExportDownload.tsx', {receipt})
  nodes(download.tree).find(node => node?.type === 'button' && text(node).includes('准备下载 LeRobot v3 ZIP')).props.onClick()
  await download.flush()
  assert.equal(download.requests[0].url,exportPath)
  assert.equal(download.requests[0].init.method ?? 'GET','GET')
  download.requests[0].resolve(new Response('data', {headers:{'Content-Type':'application/zip','Content-Length':'4'}}))
  await waitForBlob(download)
  assert.equal(blobLink(download).props.download, `${priorId}.zip`)
  assert.equal(download.requests.length, 1)
  download.unmount()
})

const lookup = async (id = priorId) => {
  const h = harness('TrainingExportDownload.tsx', {receipt:null})
  nodes(h.tree).find(node => node?.type === 'input').props.onChange({target:{value:id}})
  await h.flush()
  nodes(h.tree).find(node => node?.type === 'form').props.onSubmit({preventDefault(){}})
  await h.flush()
  return h
}
const blobLink = h => nodes(h.tree).find(node => node?.type === 'a' && node.props.href.startsWith('blob:'))
const waitForBlob = async h => {
  for (let attempt = 0; attempt < 100 && !blobLink(h); attempt++) {
    await wait(5)
    await h.flush()
  }
  assert.ok(blobLink(h), 'the verified file should be offered for a browser save')
}

test('a known past receipt makes one same-origin GET and exposes the exact verified blob for a manual save', async () => {
  const h = await lookup()
  assert.equal(h.requests[0].url, exportPath)
  assert.equal(h.requests[0].init.mode, 'same-origin')
  assert.equal(h.requests[0].init.redirect, 'error')
  const bytes = Buffer.from([1, 2, 3, 4])
  h.requests[0].resolve(new Response(bytes, {headers:{
    'Content-Type':'application/zip', 'Content-Length':String(bytes.length),
    'Content-Disposition':"attachment; filename*=UTF-8''%E8%AE%AD%E7%BB%83.zip",
  }}))
  await waitForBlob(h)
  const link = blobLink(h)
  assert.equal(link.props.download, '训练.zip')
  assert.match(text(h.tree), new RegExp(createHash('sha256').update(bytes).digest('hex')))
  assert.deepEqual(Buffer.from(await (await fetch(link.props.href)).arrayBuffer()), bytes)
  link.props.onClick()
  await h.flush()
  assert.match(text(h.tree), /下载已交给浏览器/)
  assert.equal(h.requests.length, 1)
  h.unmount()
  await assert.rejects(fetch(link.props.href))
})

test('past export IDs cannot redirect a download or request another resource', async () => {
  const h = await lookup(`https://other.example${exportPath}`)
  assert.match(text(h.tree), /请输入有效导出编号/)
  assert.equal(h.requests.length, 0)
  assert.equal(nodes(h.tree).filter(node => node?.type === 'a').length, 0)
  h.unmount()
})

test('a well-formed manual ID has no streaming action until a successful file response is checked', async () => {
  const h=harness('TrainingExportDownload.tsx',{receipt:null})
  nodes(h.tree).find(n=>n?.type==='input').props.onChange({target:{value:priorId}})
  await h.flush()
  assert.equal(nodes(h.tree).filter(n=>n?.type==='a').length,0)
  assert.doesNotMatch(text(h.tree),/下载已交给浏览器/)
  nodes(h.tree).find(n=>n?.type==='form').props.onSubmit({preventDefault(){}})
  await h.flush()
  h.requests[0].resolve(Response.json({detail:'导出不存在'},{status:404}));await h.flush()
  assert.match(text(h.tree),/导出不存在/)
  assert.equal(nodes(h.tree).filter(n=>n?.type==='a').length,0)
  assert.doesNotMatch(text(h.tree),/下载已交给浏览器/)
  h.unmount()
})

test('editing a checked manual ID clears its link and handoff and requires checking the new ID', async () => {
  const h=await lookup()
  h.requests[0].resolve(new Response(null,{headers:{'Content-Type':'application/zip','Content-Length':'16777217'}}));await h.flush()
  const stream=nodes(h.tree).find(n=>n?.type==='a' && text(n)==='流式下载已有文件')
  assert.ok(stream);stream.props.onClick();await h.flush()
  nodes(h.tree).find(n=>n?.type==='input').props.onChange({target:{value:'export-'+'b'.repeat(32)}});await h.flush()
  assert.equal(nodes(h.tree).filter(n=>n?.type==='a').length,0)
  assert.doesNotMatch(text(h.tree),/下载已交给浏览器/);h.unmount()
})

test('late manual lookup headers cannot expose an old stream after the receipt epoch changes',async()=>{
  const h=await lookup(), old=h.requests[0]
  h.update({receipt:{id:'export-'+'b'.repeat(32),size:16777217,format:'robomimic_hdf5'}})
  assert.equal(old.init.signal.aborted,true)
  old.resolve(new Response(null,{headers:{'Content-Type':'application/zip','Content-Length':'16777217'}}));await h.flush()
  assert.equal(nodes(h.tree).find(n=>n?.type==='a' && text(n)==='流式下载已有文件'),undefined)
  assert.doesNotMatch(text(h.tree),/下载已交给浏览器/);h.unmount()
})

test('large and unknown previous files cancel the probe at the headers and retain an explicit streaming link', async () => {
  for (const length of [null, '16777217']) {
    const h = await lookup()
    let cancelled = false
    const body = new ReadableStream({cancel() {cancelled = true}})
    h.requests[0].resolve(new Response(body, {headers:{'Content-Type':'application/x-hdf5',
      ...(length === null ? {} : {'Content-Length': length})}}))
    await h.flush()
    assert.equal(cancelled, true)
    assert.equal(blobLink(h), undefined)
    assert.match(text(h.tree), /文件大小未知或超过 16 MiB/)
    const link = nodes(h.tree).find(node => node?.type === 'a')
    assert.equal(link.props.href, exportPath)
    assert.ok(link.props.download)
    assert.equal(h.requests.length, 1)
    h.unmount()
  }
})

test('missing, HTML, empty, and truncated or overlong exports show readable errors without publishing blobs', async () => {
  for (const [response, error] of [
    [Response.json({detail:'导出不存在'}, {status:404}), /导出不存在/],
    [new Response('<html>登录</html>', {headers:{'Content-Type':'text/html'}}), /未返回预期的 ZIP 或 HDF5/],
    [new Response('', {headers:{'Content-Type':'application/zip','Content-Length':'0'}}), /大小与服务回执不一致/],
    [new Response('data', {headers:{'Content-Type':'application/zip','Content-Length':'5'}}), /实际文件大小与声明不一致/],
    [new Response(new ReadableStream({start(controller) {
      controller.enqueue(Uint8Array.of(1)); controller.enqueue(Uint8Array.of(2)); controller.close()
    }}), {headers:{'Content-Type':'application/zip','Content-Length':'1'}}), /实际文件大小与声明不一致/],
  ]) {
    const h = await lookup()
    h.requests[0].resolve(response)
    await h.flush()
    assert.match(text(h.tree), error)
    assert.equal(blobLink(h), undefined)
    assert.equal(h.requests.length, 1)
    h.unmount()
  }
})

test('missing environment or incompatible source cannot start export',async()=>{
  for(const changes of [{available:false},{supported:false,reasons:['同源轨迹不能跨划分']}]){
    const h=await create(options(changes))
    assert.equal(exportButton(h).props.disabled,true)
    assert.match(text(h.tree),changes.available===false?/环境尚未安装/:/同源轨迹不能跨划分/)
    h.unmount()
  }
})

test('a pending image reader disables export until the same check completes', async () => {
  const h = await create(options({available:false, check:{task_id:'reader-task', phase:'QUEUED', refreshing:true}}))
  assert.equal(exportButton(h).props.disabled, true)
  assert.match(text(h.tree), /reader-task/)
  await h.advance(1200)
  assert.equal(h.requests[1].url, '/datasets/native-data/export-options')
  h.requests[1].resolve(options({check:{task_id:'reader-task', phase:'SUCCEEDED', refreshing:false}}))
  await h.flush()
  assert.equal(exportButton(h).props.disabled, false)
  await h.advance(1200)
  assert.equal(h.requests.length, 2)
  h.unmount()
})

test('failed official verification leaves no download and offers retry',async()=>{
  const h=await create(options())
  exportButton(h).props.onClick();await h.flush()
  h.requests[1].reject('官方读回失败');await h.flush()
  assert.equal(nodes(h.tree).filter(n=>n?.type==='a').length,0)
  assert.equal(exportButton(h).props.disabled,false)
  exportButton(h).props.onClick();await h.flush()
  assert.equal(h.requests.length,3);h.unmount()
})

const freshId = 'export-' + 'b'.repeat(32)
const receiptA = {id:priorId, size:4, format:'robomimic_hdf5'}
const receiptB = {...receiptA, id:freshId}
const prepareButton = h => nodes(h.tree).find(node => node?.type === 'button' && text(node).startsWith('准备下载'))
const hdfResponse = bytes => new Response(bytes, {headers:{
  'Content-Type':'application/x-hdf5', 'Content-Length':'4',
  'Content-Disposition':'attachment; filename="same-dataset.hdf5"',
}})
const begin = async h => {prepareButton(h).props.onClick(); await h.flush()}

test('replacing or clearing a receipt immediately removes its saved blob and browser handoff', async () => {
  for (const receipt of [receiptB, null, {...receiptA,size:5}, {...receiptA,format:'lerobot_v3'}]) {
    const h = harness('TrainingExportDownload.tsx', {receipt:receiptA})
    await begin(h)
    h.requests[0].resolve(hdfResponse('AAAA'))
    await waitForBlob(h)
    const link = blobLink(h)
    link.props.onClick(); await h.flush()
    assert.match(text(h.tree), /下载已交给浏览器/)
    h.update({receipt})
    assert.equal(blobLink(h), undefined)
    assert.doesNotMatch(text(h.tree), /下载已交给浏览器|已收到/)
    assert.doesNotMatch(text(h.tree), new RegExp(createHash('sha256').update('AAAA').digest('hex')))
    await assert.rejects(fetch(link.props.href))
    h.unmount()
  }
})

test('A resolving after B cannot replace B bytes even when filenames are identical', async () => {
  const h = harness('TrainingExportDownload.tsx', {receipt:receiptA})
  await begin(h)
  const a = h.requests[0]
  h.update({receipt:receiptB})
  assert.equal(a.init.signal.aborted, true)
  assert.equal(prepareButton(h).props.disabled, false)
  await begin(h)
  h.requests[1].resolve(hdfResponse('BBBB'))
  await waitForBlob(h)
  const saved = blobLink(h).props.href
  a.resolve(hdfResponse('AAAA'))
  await h.flush()
  assert.equal(blobLink(h).props.href, saved)
  assert.equal(blobLink(h).props.download, 'same-dataset.hdf5')
  assert.equal(await (await fetch(saved)).text(), 'BBBB')
  assert.match(text(h.tree), new RegExp(createHash('sha256').update('BBBB').digest('hex')))
  assert.doesNotMatch(text(h.tree), new RegExp(createHash('sha256').update('AAAA').digest('hex')))
  h.unmount()
})

test('a cancelled A body finishing cannot release B request lock or overwrite B status', async () => {
  const h = harness('TrainingExportDownload.tsx', {receipt:receiptA})
  await begin(h)
  let body
  h.requests[0].resolve(hdfResponse(new ReadableStream({start(controller) {body = controller}})))
  await h.flush()
  h.update({receipt:receiptB})
  await begin(h)
  body.enqueue(new TextEncoder().encode('AAAA')); body.close()
  await wait(10); await h.flush()
  assert.equal(blobLink(h), undefined)
  assert.equal(prepareButton(h).props.disabled, true)
  assert.match(text(h.tree), /正在读取并核对/)
  // Exercise a duplicate click before React can disable the button too.
  prepareButton(h).props.onClick(); await h.flush()
  assert.equal(h.requests.length, 2)
  h.requests[1].resolve(hdfResponse('BBBB'))
  await waitForBlob(h)
  assert.equal(await (await fetch(blobLink(h).props.href)).text(), 'BBBB')
  h.unmount()
})

test('receipt replacement clears errors and ignores late failure from an aborted request', async () => {
  const h = harness('TrainingExportDownload.tsx', {receipt:receiptA})
  await begin(h)
  h.requests[0].reject(new Error('old failure')); await h.flush()
  assert.match(text(h.tree), /old failure/)
  await begin(h)
  h.update({receipt:receiptB})
  h.requests[1].reject(new Error('late old failure')); await h.flush()
  assert.doesNotMatch(text(h.tree), /old failure/)
  assert.equal(prepareButton(h).props.disabled, false)
  await begin(h)
  h.unmount()
  assert.equal(h.requests[2].init.signal.aborted, true)
  h.requests[2].resolve(hdfResponse('BBBB')); await h.flush()
  assert.equal(blobLink(h), undefined)
})

test('small generated exports retain their own streaming action after header validation failures', async () => {
  for (const [response, error] of [
    [new Response('AAAA', {headers:{'Content-Type':'application/x-hdf5','Content-Length':'16777217'}}), /请使用浏览器流式下载/],
    [new Response('AAAA', {headers:{'Content-Type':'application/x-hdf5','Content-Length':'5'}}), /大小与服务回执不一致/],
    [new Response('AAAA', {headers:{'Content-Type':'text/html','Content-Length':'4'}}), /未返回预期的 ZIP 或 HDF5/],
  ]) {
    const h = harness('TrainingExportDownload.tsx', {receipt:receiptA})
    await begin(h)
    h.requests[0].resolve(response); await h.flush()
    assert.match(text(h.tree), error)
    assert.equal(blobLink(h), undefined)
    const link = nodes(h.tree).find(node => node?.type === 'a' && text(node) === '流式下载刚生成的文件')
    assert.equal(link.props.href, exportPath)
    assert.ok(link.props.download)
    link.props.onClick(); await h.flush()
    assert.match(text(h.tree), /下载已交给浏览器/)
    h.unmount()
  }
})

test('large generated exports use a streaming link without buffering a request', async () => {
  const h = harness('TrainingExportDownload.tsx', {receipt:{...receiptA,size:16777217}})
  assert.equal(prepareButton(h), undefined)
  const link = nodes(h.tree).find(node => node?.type === 'a')
  assert.equal(link.props.href, exportPath)
  assert.ok(link.props.download)
  assert.equal(h.requests.length, 0)
  h.unmount()
})


test('editing a manual ID leaves the verified generated download and its receipt available', async () => {
  const h = harness('TrainingExportDownload.tsx', {receipt:receiptA})
  await begin(h); h.requests[0].resolve(hdfResponse('AAAA')); await waitForBlob(h)
  const link = blobLink(h)
  link.props.onClick()
  nodes(h.tree).find(n=>n?.type==='input').props.onChange({target:{value:'export-'}})
  await h.flush()
  assert.equal(blobLink(h).props.href, link.props.href)
  assert.match(text(h.tree), /下载已交给浏览器/)
  assert.match(text(h.tree), new RegExp(createHash('sha256').update('AAAA').digest('hex')))
  h.unmount()
})

test('an open export dialog resumes a retired probe at the server cooldown', async () => {
  const h = dataset()
  await toggle(h,true)
  h.requests[0].resolve(options({check:{phase:'SUCCEEDED',refreshing:false,error:'已失效',retry_after_seconds:3}}))
  await h.flush(); await h.advance(2999)
  assert.equal(h.requests.length,1)
  await h.advance(1)
  assert.equal(h.requests.length,2)
  h.unmount()
})
