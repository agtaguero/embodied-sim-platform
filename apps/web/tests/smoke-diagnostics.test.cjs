const assert = require('node:assert/strict')
const {test} = require('node:test')
const {EventEmitter} = require('node:events')
const {diagnosticUrl, trackRequests, stopServer} = require('../scripts/smoke.cjs')

test('smoke request evidence retains timing and paths without credential values', () => {
  const page = new EventEmitter()
  const wait = trackRequests(page)
  const request = {
    method: () => 'GET',
    url: () => 'http://user:password@example.test/api/capture-options?token=private&session_cookie=private&task=demo',
  }
  page.emit('request', request)
  const pending = wait.diagnostics().pending
  assert.equal(pending.length, 1)
  assert.equal(pending[0].method, 'GET')
  assert.equal(new URL(pending[0].url).pathname, '/api/capture-options')
  assert.equal(new URL(pending[0].url).searchParams.get('task'), 'demo')
  assert.ok(pending[0].duration_ms >= 0)
  assert.doesNotMatch(JSON.stringify(wait.diagnostics()), /private|user:password/)
  page.emit('requestfinished', request)
  const completed = wait.diagnostics()
  assert.equal(completed.pending.length, 0)
  assert.equal(completed.recent.length, 1)
  assert.ok(completed.recent[0].duration_ms >= 0)
  assert.doesNotMatch(JSON.stringify(completed), /private|user:password/)
  assert.equal(diagnosticUrl('http://example.test/api/item?Authorization=secret'), 'http://example.test/api/item?Authorization=%5Bredacted%5D')
})


test('shutdown returns when the server has already exited through a signal', async () => {
  const {spawn} = require('node:child_process')
  const {once} = require('node:events')
  const child=spawn(process.execPath,['-e','setInterval(() => {}, 1000)'])
  await once(child,'spawn')
  const exited=once(child,'exit')
  child.kill('SIGTERM')
  await exited
  assert.equal(child.exitCode,null)
  assert.equal(child.signalCode,'SIGTERM')
  let timeout
  try {
    await Promise.race([stopServer(child),new Promise((_,reject)=>{timeout=setTimeout(()=>reject(new Error('already-exited shutdown stalled')),1000)})])
  } finally { clearTimeout(timeout) }
})
