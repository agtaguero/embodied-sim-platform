const { test } = require('node:test')
const assert = require('node:assert/strict')
const { createHash, randomBytes, webcrypto } = require('node:crypto')
const { deflateSync, gzipSync } = require('node:zlib')
const fs = require('node:fs'), vm = require('node:vm'), ts = require('typescript')
const { sourceFile } = require('./source-files.cjs')

const source = ts.transpileModule(fs.readFileSync(sourceFile('benchmark-download.ts'), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText
const hash = (b) => createHash('sha256').update(b).digest('hex')
function loader(fetchApi, decoder = DecompressionStream) {
  const module = { exports: {} }
  const readJsonResponse = async (r) => { throw new Error('HTTP ' + r.status) }
  vm.runInNewContext(source, { module, exports: module.exports, require: () => ({ fetchApi, readJsonResponse }),
    DecompressionStream: decoder, crypto: webcrypto, Blob, AbortController, Uint8Array, TypeError })
  return module.exports.downloadBenchmarkFiles
}
const file = (raw) => ({ url: '/file?path=mesh.stl', path: 'mesh.stl', size_bytes: raw.length, sha256: hash(raw) })

test('verified parts are assembled out of order and only an interrupted part is fetched again', async () => {
  const raw = Buffer.concat([randomBytes(300000), Buffer.alloc(100000)])
  const packed = deflateSync(raw), partSize = 65536
  const desc = { ...file(raw), transfer: { encoding: 'deflate', size_bytes: packed.length, sha256: hash(packed), part_bytes: partSize } }
  const attempts = new Map(), progress = []
  let active = 0, peak = 0
  const load = loader(async (url) => {
    const index = Number(new URL(url, 'https://site.test').searchParams.get('part'))
    attempts.set(index, (attempts.get(index) || 0) + 1)
    peak = Math.max(peak, ++active)
    await new Promise((resolve) => setTimeout(resolve, index ? 1 : 10))
    active--
    const chunk = packed.subarray(index * partSize, (index + 1) * partSize)
    if (index === 1 && attempts.get(index) === 1) return new Response(chunk.subarray(0, 12))
    return new Response(chunk)
  })
  const model = await load([desc], new AbortController().signal, (n, total) => {
    assert.equal(total, packed.length)
    assert.ok(n >= 0 && n <= total)
    progress.push(n)
  })
  assert.deepEqual(Buffer.from(model.get(desc.path)), raw)
  assert.equal(progress.at(-1), packed.length)
  assert.equal(peak, 4)
  assert.deepEqual([...attempts.keys()].sort(), [0, 1, 2, 3, 4])
  for (const [i, count] of attempts) assert.equal(count, i === 1 ? 2 : 1)
})

test('original URLs work for older catalogues and checksum errors and authorization failures are terminal', async () => {
  const raw = Buffer.from('installed mesh'), desc = file(raw), urls = []
  const load = loader(async (url) => { urls.push(url); return new Response(raw) })
  assert.deepEqual(Buffer.from((await load([desc], new AbortController().signal, () => {})).get(desc.path)), raw)
  assert.deepEqual(urls, [desc.url])
  await assert.rejects(load([{ ...desc, sha256: '0'.repeat(64) }], new AbortController().signal, () => {}), /摘要不符/)
  const packed = { ...desc, transfer: { encoding: 'identity', size_bytes: raw.length, sha256: desc.sha256, part_bytes: 65536 } }
  let calls = 0
  const denied = loader(async () => { calls++; return new Response(null, { status: 403 }) })
  await assert.rejects(denied([packed], new AbortController().signal, () => {}), /403/)
  assert.equal(calls, 1)
})

test('uncompressed historical packs support independently gzipped parts and plain parts in one file', async () => {
  const raw = Buffer.concat([Buffer.alloc(65536), randomBytes(20000)])
  const desc = { ...file(raw), transfer: { encoding: 'identity', size_bytes: raw.length, sha256: hash(raw), part_bytes: 65536 } }
  const load = loader(async (url, init) => {
    assert.ok(init.headers.Accept.includes('application/gzip'))
    return url.endsWith('part=0')
      ? new Response(gzipSync(raw.subarray(0, 65536)), { headers: { 'Content-Type': 'application/gzip' } })
      : new Response(raw.subarray(65536), { headers: { 'Content-Type': 'application/octet-stream' } })
  })
  assert.deepEqual(Buffer.from((await load([desc], new AbortController().signal, () => {})).get(desc.path)), raw)
})

test('a failed part stops its siblings and changing model cancels pending reads', async () => {
  const raw = Buffer.alloc(65536 * 3)
  const f = { ...file(raw), transfer: { encoding: 'identity', size_bytes: raw.length, sha256: hash(raw), part_bytes: 65536 } }
  let failed = 0, cancelled = 0
  const load = loader(async (url, init) => {
    if (url.endsWith('part=0')) { failed++; throw new TypeError('network interrupted') }
    return new Promise((_, reject) => init.signal.addEventListener('abort', () => { cancelled++; reject(init.signal.reason) }, { once: true }))
  })
  await assert.rejects(load([f], new AbortController().signal, () => {}), /传输中断.*mesh.stl/)
  assert.equal(failed, 2)
  assert.equal(cancelled, 2)
  const leaving = new AbortController()
  const pending = loader(async (url, init) => new Promise((_, reject) => {
    init.signal.addEventListener('abort', () => reject(init.signal.reason), { once: true })
  }))([f], leaving.signal, () => {})
  leaving.abort()
  await assert.rejects(pending, { name: 'AbortError' })
})
