const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports: {}}
vm.runInNewContext(source.slice(0, source.indexOf("test('")) + '\nmodule.exports={harness,nodes,text,find};', {require, module: holder, __dirname, setImmediate, AbortController, URLSearchParams, Event, console, Error})
const {harness, nodes, text, find} = holder.exports
const routeHash = '#/data/datasets?return_to=%23%2Fdata%2Fcreate%3Fmethod%3Dvalidation&dataset_id=dataset-gen-test'
const start = () => harness('WorkspaceRecovery.tsx', {routeHash})

test('a failed workspace checks access once and offers explicit reload at the unchanged route', async () => {
  const h = start()
  assert.match(text(h.tree), /当前页面未能加载/)
  assert.match(text(h.tree), /正在检查登录状态/)
  find(h, '/auth/session')[0].resolve({authenticated: true}); await h.flush()
  assert.match(text(h.tree), /登录仍然有效/)
  await h.advance(60000)
  assert.equal(find(h, '/auth/session').length, 1)
  assert.equal(h.reloads.length, 0)
  nodes(h.tree).find(node => node?.type === 'button').props.onClick()
  assert.deepEqual(Array.from(h.reloads), ['/' + routeHash])
  assert.equal(h.hash, routeHash)
  h.unmount()
})

test('an unauthenticated session uses the existing access gate event without changing the route', async () => {
  const h = start()
  find(h, '/auth/session')[0].resolve({authenticated: false}); await h.flush()
  assert.deepEqual(Array.from(h.events), ['sim-platform:auth-required'])
  assert.equal(h.hash, routeHash)
  assert.equal(h.reloads.length, 0)
  h.unmount()
})

test('an unavailable session service leaves a readable error and never retries or reloads itself', async () => {
  const h = start()
  find(h, '/auth/session')[0].reject(new Error('network offline')); await h.flush()
  assert.match(text(h.tree), /无法确认登录状态：\s*network offline/)
  await h.advance(60000)
  assert.equal(find(h, '/auth/session').length, 1)
  assert.equal(h.reloads.length, 0)
  assert.equal(h.events.length, 0)
  h.unmount()
})

test('unmount aborts the session probe and ignores even a non-cooperative late response', async () => {
  const h = start(), request = find(h, '/auth/session')[0]
  h.unmount()
  assert.equal(request.init.signal.aborted, true)
  request.resolve({authenticated: false}); await h.flush()
  assert.equal(h.events.length, 0)
  assert.equal(h.reloads.length, 0)
})
