// Run: node --test apps/web/tests/polling.test.cjs
// Actual TSX/hooks run in memory with deterministic React hooks, API promises and
// timers. This exercises lifecycle and rendered element trees, not a browser DOM.
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const ts = require('../node_modules/typescript')
const source = path.resolve(__dirname, '../src')
const tick = () => new Promise(resolve => setImmediate(resolve))

function harness(entry, initialProps = {}, hookOptions, componentName) {
  const slots = [], modules = new Map(), requests = [], timers = new Map()
  let cursor = 0, dirty = true, mounted = true, props = initialProps, tree, now = 0, timerId = 0
  let effects = []
  const same = (a, b) => a && b && a.length === b.length && a.every((v, i) => Object.is(v, b[i]))
  const React = {
    useState(initial) {
      const index = cursor++
      if (!slots[index]) slots[index] = {value: typeof initial === 'function' ? initial() : initial}
      const set = value => {
        if (!mounted) return
        const next = typeof value === 'function' ? value(slots[index].value) : value
        if (!Object.is(next, slots[index].value)) { slots[index].value = next; dirty = true }
      }
      return [slots[index].value, set]
    },
    useRef(value) {
      const index = cursor++
      if (!slots[index]) slots[index] = {value: {current: value}}
      return slots[index].value
    },
    useMemo(fn, deps) {
      const index = cursor++
      if (!slots[index] || !same(slots[index].deps, deps)) slots[index] = {value: fn(), deps}
      return slots[index].value
    },
    useSyncExternalStore(subscribe, snapshot) { React.useEffect(() => subscribe(() => {dirty = true}), [subscribe]); return snapshot() },
    useCallback(fn, deps) { return React.useMemo(() => fn, deps) },
    useEffect(fn, deps) {
      const index = cursor++
      if (!slots[index] || !same(slots[index].deps, deps)) {
        const previous = slots[index]
        slots[index] = {deps, cleanup: previous?.cleanup}
        effects.push(() => { previous?.cleanup?.(); slots[index].cleanup = fn() })
      }
    },
  }
  const api = (url, init = {}) => new Promise((resolve, reject) => requests.push({url, init, resolve, reject}))
  const listeners = new Map()
  let hash = initialProps.routeHash || (entry === 'GenerationCenter.tsx' ? `#/data/${initialProps.view === 'datasets' ? 'datasets' : 'recipes'}` : '#/overview/home')
  const window = {
    scrollTo() {},
    location: {get hash() { return hash }, set hash(value) { hash = value; window.dispatchEvent({type: 'hashchange'}) }},
    history: {replaceState(_state, _unused, value) { hash = value }},
    addEventListener(name, fn) {if (!listeners.has(name)) listeners.set(name, new Set()); listeners.get(name).add(fn)},
    removeEventListener(name, fn) {listeners.get(name)?.delete(fn)},
    dispatchEvent(event) {listeners.get(event.type)?.forEach(fn => fn())},
    setTimeout(fn, ms) { const id = ++timerId; timers.set(id, {fn, at: now + ms}); return id },
    clearTimeout(id) { timers.delete(id) },
    setInterval() { throw new Error('Unexpected interval in tested lifecycle') },
    clearInterval() {},
  }
  const stub = name => ({default: {[name]: () => null}[name]})
  function load(name) {
    if (modules.has(name)) return modules.get(name)
    const module = {exports: {}}
    modules.set(name, module.exports)
    const context = {
      module, exports: module.exports, AbortController, URLSearchParams, console, window, Event: class {constructor(type) {this.type = type}},
      document: {getElementById() {return null}},
      require(dependency) {
        if (dependency === 'react') return React
        if (dependency === 'react/jsx-runtime') return {jsx: (type, props) => ({type, props}), jsxs: (type, props) => ({type, props}), Fragment: 'fragment'}
        if (dependency === './libero-task-state') return load('libero-task-state.ts')
        if (dependency === './api') return {api}
        if (dependency === './workspace-navigation') return load('workspace-navigation.ts')
        if (dependency === './data-workspace-state') return load('data-workspace-state.tsx')
        if (dependency === './usePolledResource') return load('usePolledResource.ts')
        if (dependency === 'lucide-react') return new Proxy({}, {get: (_, key) => stub(String(key)).default})
        return stub(dependency.replace('./', ''))
      },
    }
    const code = ts.transpileModule(fs.readFileSync(path.join(source, name), 'utf8') + (name === entry && componentName ? `\nexport {${componentName} as TestedComponent}` : ''), {
      compilerOptions: {module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022},
    }).outputText
    vm.runInNewContext(code, context, {filename: name})
    modules.set(name, module.exports)
    return module.exports
  }
  const module = load(entry)
  const render = () => {
    let count = 0
    while (dirty && mounted) {
      assert.ok(++count < 30, 'render loop must settle')
      dirty = false; cursor = 0; effects = []
      tree = hookOptions ? module.usePolledResource(props.path || '/resource', {...hookOptions, ...props.options}) : (componentName ? module.TestedComponent : module.default)(props)
      effects.forEach(effect => effect())
    }
    return tree
  }
  const flush = async () => { await tick(); return render() }
  render()
  return {
    route(value) {window.location.hash = value; return render()}, get hash() {return hash},
    requests, timers, get tree() { return render() }, flush,
    update(next) { props = {...props, ...next}; dirty = true; return render() },
    async advance(ms) {
      const target = now + ms
      while (true) {
        const next = [...timers].filter(([, t]) => t.at <= target).sort((a, b) => a[1].at - b[1].at)[0]
        if (!next) break
        timers.delete(next[0]); now = next[1].at; next[1].fn(); await flush()
      }
      now = target; return flush()
    },
    unmount() { mounted = false; slots.forEach(slot => slot?.cleanup?.()) },
  }
}
function nodes(tree) {
  if (tree == null || typeof tree === 'boolean') return []
  if (Array.isArray(tree)) return tree.flatMap(nodes)
  if (typeof tree !== 'object') return [tree]
  return [tree, ...nodes(tree.props?.children)]
}
const text = tree => nodes(tree).filter(value => typeof value === 'string' || typeof value === 'number').join(' ')
const form = h => nodes(h.tree).find(node => node?.type?.name === 'GenerationForm')
const find = (h, url) => h.requests.filter(request => request.url === url)
const catalogUrl = '/generation-recipes?background=true'
const ready = (items = []) => ({items, coverage: [], catalog_status: {state: 'ready', checked_at: '2026-10-26T00:00:00Z', error: null, refreshing: false}})
const loading = () => ({...ready(), catalog_status: {state: 'loading', checked_at: null, error: null, refreshing: true}})
const generation = () => harness('GenerationCenter.tsx', {view: 'generations', refreshToken: 0, showNotice() {}})

test('recipe page reads only its catalog and source datasets while jobs remain unmounted', async () => {
  const h = generation()
  assert.deepEqual(h.requests.map(r => r.url), [catalogUrl, '/datasets'])
  find(h, '/datasets')[0].resolve({items: [{id: 'source-now'}]})
  await h.flush()
  assert.equal(form(h).props.datasets[0].id, 'source-now')
  assert.equal(form(h).props.checking, true)
  assert.doesNotMatch(text(h.tree), /生成作业|还没有生成作业/)
  h.unmount()
})

test('datasets view requests and polls only datasets', async () => {
  const h = harness('GenerationCenter.tsx', {view: 'datasets', refreshToken: 0, showNotice() {}})
  assert.deepEqual(h.requests.map(r => r.url), ['/datasets'])
  assert.doesNotMatch(text(h.tree), /生成成功或导入示范后/)
  h.requests[0].resolve({items: [{id: 'dataset-now', task_id: 'task', status: 'READY', accepted_episodes: 1, split: 'TRAIN'}]})
  await h.flush(); assert.match(text(h.tree), /dataset-now/)
  await h.advance(12000)
  assert.deepEqual(h.requests.map(r => r.url), ['/datasets', '/datasets'])
  h.unmount()
})

test('catalog loading polls until ready then stops without requesting jobs', async () => {
  const h = generation()
  find(h, catalogUrl)[0].resolve(loading())
  find(h, '/datasets')[0].resolve({items: []})
  await h.flush(); await h.advance(2000)
  assert.equal(find(h, catalogUrl).length, 2)
  find(h, catalogUrl)[1].resolve(ready([{id: 'checked'}])); await h.flush()
  assert.equal(form(h).props.checking, false)
  assert.equal(form(h).props.checkedAt, '2026-10-26T00:00:00Z')
  await h.advance(20000)
  assert.equal(find(h, catalogUrl).length, 2)
  assert.equal(find(h, '/generations').length, 0)
  h.unmount()
})

test('explicit catalog refresh uses refresh=true once, keeps snapshot, then reads ordinary snapshots', async () => {
  const h = generation()
  find(h, catalogUrl)[0].resolve(ready([{id: 'previous'}])); await h.flush()
  form(h).props.onRefresh(); await h.flush()
  assert.equal(find(h, `${catalogUrl}&refresh=true`).length, 1)
  find(h, `${catalogUrl}&refresh=true`)[0].resolve({...ready([{id: 'previous'}]), catalog_status: {...ready().catalog_status, refreshing: true}})
  await h.flush()
  assert.equal(form(h).props.recipes[0].id, 'previous')
  assert.equal(form(h).props.checking, true)
  await h.advance(2000)
  assert.equal(find(h, `${catalogUrl}&refresh=true`).length, 1)
  assert.equal(find(h, catalogUrl).length, 2)
  find(h, catalogUrl)[1].resolve(ready([{id: 'new'}])); await h.flush()
  assert.equal(form(h).props.recipes[0].id, 'new')
  h.unmount()
})

test('backend catalog errors retain snapshot, stop polling and allow retry', async () => {
  const h = generation()
  find(h, catalogUrl)[0].resolve({...ready([{id: 'previous'}]), catalog_status: {...ready().catalog_status, state: 'error', error: 'asset unavailable'}})
  await h.flush()
  assert.equal(form(h).props.catalogError, 'asset unavailable')
  assert.equal(form(h).props.recipes[0].id, 'previous')
  assert.equal(form(h).props.refreshing, false)
  await h.advance(10000); assert.equal(find(h, catalogUrl).length, 1)
  form(h).props.onRefresh(); assert.equal(find(h, `${catalogUrl}&refresh=true`).length, 1)
  h.unmount()
})

test('transport error during catalog check stops spinner and enables explicit retry', async () => {
  const h = generation()
  find(h, catalogUrl)[0].resolve(loading()); await h.flush(); await h.advance(2000)
  find(h, catalogUrl)[1].reject(new Error('network lost')); await h.flush()
  assert.ok(form(h).props.catalogError)
  assert.equal(form(h).props.refreshing, false)
  await h.advance(10000); assert.equal(find(h, catalogUrl).length, 2)
  h.unmount()
})

test('leaving recipes aborts its catalog and returning reads a fresh snapshot', async () => {
  const h = generation(), catalogRequest = find(h, catalogUrl)[0]
  h.route('#/data/datasets')
  assert.equal(catalogRequest.init.signal.aborted, true)
  catalogRequest.resolve(ready([{id: 'stale'}]))
  await h.flush(); await h.advance(10000)
  assert.equal(find(h, catalogUrl).length, 1)
  h.route('#/data/recipes'); assert.equal(find(h, catalogUrl).length, 2)
  assert.equal(form(h).props.recipes.length, 0)
  h.unmount()
})

test('created jobs navigate to an exact record without rescanning recipe catalog', async () => {
  const h = generation()
  find(h, catalogUrl)[0].resolve(ready()); await h.flush()
  form(h).props.onCreated({id: 'new-job', status: 'queued'}); await h.flush()
  assert.equal(h.hash, '#/data/jobs?job_id=new-job')
  assert.equal(find(h, catalogUrl).length, 1)
  assert.equal(find(h, '/generations').length, 0)
  assert.equal(find(h, '/generations/new-job').length, 1)
  h.unmount()
})

test('routes and import do not mount polling forms or lists', () => {
  for (const view of ['routes', 'import', 'model', 'batches']) {
    const h = harness('GenerationCenter.tsx', {view: 'generations', routeHash: `#/data/${view}`, refreshToken: 0, showNotice(){}})
    assert.equal(h.requests.length, 0, view)
    assert.equal(form(h), undefined)
    h.unmount()
  }
})

test('an exact dataset route renders only that dataset and never selects a replacement', () => {
  const h = harness('GenerationCenter.tsx', {view: 'datasets', routeHash: '#/data/datasets?dataset_id=fixed-old', refreshToken: 0, showNotice(){}})
  assert.equal(h.requests.length, 0)
  const detail = nodes(h.tree).find(node => node?.type?.name === 'DatasetDetail')
  assert.equal(detail.props.id, 'fixed-old')
  h.unmount()
})

test('slow overview is serial and commits before scheduling its next poll', async () => {
  const h = harness('usePolledResource.ts', {}, {intervalMs: 5000})
  await h.advance(20000)
  assert.equal(h.requests.length, 1)
  h.requests[0].resolve({revision: 1}); await h.flush()
  assert.equal(h.tree.data.revision, 1); assert.equal(h.tree.loading, false)
  await h.advance(4999); assert.equal(h.requests.length, 1)
  await h.advance(1); assert.equal(h.requests.length, 2)
  h.unmount()
})

test('manual refresh during a pending request queues once, rejects stale state and awaits the new result', async () => {
  const h = harness('usePolledResource.ts', {}, {intervalMs: 5000})
  let finished = false
  const refresh = h.tree.refresh().then(() => {finished = true})
  const another = h.tree.refresh()
  assert.equal(h.requests.length, 1)
  h.requests[0].resolve({deletedRow: true}); await h.flush()
  assert.equal(h.requests.length, 2)
  assert.equal(h.tree.data, null); assert.equal(finished, false)
  h.requests[1].resolve({deletedRow: false}); await refresh; await another; await h.flush()
  assert.equal(finished, true); assert.equal(h.tree.data.deletedRow, false)
  h.unmount()
})

test('queued explicit query is not lost when ordinary refresh follows it', async () => {
  const h = harness('usePolledResource.ts', {path: catalogUrl}, {intervalMs: 2000})
  const forced = h.tree.refresh(`${catalogUrl}&refresh=true`)
  const ordinary = h.tree.refresh()
  h.requests[0].resolve(loading()); await h.flush()
  assert.deepEqual(h.requests.map(r => r.url), [catalogUrl, `${catalogUrl}&refresh=true`])
  h.requests[1].resolve(ready()); await forced; await ordinary
  h.unmount()
})

test('unmount aborts and stale success does not schedule another request', async () => {
  const h = harness('usePolledResource.ts', {}, {intervalMs: 5000})
  h.unmount(); assert.equal(h.requests[0].init.signal.aborted, true)
  h.requests[0].resolve({late: true}); await h.flush(); await h.advance(20000)
  assert.equal(h.requests.length, 1); assert.equal(h.timers.size, 0)
})

test('invalid generation deep links never mount a fallback form or restore a different draft', () => {
  const ref = {kind: 'task', resource_id: 'task-a', version_id: 'version-a', content_sha256: 'digest-a'}
  const mismatched = JSON.stringify({benchmark_id: 'custom', task_id: 'task-a', task_name: 'Task', entrypoint: {kind: 'resource_expert', instance_ref: ref}})
  for (const context of ['', '{broken', mismatched]) {
    const h = harness('App.tsx', {routeHash: '#/data/recipes?context=' + encodeURIComponent(context)})
    assert.match(text(h.tree), /上下文无效/)
    assert.ok(nodes(h.tree).some(node => node?.type === 'a' && node.props.href === '#/data/routes'))
    assert.equal(nodes(h.tree).some(node => ['GenerationCenter', 'ResourceCenter', 'DataAssetCenter'].includes(node?.type?.name)), false)
    assert.equal(h.requests.length, 0)
    h.unmount()
  }
})

test('valid generation deep links retain all entrypoint kinds and fixed references', () => {
  const task = {kind: 'task', resource_id: 'task-a', version_id: 'version-a', content_sha256: 'digest-a'}
  const instance = {kind: 'instance', resource_id: 'instance-a', version_id: 'version-b', content_sha256: 'digest-b'}
  for (const [route, component, entrypoint] of [
    ['data/recipes', 'GenerationCenter', {kind: 'recipe', recipe_id: 'recipe-a'}],
    ['data/model', 'GenerationCenter', {kind: 'model_collection', task_ref: task, instance_ref: instance}],
    ['resources/instances', 'ResourceCenter', {kind: 'resource_expert', task_ref: task, instance_ref: instance}],
    ['data/sources', 'DataAssetCenter', {kind: 'official_source', source_id: 'source-a'}],
    ['data/import', 'GenerationCenter', {kind: 'dataset_import'}],
  ]) {
    const target = {benchmark_id: 'custom', task_id: 'task-a', task_name: 'Task', entrypoint}
    const h = harness('App.tsx', {routeHash: '#/' + route + '?context=' + encodeURIComponent(JSON.stringify(target))})
    const center = nodes(h.tree).find(node => node?.type?.name === component)
    assert.ok(center)
    assert.equal(JSON.stringify(center.props.navigation.entrypoint), JSON.stringify(entrypoint))
    assert.doesNotMatch(text(h.tree), /上下文无效/)
    h.unmount()
  }
})

test('generation and datasets pages mount even while overview is unresolved', async () => {
  const h = harness('App.tsx')
  assert.equal(h.requests[0].url, '/overview')
  const navigate = label => h.route({'数据合成': '#/data/routes', '数据集': '#/data/datasets', Benchmark: '#/evaluation/benchmarks'}[label])
  navigate('数据合成'); await h.flush()
  assert.equal(h.requests[0].init.signal.aborted, true)
  assert.doesNotMatch(text(h.tree), /本地执行服务已连接/)
  assert.equal(nodes(h.tree).some(node => node?.props?.className?.startsWith('connection-dot')), false)
  assert.ok(nodes(h.tree).some(node => node?.type?.name === 'GenerationCenter' && node.props.view === 'generations'))
  // A server response can still arrive after transport cancellation. It must
  // neither replace current state nor restart the overview timer.
  h.requests[0].resolve({benchmarks: [], runs: [], summary: {}, system: {}}); await h.flush()
  navigate('数据集'); await h.flush()
  assert.ok(nodes(h.tree).some(node => node?.type?.name === 'GenerationCenter' && node.props.view === 'datasets'))
  await h.advance(15000); assert.equal(h.requests.length, 1)
  navigate('Benchmark'); await h.flush()
  assert.equal(find(h, '/overview').length, 2)
  h.unmount()
})

test('data pages pause a completed overview timer and refresh their own data only', async () => {
  const h = harness('App.tsx')
  h.requests[0].resolve({benchmarks: [], runs: [], summary: {}, system: {cpu_count: 8}})
  await h.flush()
  const navigate = label => h.route({'数据合成': '#/data/routes', '数据集': '#/data/datasets', Benchmark: '#/evaluation/benchmarks'}[label])
  navigate('数据合成'); await h.flush()
  const center = () => nodes(h.tree).find(node => node?.type?.name === 'GenerationCenter')
  const before = center().props.refreshToken
  nodes(h.tree).find(node => node?.type === 'button' && node.props.className?.includes('refresh-button')).props.onClick()
  await h.flush()
  assert.equal(center().props.refreshToken, before + 1)
  await h.advance(60000); assert.equal(find(h, '/overview').length, 1)
  navigate('数据集'); await h.flush()
  await h.advance(60000); assert.equal(find(h, '/overview').length, 1)
  navigate('Benchmark'); await h.flush()
  assert.equal(find(h, '/overview').length, 2)
  h.requests[1].resolve({benchmarks: [], runs: [], summary: {}, system: {cpu_count: 8}})
  await h.flush(); await h.advance(5000)
  assert.equal(find(h, '/overview').length, 3)
  h.unmount()
})

test('an overview error does not replace independent data-page error handling', async () => {
  const h = harness('App.tsx')
  h.requests[0].reject(new Error('Overview probe failed')); await h.flush()
  assert.ok(nodes(h.tree).some(node => node?.props?.role === 'alert'))
  h.route('#/data/routes')
  await h.flush()
  assert.equal(nodes(h.tree).some(node => node?.props?.role === 'alert'), false)
  assert.doesNotMatch(text(h.tree), /本地服务连接异常/)
  assert.match(text(h.tree), /本地工作空间/)
  assert.ok(nodes(h.tree).some(node => node?.type?.name === 'GenerationCenter'))
  h.unmount()
})

test('a queued refresh cannot replace optimistic data with an older inflight response', async () => {
  const h = harness('usePolledResource.ts', {}, {intervalMs: 5000})
  h.tree.setData({rows: []})
  const refreshed = h.tree.refresh()
  h.requests[0].resolve({rows: ['deleted']}); await h.flush()
  assert.deepEqual(h.tree.data.rows, [])
  h.requests[1].resolve({rows: []}); await refreshed
  h.unmount()
})

for (const transition of ['unmount', 'disable', 'path-change']) {
  test(`queued refresh promise settles on ${transition}, even if old transport ignores abort`, async () => {
    const h = harness('usePolledResource.ts', {}, {intervalMs: 5000})
    let finished = false
    h.tree.refresh().then(() => {finished = true})
    if (transition === 'unmount') h.unmount()
    else if (transition === 'disable') h.update({options: {enabled: false}})
    else h.update({path: '/other-resource'})
    await h.flush()
    assert.equal(finished, true)
    assert.equal(h.requests[0].init.signal.aborted, true)
    h.requests[0].resolve({old: true}); await h.flush()
    if (transition !== 'unmount') assert.equal(h.tree.data, null)
    h.unmount()
  })
}

test('refresh already promoted from queue also settles if unmounted during its request', async () => {
  const h = harness('usePolledResource.ts', {}, {intervalMs: 5000})
  let finished = false
  h.tree.refresh().then(() => {finished = true})
  h.requests[0].resolve({old: true}); await h.flush()
  assert.equal(h.requests.length, 2); assert.equal(finished, false)
  h.unmount(); await h.flush()
  assert.equal(finished, true); assert.equal(h.requests[1].init.signal.aborted, true)
})

test('an active explicit refresh waits with its replacement until new data is visible', async () => {
  const h = harness('usePolledResource.ts', {}, {intervalMs: 5000})
  h.requests[0].resolve({version: 0}); await h.flush()
  let firstDone = false, secondDone = false
  const first = h.tree.refresh().then(() => {firstDone = true})
  const second = h.tree.refresh().then(() => {secondDone = true})
  h.requests[1].resolve({version: 1}); await h.flush()
  assert.equal(h.requests.length, 3)
  assert.equal(h.tree.data.version, 0)
  assert.equal(h.tree.refreshing, true)
  assert.equal(firstDone, false); assert.equal(secondDone, false)
  h.requests[2].resolve({version: 2}); await first; await second; await h.flush()
  assert.equal(h.tree.data.version, 2); assert.equal(h.tree.refreshing, false)
  assert.equal(firstDone, true); assert.equal(secondDone, true)
  h.unmount()
})

test('waiters follow multiple superseded queue generations and finish on the final error', async () => {
  const h = harness('usePolledResource.ts', {}, {intervalMs: 5000})
  h.requests[0].resolve({version: 0}); await h.flush()
  const completed = []
  const first = h.tree.refresh().then(() => completed.push('first'))
  const second = h.tree.refresh().then(() => completed.push('second'))
  h.requests[1].resolve({version: 1}); await h.flush()
  const third = h.tree.refresh().then(() => completed.push('third'))
  h.requests[2].resolve({version: 2}); await h.flush()
  assert.equal(h.requests.length, 4)
  assert.deepEqual(completed, [])
  assert.equal(h.tree.data.version, 0); assert.equal(h.tree.refreshing, true)
  h.requests[3].reject(new Error('final refresh failed'))
  await first; await second; await third; await h.flush()
  assert.deepEqual(completed, ['first', 'second', 'third'])
  assert.ok(h.tree.error); assert.equal(h.tree.refreshing, false)
  assert.equal(h.tree.data.version, 0)
  h.unmount()
})

test('unchecked runtime display offers a deliberate check without claiming missing installation', () => {
  let checked = 0
  const h = harness('RuntimeInspectionNotice.tsx', {status: {state: 'unchecked', checked_at: null}, busy: false, onCheck: () => checked++})
  assert.match(text(h.tree), /运行环境尚未检查/)
  assert.match(text(h.tree), /未知不代表未安装/)
  const button = nodes(h.tree).find(node => node?.type === 'button')
  assert.equal(button.props.disabled, false); assert.equal(checked, 0)
  button.props.onClick(); assert.equal(checked, 1)
  h.update({busy: true}); assert.equal(nodes(h.tree).find(node => node?.type === 'button').props.disabled, true)
  h.unmount()
})

test('a failed runtime recheck displays the last checked time and stale scope', () => {
  const h = harness('RuntimeInspectionNotice.tsx', {status: {state: 'error', checked_at: '2026-10-26T10:20:30Z', stale: true, error: 'renderer failed'}, busy: false, onCheck() {}})
  assert.match(text(h.tree), /环境检查未完成/)
  assert.match(text(h.tree), /renderer failed/)
  assert.match(text(h.tree), /2026/)
  assert.match(text(h.tree), /展示保留结果/)
  assert.match(text(h.tree), /提交运行时仍会校验/)
  h.unmount()
})

test('ordinary overview polling stays display-only; explicit environment check refreshes the snapshot', async () => {
  const h = harness('App.tsx', {routeHash: '#/system/environment'})
  const overview = {benchmarks: [], runs: [], summary: {}, system: {cpu_count: 8, runtime_inspection: {state: 'unchecked', checked_at: null}}}
  h.requests[0].resolve(overview); await h.flush(); await h.advance(5000)
  assert.deepEqual(h.requests.map(r => r.url), ['/overview', '/overview'])
  h.requests[1].resolve(overview); await h.flush()
  const notice = () => nodes(h.tree).find(node => node?.type?.name === 'RuntimeInspectionNotice')
  assert.equal(notice().props.status.state, 'unchecked')
  notice().props.onCheck(); await h.flush()
  assert.equal(notice().props.busy, true)
  assert.equal(find(h, '/system?refresh=true').length, 1)
  find(h, '/system?refresh=true')[0].resolve({runtime_inspection: {state: 'checked'}})
  await h.flush(); assert.equal(find(h, '/overview').length, 3)
  find(h, '/overview')[2].resolve({...overview, system: {...overview.system, runtime_inspection: {state: 'checked', checked_at: '2026-10-26T10:20:30Z'}}})
  await h.flush()
  assert.equal(notice().props.status.state, 'checked'); assert.equal(notice().props.busy, false)
  assert.match(text(h.tree), /运行环境检查已完成/)
  h.unmount()
})

test('model compatibility rereads a completed environment check without another deep refresh', async () => {
  const benchmark = {id: 'libero', name: 'LIBERO', backends: [], tasks: [{id: 'task', name: 'Task', suite: 'libero_10'}], runtime_inspection: {state: 'unchecked', checked_at: null}}
  const h = harness('ModelCenter.tsx', {model: {id: 'registered'}, benchmarks: [benchmark], refreshToken: 0, showNotice() {}, onSelectRun() {}}, undefined, 'EvaluationWorkbench')
  assert.equal(h.requests.length, 1)
  h.requests[0].resolve({items: [{task_id: 'task', level: 'DIRECT', readiness: 'NEEDS_PROBE', runnable: false}]}); await h.flush()
  h.update({benchmarks: [{...benchmark, runtime_inspection: {state: 'checked', checked_at: '2026-10-26T10:20:30Z'}}]})
  assert.equal(h.requests.length, 2)
  assert.equal(h.requests[1].url, h.requests[0].url)
  assert.doesNotMatch(h.requests[1].url, /refresh=true/)
  h.requests[1].resolve({items: [{task_id: 'task', level: 'DIRECT', readiness: 'READY', runnable: true}]}); await h.flush()
  const launch = nodes(h.tree).find(node => node?.type === 'button' && text(node).includes('启动模型评测'))
  assert.ok(launch); assert.equal(launch.props.disabled, false)
  h.unmount()
})

test('cold benchmark cards keep version and ready-task counts unknown, including a failed first check', () => {
  for (const id of ['robocasa', 'libero', 'robotwin', 'simpler', 'maniskill']) {
    for (const state of ['unchecked', 'error']) {
      const benchmark = {id, name: id, version: '未安装', tasks: [{id: 'task', available: false}], backends: [{id: 'engine', name: 'Engine', available: false}], runtime_inspection: {state, checked_at: null}}
      const h = harness('App.tsx', {benchmark, onSelect() {}}, undefined, 'BenchmarkCard')
      assert.match(text(h.tree).replace(/\s+/g, ' '), /版本待检查/)
      assert.match(text(h.tree).replace(/\s+/g, ' '), /尚未检查/)
      assert.match(text(h.tree).replace(/\s+/g, ' '), /— \/ 1/)
      assert.doesNotMatch(text(h.tree).replace(/\s+/g, ' '), /未安装|待配置|0 \/ 1/)
      assert.equal(h.requests.length, 0)
      h.unmount()
    }
  }
})

test('checked and retained benchmark cards preserve actual version and availability results', () => {
  const benchmark = {id: 'libero', name: 'LIBERO', version: '1.0.0', tasks: [{id: 'task', available: true}], backends: [{id: 'engine', name: 'Engine', available: true}]}
  for (const runtime_inspection of [undefined, {state: 'checked', checked_at: '2026-10-26T10:20:30Z'}, {state: 'error', checked_at: '2026-10-26T10:20:30Z', stale: true}]) {
    const h = harness('App.tsx', {benchmark: {...benchmark, runtime_inspection}, onSelect() {}}, undefined, 'BenchmarkCard')
    assert.match(text(h.tree).replace(/\s+/g, ' '), /1\.0\.0/)
    assert.match(text(h.tree).replace(/\s+/g, ' '), /1 \/ 1/)
    assert.match(text(h.tree).replace(/\s+/g, ' '), /上次检查可运行/)
    assert.doesNotMatch(text(h.tree).replace(/\s+/g, ' '), /版本待检查|尚未检查/)
    h.update({benchmark: {...benchmark, runtime_inspection, version: '未安装', backends: [{id: 'engine', name: 'Engine', available: false}]}})
    assert.match(text(h.tree).replace(/\s+/g, ' '), /未安装/)
    assert.match(text(h.tree).replace(/\s+/g, ' '), /0 \/ 1/)
    assert.match(text(h.tree).replace(/\s+/g, ' '), /待配置/)
    h.unmount()
  }
})

test('unchecked task and backend choices explain the check requirement without relaxing launch gates', () => {
  const benchmark = {id: 'libero', name: 'LIBERO', tasks: [{id: 'task', name: 'Task', available: false}], backends: [{id: 'mujoco', name: 'MuJoCo', available: false}], policies: [{id: 'zero', name: 'Zero'}], runtime_inspection: {state: 'unchecked', checked_at: null}}
  const h = harness('App.tsx', {benchmarks: [benchmark], selected: 'libero', setSelected() {}, onCreated() {}, onBatchCreated() {}, showNotice() {}, disabled: false}, undefined, 'CreateRunPanel')
  const launches = () => nodes(h.tree).filter(node => node?.type === 'button' && node.props.type === 'submit')
  assert.equal(launches().length, 2)
  assert.ok(launches().every(button => button.props.disabled))
  assert.match(text(h.tree).replace(/\s+/g, ' '), /Task · 尚未检查/)
  assert.match(text(h.tree).replace(/\s+/g, ' '), /MuJoCo · 尚未检查/)
  assert.match(text(h.tree).replace(/\s+/g, ' '), /所选范围尚未检查/)
  assert.doesNotMatch(text(h.tree).replace(/\s+/g, ' '), /待配置|未就绪|未准备完成/)
  h.update({benchmarks: [{...benchmark, runtime_inspection: {state: 'error', checked_at: null}}]})
  assert.match(text(h.tree).replace(/\s+/g, ' '), /所选范围尚未检查/)
  assert.ok(launches().every(button => button.props.disabled))
  const runtime_inspection = {state: 'checked', checked_at: '2026-10-26T10:20:30Z'}
  h.update({benchmarks: [{...benchmark, runtime_inspection}]})
  assert.match(text(h.tree).replace(/\s+/g, ' '), /待配置/)
  assert.match(text(h.tree).replace(/\s+/g, ' '), /1 个任务未就绪/)
  assert.ok(launches().every(button => button.props.disabled))
  h.update({benchmarks: [{...benchmark, runtime_inspection, tasks: [{id: 'task', name: 'Task', available: true}], backends: [{id: 'mujoco', name: 'MuJoCo', available: true}]}]})
  assert.ok(launches().every(button => !button.props.disabled))
  assert.equal(h.requests.length, 0)
  h.unmount()
})

test('unchecked ManiSkill capabilities remain blocked without claiming detected GPU failures', () => {
  const benchmark = {id: 'maniskill', name: 'ManiSkill', tasks: [{id: 'task', name: 'Task', available: false, default_observation_mode: 'rgb'}], backends: [{id: 'sapien', name: 'SAPIEN', available: false, capabilities: {cuda_available: false, render_device_available: false, gpu_physics_available: false}}], policies: [{id: 'zero', name: 'Zero'}], runtime_inspection: {state: 'unchecked', checked_at: null}}
  const h = harness('App.tsx', {benchmarks: [benchmark], selected: 'maniskill', setSelected() {}, onCreated() {}, onBatchCreated() {}, showNotice() {}, disabled: false}, undefined, 'CreateRunPanel')
  assert.match(text(h.tree).replace(/\s+/g, ' '), /PhysX CUDA · 尚未检查/)
  assert.doesNotMatch(text(h.tree).replace(/\s+/g, ' '), /未就绪|渲染设备不可用|此视觉观测需要/)
  const cuda = nodes(h.tree).find(node => node?.type === 'option' && node.props.value === 'physx_cuda')
  assert.equal(cuda.props.disabled, true)
  assert.ok(nodes(h.tree).filter(node => node?.type === 'button' && node.props.type === 'submit').every(button => button.props.disabled))
  h.update({benchmarks: [{...benchmark, runtime_inspection: {state: 'checked', checked_at: '2026-10-26T10:20:30Z'}}]})
  assert.match(text(h.tree).replace(/\s+/g, ' '), /PhysX CUDA · 未就绪/)
  assert.match(text(h.tree).replace(/\s+/g, ' '), /此视觉观测需要/)
  assert.equal(h.requests.length, 0)
  h.unmount()
})
