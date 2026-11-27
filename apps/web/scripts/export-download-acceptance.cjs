// Loopback-only manual acceptance of real export files with controlled response order.
// node scripts/export-download-acceptance.cjs /absolute/samples.json [port]
// samples.json: {exports: [{label: 'A'|'B', path, sha256, receipt: {id, format, size_bytes}}]}
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const http = require('node:http')
const { createHash } = require('node:crypto')
const { buildSync } = require('esbuild')

const samplesPath = path.resolve(process.argv[2] || '')
const samples = JSON.parse(fs.readFileSync(samplesPath, 'utf8'))
const files = samples.exports.map((entry) => {
  const bytes = fs.readFileSync(entry.path)
  if (createHash('sha256').update(bytes).digest('hex') !== entry.sha256) throw new Error('Sample SHA-256 mismatch')
  if (!/^export-[0-9a-f]{32}$/.test(entry.receipt.id)) throw new Error('Invalid export ID')
  if (bytes.length !== entry.receipt.size_bytes) throw new Error('Sample receipt size mismatch')
  return { ...entry, bytes }
})
if (files.length < 2 || files[0].label !== 'A' || files[1].label !== 'B')
  throw new Error('Supply A and B exports first')
const receipts = files.map(({ label, receipt, sha256 }) => ({
  label,
  id: receipt.id,
  size: receipt.size_bytes,
  format: receipt.format,
  sha256,
}))
const webRoot = path.resolve(__dirname, '..')
const temporary = fs.mkdtempSync(path.join(os.tmpdir(), 'sim-export-browser-'))
const eventsPath = path.join(temporary, 'events.jsonl')
const source = `
import React, {useState} from 'react'
import {createRoot} from 'react-dom/client'
import TrainingExportDownload from './src/features/data/TrainingExportDownload'
const receipts = ${JSON.stringify(receipts)}
const originalFetch = window.fetch.bind(window)
let delayA = false, releaseA = null, responseMode = 'normal', log = () => {}
function event(type, details = {}) {
  const row = {at:new Date().toISOString(), type, ...details}
  log(row)
  void originalFetch('/acceptance-event', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(row)})
}
window.fetch = async (input, init = {}) => {
  const deferred = delayA && input === '/api/dataset-exports/' + receipts[0].id
  const id = String(input).split('/').at(-1)
  event('request', {id, deferred, signalAborted:!!init.signal?.aborted})
  const requestUrl = String(input).startsWith('/api/dataset-exports/') && responseMode === 'mime' ? input + '?mime=html' : input
  if (!deferred) {
    const response = await originalFetch(requestUrl, init)
    event('response', {id, status:response.status})
    return response
  }
  // The acceptance transport intentionally ignores AbortSignal. The production
  // component must still refuse this stale completion after switching receipts.
  const response = await originalFetch(requestUrl, {...init,signal:undefined})
  const bytes = await response.arrayBuffer()
  event('A-held', {id, bytes:bytes.byteLength})
  await new Promise(resolve => {releaseA = resolve})
  releaseA = null
  event('A-released', {id, signalAborted:!!init.signal?.aborted})
  return new Response(bytes, {status:response.status,headers:response.headers})
}
function Acceptance() {
  const [selected,setSelected] = useState(0)
  const [events,setEvents] = useState([])
  const [fault,setFault] = useState('normal')
  const receipt = selected === null ? null : {...receipts[selected],size:receipts[selected].size+(fault==='size'?1:0)}
  log = row => setEvents(current => [...current,row])
  return <main>
    <h1>导出回执乱序验收</h1>
    <p>隔离测试实例的两份真实 robomimic 包。组件直接来自本次工作树；此页不写正式服务。</p>
    <p>A 动作边界 −1..1，B 动作边界 −2..2；两者文件名相同，内容与摘要不同。</p>
    <div className="controls">
      {receipts.map((receipt,index)=><button key={receipt.id} onClick={() => {setSelected(index);event('select',{label:receipt.label})}}>切到 {receipt.label}</button>)}
      <button onClick={() => {setSelected(null);event('select',{label:'none'})}}>清除回执</button>
      <label><input type="checkbox" onChange={e => {delayA=e.target.checked;event('delay-A',{enabled:delayA})}}/>延迟 A（测试传输忽略取消）</label>
      <button disabled={!events.some(row=>row.type==='A-held') || !releaseA} onClick={() => releaseA?.()}>释放 A 响应</button>
    </div>
    <label>异常场景 <select value={fault} onChange={e=>{setFault(e.target.value);responseMode=e.target.value;event('fault',{mode:e.target.value})}}>
      <option value="normal">正常</option><option value="size">回执大小不符</option><option value="mime">响应内容类型错误</option>
    </select></label>
    <p>当前回执：{selected === null ? '无' : receipts[selected].label}</p>
    <section><TrainingExportDownload receipt={receipt}/></section>
    <h2>预期文件</h2>
    {receipts.map(r=><p key={r.id}>{r.label} · {r.id} · {r.size} 字节 · SHA-256 {r.sha256}</p>)}
    <h2>时序回执</h2><pre>{events.map(row=>JSON.stringify(row)).join('\\n')}</pre>
  </main>
}
createRoot(document.getElementById('root')).render(<Acceptance/>)
`
const bundle = buildSync({
  stdin: { contents: source, resolveDir: webRoot, sourcefile: 'export-acceptance.tsx', loader: 'tsx' },
  bundle: true,
  format: 'esm',
  jsx: 'automatic',
  write: false,
  define: { 'process.env.NODE_ENV': '"production"' },
}).outputFiles[0].contents
const html = `<!doctype html><meta charset="utf-8"><title>导出乱序验收</title>
<style>body{font:16px system-ui;margin:30px;color:#172131}main{max-width:1150px;margin:auto}button,.button{padding:10px;margin:5px;border:1px solid #bbb;border-radius:5px;cursor:pointer;display:inline-block}button:disabled{opacity:.5;cursor:default}section{padding:20px;border:2px solid #6683aa}input{padding:8px}pre{white-space:pre-wrap;font-size:12px}code{word-break:break-all}.generation-error{color:#b32020}.button.primary{background:#e2f0ff}</style>
<div id="root"></div><script type="module" src="/acceptance.js"></script>`
const server = http.createServer(async (req, res) => {
  res.setHeader('Cache-Control', 'no-store')
  if (req.url === '/' && req.method === 'GET') {
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' }).end(html)
  } else if (req.url === '/acceptance.js' && req.method === 'GET') {
    res.writeHead(200, { 'Content-Type': 'text/javascript' }).end(bundle)
  } else if (req.url === '/acceptance-event' && req.method === 'POST') {
    let body = ''
    for await (const chunk of req) {
      body += chunk
      if (body.length > 8192) return res.writeHead(413).end()
    }
    const row = JSON.parse(body)
    fs.appendFileSync(eventsPath, JSON.stringify(row) + '\n')
    res.writeHead(204).end()
  } else {
    const requested = new URL(req.url, 'http://127.0.0.1')
    const file = files.find((entry) => requested.pathname === '/api/dataset-exports/' + entry.receipt.id)
    if (!file || req.method !== 'GET') return res.writeHead(404).end()
    const extension = file.receipt.format === 'lerobot_v3' ? 'zip' : 'hdf5'
    const transfer = {
      id: file.receipt.id,
      path: requested.pathname,
      bytes: file.bytes.length,
      mode: requested.searchParams.get('mime') || 'normal',
    }
    const logTransfer = (type) =>
      fs.appendFileSync(eventsPath, JSON.stringify({ at: new Date().toISOString(), type, ...transfer }) + '\n')
    logTransfer('server-export-start')
    res.on('finish', () => logTransfer('server-export-finish'))
    req.on('aborted', () => logTransfer('server-export-aborted'))
    res.writeHead(200, {
      'Content-Type':
        requested.searchParams.get('mime') === 'html'
          ? 'text/html'
          : extension === 'zip'
            ? 'application/zip'
            : 'application/x-hdf5',
      'Content-Length': file.bytes.length,
      'Content-Disposition': 'attachment; filename="same-dataset.' + extension + '"',
    })
    res.end(file.bytes)
  }
})
server.listen(Number(process.argv[3] || 18751), '127.0.0.1', () => {
  console.log(JSON.stringify({ url: `http://127.0.0.1:${server.address().port}/`, eventsPath, samplesPath }))
})
