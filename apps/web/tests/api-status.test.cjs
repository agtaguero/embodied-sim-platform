const assert=require('node:assert/strict'),{test}=require('node:test')
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),ts=require('../node_modules/typescript')
test('HTTP failures retain status for distinguishing rejected mutations from lost responses',async()=>{
 const module={exports:{}}
 const code=ts.transpileModule(fs.readFileSync(require('./source-files.cjs').sourceFile('api.ts'),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText
 vm.runInNewContext(code,{module,exports:module.exports,Error,Object,fetch:async()=>({ok:false,status:409,json:async()=>({detail:'claimed'})})})
 await assert.rejects(module.exports.api('/generation-batches'),error=>error instanceof Error&&error.status===409&&error.message==='claimed')
})

test('all response types request authentication before callers consume a 401 body',async()=>{
 const module={exports:{}}, events=[], bodies=[]
 const responses=[
  {ok:false,status:401,json:async()=>{bodies.push('json');return {detail:'login required'}}},
  {ok:false,status:401,blob:async()=>{bodies.push('blob');return 'bytes'}},
  {ok:false,status:401,json:async()=>{bodies.push('malformed');throw new SyntaxError('not JSON')}},
 ]
 const code=ts.transpileModule(fs.readFileSync(require('./source-files.cjs').sourceFile('api.ts'),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText
 vm.runInNewContext(code,{module,exports:module.exports,Error,Object,Event,window:{dispatchEvent:event=>events.push(event.type)},fetch:async()=>responses.shift()})
 await assert.rejects(module.exports.api('/private'),error=>error.status===401)
 assert.deepEqual(events,['sim-platform:auth-required'])
 const binary=await module.exports.fetchApi('/api/private/file')
 assert.equal(events.length,2)
 assert.deepEqual(bodies,['json'])
 assert.equal(await binary.blob(),'bytes')
 await assert.rejects(module.exports.api('/private'),/HTTP 401/)
 assert.deepEqual(events,Array(3).fill('sim-platform:auth-required'))
 assert.deepEqual(bodies,['json','blob','malformed'])
})

test('a reloaded tab resends its unacknowledged command key and clears it after reading the receipt', async () => {
  const { webcrypto } = require('node:crypto')
  const saved = new Map()
  const sent = []
  const sessionStorage = {
    getItem: (key) => saved.get(key) || null,
    setItem: (key, value) => saved.set(key, value),
    removeItem: (key) => saved.delete(key),
  }
  const code = ts.transpileModule(fs.readFileSync(require('./source-files.cjs').sourceFile('api.ts'), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  function replica(loseResponse) {
    const module = { exports: {} }
    const fetch = async (_, init) => {
      sent.push(init.headers['idempotency-key'])
      if (loseResponse) throw new TypeError('connection closed after commit')
      return { ok: true, status: 201, json: async () => ({ id: 'fixed' }) }
    }
    vm.runInNewContext(code, { module, exports: module.exports, fetch, Error, Headers,
      TextEncoder, crypto: webcrypto, window: { sessionStorage } })
    return (key, body) => module.exports.api('/protocol-plans', {
      method: 'POST', headers: { 'Idempotency-Key': key }, body: JSON.stringify({ name: body }),
    })
  }
  await assert.rejects(replica(true)('first', 'private name'), /connection closed/)
  assert.equal(saved.size, 1)
  assert.ok(!JSON.stringify([...saved]).includes('private name'))
  assert.equal((await replica(false)('after-reload', 'private name')).id, 'fixed')
  assert.equal(saved.size, 0)
  await replica(false)('new', 'private name')
  assert.deepEqual(sent, ['first', 'first', 'new'])
})

test('capture retries keep an uncertain key and replace a definitively expired one', async () => {
  const { webcrypto } = require('node:crypto')
  const storage = new Map(), sent = [], module = {exports: {}}
  const sessionStorage = {
    getItem: key => storage.get(key) || null,
    setItem: (key, value) => storage.set(key, value),
    removeItem: key => storage.delete(key),
  }
  const replies = [
    new Response(JSON.stringify({detail: {message: 'still queued'}}), {status: 503}),
    new Response(JSON.stringify({detail: 'QUEUE_DEADLINE'}), {status: 409, headers: {'Idempotency-Status': 'terminal'}}),
    new Response(JSON.stringify({id: 'next'}), {status: 201}),
  ]
  const fetch = async (_, init) => { sent.push(init.headers['idempotency-key']); return replies.shift() }
  const code = ts.transpileModule(fs.readFileSync(require('./source-files.cjs').sourceFile('api.ts'), 'utf8'), {
    compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022},
  }).outputText
  vm.runInNewContext(code, {module, exports: module.exports, fetch, Error, Headers, TextEncoder, crypto: webcrypto,
    window: {sessionStorage}})
  const click = () => module.exports.api('/capture-sessions', {method: 'POST', persistSubmission: true,
    body: JSON.stringify({recipe_id: 'portable'})})
  await assert.rejects(click(), /still queued/)
  await assert.rejects(click(), /QUEUE_DEADLINE/)
  assert.equal((await click()).id, 'next')
  assert.equal(sent[1], sent[0])
  assert.notEqual(sent[2], sent[1])
  assert.equal(storage.size, 0)
})
