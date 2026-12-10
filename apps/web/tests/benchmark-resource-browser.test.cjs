const assert = require('node:assert/strict')
const { test } = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = { exports: {} }
const prefix = source.slice(0, source.indexOf("test('"))
vm.runInNewContext(prefix + '\nmodule.exports = {harness,nodes,text,find};', { require, module: holder, __dirname, setImmediate, AbortController, URLSearchParams, console, Error })
const { harness, nodes, text, find } = holder.exports
const listing = (name) => ({ items: [{ id: name, kind: 'task', name, native_id: name, benchmark: 'libero', read_only: true }], total: 1, total_pages: 1, task_count: 1, asset_count: 0, collections: [] })

test('official catalog aborts obsolete benchmark requests and never displays them under the new selection', async () => {
  const h = harness('BenchmarkResourceBrowser.tsx', { routeHash: '#/resources/benchmarks?benchmark=libero' })
  find(h, '/benchmark-resources')[0].resolve({ items: [{ id: 'libero', name: 'LIBERO', task_count: 130, engine: 'MuJoCo' }, { id: 'robotwin', name: 'RoboTwin', task_count: 50, engine: 'SAPIEN' }] })
  await h.flush()
  const old = h.requests.find((r) => r.url.startsWith('/benchmark-resources/libero?'))
  h.route('#/resources/benchmarks?benchmark=robotwin')
  assert.equal(old.init.signal.aborted, true)
  old.resolve(listing('obsolete-libero')); await h.flush()
  assert.doesNotMatch(text(h.tree), /obsolete-libero/)
  h.requests.find((r) => r.url.startsWith('/benchmark-resources/robotwin?')).resolve(listing('current-robotwin')); await h.flush()
  assert.match(text(h.tree), /current-robotwin/)
  assert.equal(h.requests.some((r) => r.init.method === 'POST'), false)
  h.unmount()
})

test('catalog filters and detail links preserve the Benchmark and resource identity', async () => {
  const h = harness('BenchmarkResourceBrowser.tsx', { routeHash: '#/resources/benchmarks?benchmark=libero&kind=task&query=cup&page=2' })
  const request = h.requests.find((r) => r.url.startsWith('/benchmark-resources/libero?'))
  assert.match(request.url, /page=2/); assert.match(request.url, /query=cup/)
  request.resolve({ ...listing('cup-id'), page: 2 }); await h.flush()
  const card = nodes(h.tree).find((n) => n?.type === 'a' && n.props.className === 'benchmark-card')
  assert.equal(card.props.href, '#/resources/benchmarks?benchmark=libero&kind=task&id=cup-id')
  nodes(h.tree).find((n) => n?.type === 'button' && text(n) === '安装资产').props.onClick(); await h.flush()
  assert.match(h.hash, /kind=asset/); assert.doesNotMatch(h.hash, /query=|page=/)
  h.unmount()
})

test('official detail errors are visible and do not expose custom resource mutation controls', async () => {
  const h = harness('BenchmarkResourceBrowser.tsx', { routeHash: '#/resources/benchmarks?benchmark=libero&kind=asset&id=model-id' })
  assert.ok(find(h, '/benchmark-resources/libero/asset/model-id').length)
  assert.equal(h.requests.some((r) => r.url.startsWith('/resources')), false)
  find(h, '/benchmark-resources/libero/asset/model-id')[0].reject(new Error('installation is missing')); await h.flush()
  assert.match(text(h.tree), /installation is missing/)
  assert.doesNotMatch(text(h.tree), /删除资源|登记资产|保存版本/)
  h.unmount()
})

test('manual inventory refresh is sent once and does not force scans on later navigation', async () => {
  const h = harness('BenchmarkResourceBrowser.tsx', { routeHash: '#/resources/benchmarks?benchmark=libero' })
  h.requests.find((r) => r.url.startsWith('/benchmark-resources/libero?')).resolve(listing('old')); await h.flush()
  nodes(h.tree).find((n) => n?.type === 'button' && text(n).includes('刷新目录')).props.onClick(); await h.flush()
  const refresh = h.requests.at(-1)
  assert.match(refresh.url, /refresh=true/)
  assert.match(text(h.tree), /old/)
  refresh.resolve(listing('new')); await h.flush()
  h.route('#/resources/benchmarks?benchmark=robotwin')
  assert.doesNotMatch(h.requests.at(-1).url, /refresh=/)
  assert.doesNotMatch(text(h.tree), /new/)
  h.unmount()
})

test('polling diagnostic options keeps the bound native task and the edited step limit', async () => {
  const benchmark = {id: 'libero', name: 'LIBERO', tasks: [{id:'first',name:'First'}, {id:'target',name:'Target', max_episode_steps:150}],
    backends:[{id:'mujoco',name:'MuJoCo',available:true}], policies:[{id:'zero',name:'Zero'}]}
  const h = harness('CreateRunPanel.tsx', {benchmarks:[benchmark], mode:'single', selected:'libero', taskId:'target',
    onCreated(){}, showNotice(){}, disabled:false}, undefined, 'CreateRunPanel')
  const steps = () => nodes(h.tree).find(n => n?.type === 'input' && n.props.max === 20000)
  assert.equal(steps().props.value,150)
  steps().props.onChange({target:{value:'26'}}); await h.flush()
  h.update({benchmarks:[{...benchmark,tasks:benchmark.tasks.map(t => ({...t}))}]})
  assert.equal(steps().props.value,26)
  nodes(h.tree).find(n => n?.type === 'form').props.onSubmit({preventDefault(){}})
  assert.equal(JSON.parse(h.requests[0].init.body).task_id,'target')
  assert.equal(JSON.parse(h.requests[0].init.body).max_steps,26)
  h.requests[0].resolve({id:'r'}); await h.flush(); h.unmount()
})

test('a diagnostic bookmark resolves the exact native task and replaces the URL with the catalog ID', async () => {
  const h = harness('BenchmarkResourceBrowser.tsx', {routeHash:'#/system/checks?benchmark=libero&task=cup%2Fone'})
  const match = h.requests.find(r => r.url.includes('native_id=cup%2Fone'))
  assert.ok(match)
  match.resolve(listing('other')); await h.flush()
  assert.match(text(h.tree), /不在当前 Benchmark 目录/)
  h.route('#/system/checks?benchmark=libero&task=cup%2Ftwo')
  h.requests.find(r => r.url.includes('native_id=cup%2Ftwo')).resolve({
    ...listing('found'), items:[{id:'catalog-id', kind:'task', native_id:'cup/two', name:'Task', benchmark:'libero'}]})
  await h.flush()
  assert.equal(h.hash, '#/resources/benchmarks?benchmark=libero&kind=task&id=catalog-id&action=diagnose')
  assert.equal(find(h, '/benchmark-resources/libero/task/catalog-id').length,1)
  assert.equal(h.requests.some(r => r.init.method === 'POST'),false)
  h.unmount()
})
