// Run: node --test apps/web/tests/polling.test.cjs
// Actual TSX/hooks run in memory with deterministic React hooks, API promises and
// timers. This exercises lifecycle and rendered element trees, not a browser DOM.
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const ts = require('../node_modules/typescript')
const {sourceFile, sourceSpecifier} = require('./source-files.cjs')
const tick = () => new Promise(resolve => setImmediate(resolve))

// Child components these tests render shallowly, as named placeholders. Any other
// unmapped import fails instead of silently becoming an empty component.
const SHALLOW = new Set([
  'BenchmarkResourceBrowser', 'BenchmarkPreview', 'BenchmarkReferencePanel', 'BenchmarkAssetPicker',
  'AccessGate', 'BenchmarkContext', 'CaptureCenter', 'DataAssetCenter', 'DataImportPanel',
  'DatasetDetail', 'DatasetOperations', 'ExecutionCapacityPanel', 'ExternalModelRegistry', 'GenerationBatchWorkbench',
  'GenerationCapabilitiesPanel', 'GenerationCenter', 'GenerationTasksPanel', 'ModelCenter',
  'ModelVersionCatalog', 'NativeCheckpointPanel', 'NativeEvaluationsPanel', 'NativeModelBindings',
  'NativeValidationWorkbench', 'OfficialAcquisitionPanel', 'Pagination', 'PretrainedInstallPanel',
  'ProtocolComparisonPanel', 'ProtocolPlanEditor', 'ProtocolPlansPanel', 'PublishedDatasetLinker',
  'ResourceCenter', 'RolloutStatus', 'RoboCasaObservations', 'RunMedia', 'RuntimeInspectionNotice',
])

function harness(entry, initialProps = {}, hookOptions, componentName) {
  // Exercise extracted components directly; never replace their behavior with a stub.
  if (entry === 'App.tsx' && componentName) entry = `${componentName}.tsx`
  const slots = [], modules = new Map(), requests = [], timers = new Map(), events = []
  let cursor = 0, dirty = true, mounted = true, props = initialProps, tree, now = 0, timerId = 0
  let effects = []
  const same = (a, b) => a && b && a.length === b.length && a.every((v, i) => Object.is(v, b[i]))
  const React = {
    createContext(value) { return {defaultValue: value, Provider: 'ContextProvider'} },
    useContext(context) { return context.defaultValue },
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
    // import() is made synchronous below, so a lazy section is its placeholder at once.
    lazy(factory) { let component; factory().then(module => { component = module.default }); return component },
    Suspense: function Suspense() { return null },
    useSyncExternalStore(subscribe, snapshot) { React.useEffect(() => subscribe(() => {dirty = true}), [subscribe]); return snapshot() },
    useCallback(fn, deps) { return React.useMemo(() => fn, deps) },
    // Stable identity that always calls the latest render's callback, as in React.
    useEffectEvent(fn) {
      const index = cursor++
      if (!slots[index]) { const slot = {fn}; slot.value = (...args) => slot.fn(...args); slots[index] = slot }
      slots[index].fn = fn
      return slots[index].value
    },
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
  let hash = initialProps.routeHash ?? (entry === 'GenerationCenter.tsx' ? `#/data/${initialProps.view === 'datasets' ? 'datasets' : 'recipes'}` : '#/overview/home')
  let documentPath = initialProps.documentPath ?? '/'
  const reloads = []
  const window = {
    scrollTo() {},
    sessionStorage: initialProps.testStorage,
    location: {
      get hash() { return hash },
      set hash(value) { hash = value; window.dispatchEvent({type: 'hashchange'}) },
      reload() { reloads.push(documentPath + hash) },
    },
    history: {replaceState(_state, _unused, value) {
      if (value.startsWith('#')) hash = value
      else { documentPath = value; hash = '' }
    }},
    addEventListener(name, fn) {if (!listeners.has(name)) listeners.set(name, new Set()); listeners.get(name).add(fn)},
    removeEventListener(name, fn) {listeners.get(name)?.delete(fn)},
    dispatchEvent(event) {events.push(event.type); listeners.get(event.type)?.forEach(fn => fn(event))},
    setTimeout(fn, ms) { const id = ++timerId; timers.set(id, {fn, at: now + ms}); return id },
    clearTimeout(id) { timers.delete(id) },
    setInterval() { throw new Error('Unexpected interval in tested lifecycle') },
    clearInterval() {},
  }
  // Intervals never fire here; a test that mounts one (run detail polling) opts in explicitly.
  if (initialProps.inertIntervals) window.setInterval = () => ++timerId
  const stub = name => ({default: {[name]: () => null}[name]})
  // Default and named exports of a shallow module are placeholders named after the export.
  const shallow = name => new Proxy({}, {get: (_, key) => stub(key === 'default' ? name : String(key)).default})
  function load(name) {
    if (modules.has(name)) return modules.get(name)
    const module = {exports: {}}
    modules.set(name, module.exports)
    const context = {
      CustomEvent: class { constructor(type, options) {this.type=type; this.detail=options.detail} },
      sessionStorage: initialProps.testStorage,
      crypto: require('node:crypto').webcrypto,
      module, exports: module.exports, AbortController, URLSearchParams, Error, console, window, __APP_VERSION__: 'test', Event: class {constructor(type) {this.type = type}},
      performance: {timeOrigin: 1_800_000_000_000, now: () => now},
      setTimeout: window.setTimeout, clearTimeout: window.clearTimeout,
      document: {getElementById() {return null}},
      require(dependency) {
        dependency = sourceSpecifier(name, dependency)
        if (dependency === 'react') return React
        if (dependency === 'react/jsx-runtime') return {jsx: (type, props) => ({type, props}), jsxs: (type, props) => ({type, props}), Fragment: 'fragment'}
        if (dependency === './warmup-session') return load('warmup-session.ts')
        if (dependency === './EvaluationWarmup') return load('EvaluationWarmup.tsx')
        if (dependency === './DeleteEvaluationDialog') return load('DeleteEvaluationDialog.tsx')
        if (dependency === './protocol-comparison-state') return load('protocol-comparison-state.ts')
        if (dependency === './ComparisonTasks') return load('ComparisonTasks.tsx')
        if (dependency === './pending-capture') return load('pending-capture.ts')
        if (dependency === './protocol-plan-status') return load('protocol-plan-status.ts')
        if (dependency === './generation-catalog') return load('generation-catalog.ts')
        if (dependency === './plan-check') return load('plan-check.ts')
        if (dependency === './source-datasets') return load('source-datasets.ts')
        if (dependency === './InvalidDatasetNotice') return load('InvalidDatasetNotice.tsx')
        if (name === 'ExecutionCapacityPanel.tsx' && dependency === './api') return {fetchApi:api}
        if (dependency === './executionCapacityConfig') return load('executionCapacityConfig.ts')
        if (dependency === './api') return {...load('api.ts'), api}
        if (dependency === './workspace-navigation') return load('workspace-navigation.ts')
        if (dependency === './CheckpointPanel') return load('CheckpointPanel.tsx')
        if (dependency === './display') return load('display.ts')
        if (dependency === './data-asset-browser') return load('data-asset-browser.ts')
        if (dependency === './data-workspace-state') return load('data-workspace-state.tsx')
        if (dependency === './usePolledResource') return load('usePolledResource.ts')
        if (['RunHistory', 'DeleteRunDialog', 'CreateRunPanel', 'BatchPanel', 'RunTable',
             'RunDetail', 'Results', 'Trajectory', 'SystemPanel', 'run-presentation',
             'EmptyState', 'SearchInput'].includes(dependency.slice(2))) return load(`${dependency.slice(2)}.tsx`)
        if (dependency === 'lucide-react') return new Proxy({}, {get: (_, key) => stub(String(key)).default})
        if (dependency.endsWith('.css')) return {}
        if (SHALLOW.has(dependency.slice(2))) return shallow(dependency.slice(2))
        throw new Error(`Unmapped workbench import ${dependency} from ${name}; map it or add it to SHALLOW`)
      },
    }
    const code = ts.transpileModule(fs.readFileSync(sourceFile(name), 'utf8') + (name === entry && componentName ? `\nexport {${componentName} as TestedComponent}` : ''), {
      fileName: name, compilerOptions: {module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022},
    }).outputText.replace(/Promise\.resolve\(\)\.then\(\(\) => (require\([^()]*\))\)/g, '({then: resolve => resolve($1)})')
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
    guard(callback) { return load('workspace-navigation.ts').registerWorkspaceGuard(callback) },
    emit(type, detail) {window.dispatchEvent({type,detail}); return render()},
    reloads,
    module: load, requests, timers, events, get tree() { return render() }, flush,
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

test('runtime form keeps detected paths as hints and patches only edited overrides', async () => {
  let probes = 0
  const ids = ['libero', 'maniskill']
  const h = harness('SystemPanel.tsx', {
    benchmarks: ids.map(id => ({id, name:id, backends:[{runtime_id:id}]})),
    system: {runtimes:ids.map(id => ({id, python:'/' + id + '/python', source_path:'/' + id + '/source'}))},
    runtimeId:'maniskill', selectRuntime() {}, async refresh() {}, async onProbe() { probes++ }, showNotice() {},
  }, undefined, 'SystemPanel')
  find(h, '/settings')[0].resolve({runtimes:{}})
  await h.flush()
  const input = placeholder => nodes(h.tree).find(n => n?.type === 'input' && n.props.placeholder === placeholder)
  assert.equal(input('/maniskill/source').props.value, '')
  assert.equal(input('/libero/python'), undefined)
  h.update({runtimeId:'libero'})
  input('/libero/python').props.onChange({target:{value:'/local/python3'}})
  const form = nodes(h.tree).find(n => n?.type === 'form')
  form.props.onSubmit({preventDefault(){}})
  const patch = find(h, '/settings')[1]
  assert.equal(patch.init.method, 'PATCH')
  assert.deepEqual(JSON.parse(patch.init.body), {runtimes:{libero:{python:'/local/python3'}}})
  patch.resolve({runtimes:{libero:{python:'/local/python3'}}})
  await h.flush()
  assert.equal(probes, 1)
  const resetPaths = nodes(h.tree).find(n => n?.type === 'button' && text(n).includes('恢复默认路径'))
  resetPaths.props.onClick()
  assert.equal(input('留空使用默认解释器').props.value, '')
  nodes(h.tree).find(n => n?.type === 'form').props.onSubmit({preventDefault(){}})
  assert.deepEqual(JSON.parse(find(h, '/settings')[2].init.body), {runtimes:{libero:{python:''}}})
  h.unmount()
})

test('recipe page reads only its catalog before a source recipe is selected', async () => {
  const h = generation()
  assert.deepEqual(h.requests.map(r => r.url), [catalogUrl])
  assert.equal(form(h).props.checking, true)
  assert.doesNotMatch(text(h.tree), /生成作业|还没有生成作业/)
  h.unmount()
})

test('datasets page delegates refresh to its independent asset browser', async () => {
  const h = harness('App.tsx', {routeHash: '#/data/datasets'})
  const browser = () => nodes(h.tree).find(node => node?.type?.name === 'DataAssetCenter')
  assert.equal(browser().props.mode, 'datasets')
  assert.equal(h.requests.length, 0)
  const before = browser().props.refreshToken
  nodes(h.tree).find(node => node?.type === 'button' && node.props.className?.includes('refresh-button')).props.onClick()
  await h.flush()
  assert.equal(browser().props.refreshToken, before + 1)
  await h.advance(12000)
  assert.equal(h.requests.length, 0)
  h.unmount()
})

test('catalog loading polls until ready then stops without requesting jobs', async () => {
  const h = generation()
  find(h, catalogUrl)[0].resolve(loading())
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

test('explicit catalog refresh waits through an old replica snapshot without restarting the check', async () => {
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
  find(h, catalogUrl)[1].resolve(ready([{id: 'previous'}])); await h.flush()
  assert.equal(form(h).props.recipes[0].id, 'previous')
  assert.equal(form(h).props.checking, true)
  await h.advance(2000)
  const updated = ready([{id: 'new'}])
  updated.catalog_status.checked_at = '2026-10-26T00:00:18Z'
  find(h, catalogUrl)[2].resolve(updated); await h.flush()
  assert.equal(form(h).props.recipes[0].id, 'new')
  assert.equal(form(h).props.checking, false)
  await h.advance(2000)
  assert.equal(find(h, catalogUrl).length, 3)
  assert.equal(find(h, `${catalogUrl}&refresh=true`).length, 1)
  h.unmount()
})

test('explicit catalog refresh requires its receipt and replaces old rows with a completed partial result', async () => {
  const h = generation()
  const old = { ...ready([{ id: 'previous' }]), catalog_revision: 'api-a-1' }
  const poll = `${catalogUrl}&known_revision=api-a-1`
  const force = `${catalogUrl}&refresh=true&known_revision=api-a-1`
  const running = { id: 'requested-refresh', outcome: 'running', completed_at: null }
  const completedAt = '2026-10-26T00:00:10Z'
  find(h, catalogUrl)[0].resolve(old)
  await h.flush()
  form(h).props.onRefresh()
  await h.flush()
  find(h, force)[0].resolve({
    unchanged: true, catalog_revision: old.catalog_revision,
    catalog_status: { ...old.catalog_status, refreshing: true, explicit_refresh: running },
  })
  await h.flush()
  await h.advance(2000)
  find(h, poll)[0].resolve({
    ...ready([{ id: 'other-replica' }]), catalog_revision: 'api-b-2',
    catalog_status: { ...old.catalog_status, checked_at: '2026-10-26T00:00:20Z', explicit_refresh: {
      id: 'other-refresh', outcome: 'complete', completed_at: '2026-10-26T00:00:20Z',
    } },
  })
  await h.flush()
  assert.equal(form(h).props.recipes[0].id, 'previous')
  assert.equal(form(h).props.checking, true)
  await h.advance(2000)
  find(h, poll)[1].resolve({
    ...old, catalog_status: { ...old.catalog_status, state: 'error', error: 'previous scan failed',
      refreshing: true, explicit_refresh: running },
  })
  await h.flush()
  assert.equal(form(h).props.catalogError, '')
  assert.equal(form(h).props.checking, true)
  await h.advance(2000)
  const partial = { ...ready([{ id: 'readable' }, { id: 'unreadable', available: false }]), catalog_revision: 'api-a-2' }
  find(h, poll)[2].resolve({
    ...partial, catalog_status: { ...partial.catalog_status, state: 'error', error: 'proof unreadable', checked_at: null,
      explicit_refresh: { ...running, outcome: 'partial', completed_at: completedAt } },
  })
  await h.flush()
  assert.equal(form(h).props.recipes[0].id, 'readable')
  assert.equal(form(h).props.recipes[1].available, false)
  assert.equal(form(h).props.checkedAt, null)
  assert.equal(form(h).props.refreshReceipt.completed_at, completedAt)
  assert.equal(form(h).props.catalogError, 'proof unreadable')
  assert.equal(form(h).props.checking, false)
  await h.advance(6000)
  assert.equal(find(h, poll).length, 3)
  assert.equal(find(h, force).length, 1)
  h.unmount()
})

test('legacy catalog refresh ignores the prior failure while the same replica is still checking', async () => {
  const h = generation()
  const old = { ...ready([{ id: 'previous' }]), catalog_revision: 'legacy' }
  const poll = `${catalogUrl}&known_revision=legacy`
  const force = `${catalogUrl}&refresh=true&known_revision=legacy`
  const failed = { ...old.catalog_status, state: 'error', error: 'old failure' }
  find(h, catalogUrl)[0].resolve({ ...old, catalog_status: failed })
  await h.flush()
  form(h).props.onRefresh()
  await h.flush()
  const pending = { ...old, catalog_status: { ...failed, refreshing: true } }
  find(h, force)[0].resolve(pending)
  await h.flush()
  await h.advance(2000)
  find(h, poll)[0].resolve(pending)
  await h.flush()
  assert.equal(form(h).props.checking, true)
  assert.equal(form(h).props.catalogError, '')
  await h.advance(2000)
  find(h, poll)[1].resolve({ ...old, catalog_status: { ...failed, error: 'new failure' } })
  await h.flush()
  assert.equal(form(h).props.checking, false)
  assert.equal(form(h).props.catalogError, 'new failure')
  h.unmount()
})

test('explicit catalog refresh stops if ordinary reads only find the old replica snapshot', async () => {
  const h = generation()
  const old = ready([{id: 'previous'}])
  find(h, catalogUrl)[0].resolve(old); await h.flush()
  form(h).props.onRefresh(); await h.flush()
  const force = `${catalogUrl}&refresh=true`
  find(h, force)[0].resolve({...old, catalog_status: {...old.catalog_status, refreshing: true}})
  await h.flush()
  for (let read = 1; read <= 12; read += 1) {
    await h.advance(2000)
    find(h, catalogUrl)[read].resolve(old); await h.flush()
  }
  assert.equal(form(h).props.recipes[0].id, 'previous')
  assert.equal(form(h).props.checking, false)
  assert.match(form(h).props.catalogError, /暂未读到刷新结果/)
  await h.advance(6000)
  assert.equal(find(h, catalogUrl).length, 13)
  assert.equal(find(h, force).length, 1)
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
  assert.equal(h.hash, '#/data/tasks?job_id=new-job&kind=generation')
  assert.equal(find(h, catalogUrl).length, 1)
  assert.equal(find(h, '/generations').length, 0)
  assert.equal(find(h, '/generations/new-job').length, 1)
  h.unmount()
})

test('import, model and batch routes do not mount polling forms or lists', () => {
  for (const view of ['import', 'model', 'batches']) {
    const h = harness('GenerationCenter.tsx', {view: 'generations', routeHash: `#/data/${view}`, refreshToken: 0, showNotice(){}})
    assert.equal(h.requests.length, 0, view)
    assert.equal(form(h), undefined)
    h.unmount()
  }
})

test('the old routes link opens the generation wizard with its catalog', () => {
  const h = harness('GenerationCenter.tsx', {view: 'generations', routeHash: '#/data/routes', refreshToken: 0, showNotice(){}})
  assert.ok(form(h))
  assert.equal(find(h, catalogUrl).length, 1)
  h.unmount()
})

test('an exact dataset route keeps its fixed id when delegated to the asset browser', () => {
  const h = harness('App.tsx', {routeHash: '#/data/datasets?dataset_id=fixed-old'})
  assert.equal(h.requests.length, 0)
  const browser = nodes(h.tree).find(node => node?.type?.name === 'DataAssetCenter')
  assert.equal(browser.props.mode, 'datasets')
  assert.equal(h.hash, '#/data/datasets?dataset_id=fixed-old')
  assert.equal(nodes(h.tree).some(node => node?.type?.name === 'GenerationCenter'), false)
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
    assert.ok(nodes(h.tree).some(node => node?.type === 'a' && node.props.href === '#/data/create?method=choose'))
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
    ['data/sources', 'DataAssetCenter', {kind: 'official_source', source_id: 'source-a'}],
    ['data/import', 'DataAssetCenter', {kind: 'dataset_import'}],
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
  assert.ok(nodes(h.tree).some(node => node?.type?.name === 'DataAssetCenter' && node.props.mode === 'datasets'))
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
  assert.match(text(h.tree), /仿真工作台/)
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
  assert.match(text(h.tree), /运行时尚未探测/)
  const button = nodes(h.tree).find(node => node?.type === 'button')
  assert.equal(button.props.disabled, false); assert.equal(checked, 0)
  button.props.onClick(); assert.equal(checked, 1)
  h.update({busy: true}); assert.equal(nodes(h.tree).find(node => node?.type === 'button').props.disabled, true)
  h.unmount()
})

test('execution resources distinguish versioned local snapshots, cluster queues and controller-local budgets', async () => {
  const url = '/api/execution-capacity'
  const local = {schema_version:'local-execution-capacity.v1', execution_backend:'local', status:'ready', accepting:true,
    active:[], waiting:[], cpu_used:0, cpu_slots:6, gpu_min_free_memory_mib:0, gpu_devices:[], cpu_policy:'auto', gpu_policy:'auto'}
  const h = harness('ExecutionCapacityPanel.tsx',{routeHash:'#/system/capacity', benchmarks:[], system:{}, refreshToken:0})
  const reply = async value => { find(h,url).at(-1).resolve({ok:true,json:async () => value}); await h.flush() }
  await reply(local)
  assert.match(text(h.tree),/接收任务/)
  assert.equal(nodes(h.tree).some(n => n?.type?.name === 'CapacityLeases'),false)
  assert.equal(nodes(h.tree).some(n => n?.type?.name === 'SystemPanel'),false)
  await h.advance(5000)
  await reply({...local, waiting:[{id:'wait',scope:'capture',run_id:'queued',mode:'gpu'}]})
  assert.equal(nodes(h.tree).find(n => n?.type?.name === 'CapacityLeases').props.waiting.length,1)
  h.route('#/system/capacity?panel=maintenance&tool=budget')
  assert.equal(nodes(h.tree).find(n => n?.type === 'fieldset').props.disabled,true)
  await h.advance(5000)
  await reply({...local,execution_backend:'kubernetes'})
  assert.match(text(h.tree),/集群队列数据暂不可用/)
  assert.equal(nodes(h.tree).some(n => n?.type?.name === 'SystemPanel'),false)
  await h.advance(5000)
  await reply({schema_version:'cluster-admission.v1',status:'ready',active:[],waiting:[],waiting_count:102,queue_limits:[],pools:[]})
  assert.equal(nodes(h.tree).find(n => n?.type?.name === 'ClusterCapacityView').props.value.waiting_count,102)
  const cluster = {schema_version:'cluster-admission.v1',status:'paused',active:[],waiting:[],waiting_count:1,queue_limits:[],pools:[]}
  await h.advance(5000)
  await reply({...cluster,pause_reason:'STORAGE_ADMISSION_PAUSED'})
  assert.match(text(h.tree),/暂停接单/)
  assert.match(text(h.tree),/存储检查未通过/)
  assert.doesNotMatch(text(h.tree),/接收任务/)
  await h.advance(5000)
  await reply({...cluster,pause_reason:'ADMISSION_PAUSED'})
  assert.doesNotMatch(text(h.tree),/存储检查未通过/)
  await h.advance(5000)
  await reply({...cluster,status:'ready',pause_reason:null})
  assert.match(text(h.tree),/接收任务/)
  assert.doesNotMatch(text(h.tree),/存储检查未通过/)
  assert.equal(nodes(h.tree).some(n => n?.type === 'fieldset' || n?.type?.name === 'SystemPanel'),false)
  assert.ok(h.requests.every(r => r.url === url && r.init.method === 'GET'))
  h.unmount()
})

test('a failed runtime recheck displays the last checked time and stale scope', () => {
  const h = harness('RuntimeInspectionNotice.tsx', {status: {state: 'error', checked_at: '2026-10-26T10:20:30Z', stale: true, error: 'renderer failed'}, busy: false, onCheck() {}})
  assert.match(text(h.tree), /运行时探测未完成/)
  assert.match(text(h.tree), /renderer failed/)
  assert.match(text(h.tree), /2026/)
  assert.match(text(h.tree), /显示保留结果/)
  h.unmount()
})

test('ordinary overview polling stays display-only; explicit environment check refreshes the snapshot', async () => {
  const h = harness('App.tsx', {routeHash: '#/system/environment'})
  const overview = {benchmarks: [], runs: [], summary: {}, system: {cpu_count: 8, runtime_inspection: {state: 'unchecked', checked_at: null}}}
  h.requests[0].resolve(overview); await h.flush(); await h.advance(5000)
  assert.deepEqual(h.requests.map(r => r.url), ['/overview', '/overview'])
  h.requests[1].resolve(overview); await h.flush()
  assert.equal(h.hash, '#/system/capacity?panel=maintenance')
  const capacity = () => nodes(h.tree).find(node => node?.type?.name === 'ExecutionCapacityPanel')
  assert.equal(capacity().props.system.runtime_inspection.state, 'unchecked')
  capacity().props.onProbe(); await h.flush()
  assert.equal(capacity().props.probing, true)
  assert.equal(find(h, '/system?refresh=true').length, 1)
  find(h, '/system?refresh=true')[0].resolve({runtime_inspection: {state: 'checked'}})
  await h.flush(); assert.equal(find(h, '/overview').length, 3)
  find(h, '/overview')[2].resolve({...overview, system: {...overview.system, runtime_inspection: {state: 'checked', checked_at: '2026-10-26T10:20:30Z'}}})
  await h.flush()
  assert.equal(capacity().props.system.runtime_inspection.state, 'checked'); assert.equal(capacity().props.probing, false)
  assert.match(text(h.tree), /运行时探测已完成/)
  h.unmount()
})

test('cluster checks use aggregate progress even when the first catalog row is unconfigured', async () => {
  const h = harness('App.tsx', {routeHash: '#/system/capacity?panel=maintenance'})
  const absent = {state:'error', checked_at:null, error:'本站未配置此基准的运行镜像'}
  const running = {state:'unchecked', checked_at:null, refreshing:true}
  const items = [{id:'robocasa',runtime_inspection:absent,tasks:[],backends:[]},
    {id:'maniskill',runtime_inspection:running,tasks:[],backends:[]}]
  const overview = {benchmarks:items, runs:[], summary:{}, system:{hardware_scope:'controller',runtime_inspection:running}}
  h.requests[0].resolve(overview); await h.flush()
  const capacity = nodes(h.tree).find(node => node?.type?.name === 'ExecutionCapacityPanel')
  capacity.props.onProbe(false,true); await h.flush()
  find(h,'/benchmarks?refresh=true')[0].resolve({items, runtime_inspection:running})
  await h.flush()
  find(h,'/overview')[1].resolve(overview); await h.flush()
  assert.match(text(h.tree),/已提交运行时探测/)
  assert.doesNotMatch(text(h.tree),/本站未配置/)
  h.unmount()
})

test('cluster capacity links to separate per-image results without a local settings editor', async () => {
  const row = (id,state,ready=false) => ({id,name:id,tasks:[{available:ready}],backends:[{available:ready}],runtime_inspection:state})
  const benchmarks = [row('RoboCasa',{error:'本站未配置此基准的运行镜像'}),
    row('LIBERO',{refreshing:true,phase:'QUEUED',task_id:'task-libero'}),
    row('ManiSkill',{checked_at:'2026-12-22T01:00:00Z'},true)]
  const h = harness('ExecutionCapacityPanel.tsx',{routeHash:'#/system/capacity', benchmarks,
    system:{hardware_scope:'controller',runtime_inspection:{refreshing:true}},refreshToken:0})
  const snapshot = {schema_version:'cluster-admission.v1',status:'ready',active:[],waiting:[],waiting_count:0,queue_limits:[],pools:[]}
  find(h,'/api/execution-capacity')[0].resolve({ok:true,json:async()=>snapshot})
  await h.flush()
  const link = nodes(h.tree).find(n=>n?.props?.['aria-controls']==='cluster-inspection')
  assert.match(link.props.href,/panel=maintenance/)
  h.route('#/system/capacity?panel=maintenance')
  assert.match(text(h.tree),/集群运行时检查/)
  assert.match(text(h.tree),/RoboCasa.*本站未配置/)
  assert.match(text(h.tree),/LIBERO.*排队中.*task-libero/)
  assert.match(text(h.tree),/ManiSkill.*就绪/)
  assert.equal(nodes(h.tree).some(n => n?.type?.name === 'SystemPanel'),false)
  assert.equal(h.requests.length,1)
  h.unmount()
})

test('cluster overview keeps controller GPU inventory separate from cluster allocation', async () => {
  const h = harness('App.tsx', {routeHash:'#/overview'})
  h.requests[0].resolve({benchmarks:[],runs:[],summary:{},system:{hardware_scope:'controller',gpus:[],
    runtime_inspection:{state:'checked',checked_at:'2026-12-22T01:00:00Z'}}})
  await h.flush()
  assert.match(text(h.tree),/集群分配/)
  assert.doesNotMatch(text(h.tree),/未检测到 GPU/)
  h.unmount()
})

test('unchecked task and backend choices explain the check requirement without relaxing launch gates', () => {
  const benchmark = {id: 'libero', name: 'LIBERO', tasks: [{id: 'task', name: 'Task', available: false}], backends: [{id: 'mujoco', name: 'MuJoCo', available: false}], policies: [{id: 'zero', name: 'Zero'}], runtime_inspection: {state: 'unchecked', checked_at: null}}
  const h = harness('CreateRunPanel.tsx', {mode:'batch', benchmark, onBatchCreated() {}, showNotice() {}, disabled: false}, undefined, 'CreateRunPanel')
  const launches = () => nodes(h.tree).filter(node => node?.type === 'button' && node.props.type === 'submit')
  assert.equal(launches().length, 1)
  assert.ok(launches()[0].props.disabled)
  assert.match(text(h.tree), /运行时尚未探测/)
  assert.match(text(h.tree), /所选范围尚未检查/)
  h.update({benchmark: {...benchmark, runtime_inspection: {state: 'error', checked_at: null, error: '本站未配置此基准的运行镜像'}}})
  assert.match(text(h.tree), /本站未配置此基准的运行镜像/)
  assert.doesNotMatch(text(h.tree), /运行时尚未探测/)
  assert.ok(launches()[0].props.disabled)
  const runtime_inspection = {state: 'checked', checked_at: '2026-10-26T10:20:30Z'}
  h.update({benchmark: {...benchmark, runtime_inspection}})
  assert.match(text(h.tree), /1 个任务未就绪/)
  assert.ok(launches()[0].props.disabled)
  h.update({benchmark: {...benchmark, runtime_inspection, tasks: [{id: 'task', name: 'Task', available: true}], backends: [{id: 'mujoco', name: 'MuJoCo', available: true}]}})
  assert.ok(!launches()[0].props.disabled)
  assert.equal(h.requests.length, 0)
  h.unmount()
})

test('unchecked ManiSkill capabilities remain blocked without claiming detected GPU failures', async () => {
  const benchmark = {id: 'maniskill', name: 'ManiSkill', tasks: [{id: 'task', name: 'Task', available: false, default_observation_mode: 'rgb'}], backends: [{id: 'sapien', name: 'SAPIEN', available: false, capabilities: {cuda_available: false, render_device_available: false, gpu_physics_available: false}}], policies: [{id: 'zero', name: 'Zero'}], runtime_inspection: {state: 'unchecked', checked_at: null}}
  const h = harness('App.tsx', {benchmark, mode:'single', taskId:'task', onCreated() {}, showNotice() {}, disabled: false}, undefined, 'CreateRunPanel')
  assert.match(text(h.tree).replace(/\s+/g, ' '), /PhysX CUDA\s*（尚未检查）/)
  assert.doesNotMatch(text(h.tree).replace(/\s+/g, ' '), /未就绪|渲染设备不可用|此视觉观测需要/)
  const cuda = nodes(h.tree).find(node => node?.type === 'option' && node.props.value === 'physx_cuda')
  assert.equal(cuda.props.disabled, true)
  assert.ok(nodes(h.tree).filter(node => node?.type === 'button' && node.props.type === 'submit').every(button => button.props.disabled))
  h.update({benchmark: {...benchmark, runtime_inspection: {state: 'checked', checked_at: '2026-10-26T10:20:30Z'}}})
  assert.match(text(h.tree).replace(/\s+/g, ' '), /PhysX CUDA\s*（未就绪）/)
  // The empty backend choice defaults to PhysX CUDA, so its detected failure is reported first.
  assert.match(text(h.tree).replace(/\s+/g, ' '), /CUDA 物理依赖尚未就绪/)
  const device = nodes(h.tree).find(node => node?.type === 'select' && nodes(node).some(option => option?.props?.value === 'physx_cuda'))
  device.props.onChange({target: {value: 'physx_cpu'}}); await h.flush()
  assert.doesNotMatch(text(h.tree).replace(/\s+/g, ' '), /CUDA 物理依赖尚未就绪/)
  assert.match(text(h.tree).replace(/\s+/g, ' '), /此视觉观测需要/)
  assert.ok(nodes(h.tree).filter(node => node?.type === 'button' && node.props.type === 'submit').every(button => button.props.disabled))
  assert.equal(h.requests.length, 0)
  h.unmount()
})

test('diagnostic submissions bind the requested native task or the batch route, including keyboard submit', async () => {
  const benchmark = {id:'libero', name:'LIBERO', tasks:[{id:'one',name:'First'},{id:'two',name:'Second'}],
    backends:[{id:'mujoco',name:'MuJoCo',available:true}], policies:[{id:'zero',name:'Zero'}]}
  const common = {benchmark, showNotice(){}, disabled:false}
  for (const mode of ['single','batch']) {
    const h = harness('CreateRunPanel.tsx', {...common, mode, taskId:'two', onCreated(){}, onBatchCreated(){}}, undefined, 'CreateRunPanel')
    const launch = () => nodes(h.tree).filter(node => node?.type === 'button' && node.props.type === 'submit')
    assert.equal(launch().length, 1)
    assert.equal(launch()[0].props.disabled, false)
    const submit = () => nodes(h.tree).find(node => node?.type === 'form').props.onSubmit({preventDefault(){}})
    if (mode === 'single') {
      h.update({taskId:'missing'})
      assert.ok(launch()[0].props.disabled)
      submit(); assert.equal(h.requests.length, 0)
      h.update({taskId:'two'})
    }
    submit()
    assert.equal(h.requests.length,1)
    const req = h.requests[0]
    assert.equal(req.url, mode === 'single' ? '/runs' : '/batches')
    assert.equal(JSON.parse(req.init.body).task_id, mode === 'single' ? 'two' : undefined)
    assert.ok(req.init.headers['Idempotency-Key'])
    req.resolve({id:'created'}); await h.flush(); h.unmount()
  }
})

test('a saved check opens its own detail, lists failures first and links each task to its logs', async () => {
  const h = harness('BatchPanel.tsx', {batchId:'exact', benchmarks:[{id:'libero',name:'LIBERO'}], refreshToken:0,showNotice(){}}, undefined, 'BatchPanel')
  assert.deepEqual(h.requests.map(r => r.url), ['/batches/exact'])
  const check = {id:'exact', benchmark_id:'libero', suite:'suite', status:'running', planned_tasks:2,
    completed_tasks:0, failed_tasks:1, cancelled_tasks:0, coverage:0, run_ids:['a','b'],
    runs:[{id:'a',task_id:'first',status:'running'},{id:'b',task_id:'broken',status:'failed'}]}
  h.requests[0].resolve(check); await h.flush()
  const links = nodes(h.tree).filter(n => n?.type === 'a')
  assert.deepEqual(links.map(n => n.props.href), [
    '#/runs/history?batch=exact&run=b&tab=logs', '#/runs/history?batch=exact&run=a&tab=logs'])
  nodes(h.tree).find(n => n?.type === 'button' && text(n).includes('停止整套检查')).props.onClick()
  assert.equal(h.requests[1].url,'/batches/exact/cancel')
  assert.equal(h.requests[1].init.method,'POST')
  h.requests[1].resolve({...check,status:'cancelled'}); await h.flush()
  h.requests.at(-1).resolve({...check,status:'cancelled'}); await h.flush()
  assert.ok(!nodes(h.tree).some(n => n?.type === 'button' && text(n).includes('停止整套检查')))
  h.unmount()
})

test('old batch bookmarks enter the unified history with the exact saved check', () => {
  const h = harness('App.tsx', {routeHash:'#/runs/batches?batch=keep-me'})
  assert.equal(h.hash,'#/runs/history?batch=keep-me')
  h.route('#/runs/batches')
  assert.equal(h.hash,'#/runs/history')
  h.unmount()
})

test('RoboCasa history follows live progress, drains terminal events, and releases outstanding reads on navigation', async () => {
  const h = harness('App.tsx', {routeHash:'#/runs/history?run=casa&tab=trajectory'})
  const run = {id:'casa', source_kind:'robocasa_serial_native', benchmark_id:'robocasa', task_id:'task',
    status:'running', episodes:50, completed_episodes:2, native_attempt_path:'/robocasa-serial-executions/e/streams/s/attempts/casa'}
  const runs = () => find(h, '/runs/casa')
  find(h, '/overview')[0].resolve({benchmarks:[], runs:[], system:{}, summary:{}})
  runs()[0].resolve(run)
  find(h, '/runs/casa/logs?cursor=0')[0].resolve({lines:[],cursor:0}); await h.flush()
  const detail = () => nodes(h.tree).find(node => node?.type?.name === 'RunDetail')
  assert.equal(detail().props.entryTab, 'trajectory')
  assert.equal(detail().props.run.completed_episodes, 2)
  await h.advance(2000)
  const cancelled = {...run, status:'cancelled', completed_episodes:3}
  runs()[1].resolve(cancelled)
  find(h, '/runs/casa/logs?cursor=0')[1].resolve({lines:[{message:'stopped'}],cursor:2}); await h.flush()
  assert.equal(detail().props.run.completed_episodes, 3)
  assert.equal(detail().props.logs.at(-1).message, 'stopped')
  await h.advance(2000)
  runs()[2].resolve({...cancelled, cleanup_pending:true})
  find(h, '/runs/casa/logs?cursor=2')[0].resolve({lines:[],cursor:2}); await h.flush()
  await h.advance(2000)
  runs()[3].resolve({...cancelled, cleanup_pending:false})
  find(h, '/runs/casa/logs?cursor=2')[1].resolve({lines:[{message:'原生执行已结束'}],cursor:3}); await h.flush()
  assert.equal(detail().props.logs.at(-1).message, '原生执行已结束')
  for (let i=0;i<3;i++) {
    await h.advance(2000)
    runs()[4+i].resolve(cancelled)
    find(h, '/runs/casa/logs?cursor=3')[i].resolve({lines:[],cursor:3}); await h.flush()
  }
  await h.advance(20000)
  assert.equal(runs().length, 7)
  h.route('#/runs/history?run=other'); await h.flush()
  const other = find(h, '/runs/other')[0]
  h.route('#/overview/home'); await h.flush()
  assert.equal(other.init.signal.aborted, true)
  h.unmount()
})

test('a late cancel response cannot replace the run opened meanwhile', async () => {
  const run = id => ({id, status: 'running', benchmark_id: 'libero', task_id: 't', backend_id: 'cpu', created_at: '2026-11-17T00:00:00Z', episodes: 1, completed_episodes: 0, progress: 0})
  const settle = (url, value) => find(h, url).filter(r => !r.settled).forEach(r => { r.settled = true; r.resolve(value) })
  const h = harness('App.tsx', {routeHash: '#/runs/history?run=a%2Fb', inertIntervals: true})
  settle('/overview', {benchmarks: [], runs: [], system: {}, summary: {}})
  await h.flush()
  settle('/runs/a%2Fb', run('a/b')); settle('/runs/a%2Fb/logs?cursor=0', {lines: [], cursor: 0})
  await h.flush()
  const detail = () => nodes(h.tree).find(node => node?.type?.name === 'RunDetail')
  assert.equal(detail().props.run.id, 'a/b')
  detail().props.onCancel()
  await h.flush()
  const cancel = find(h, '/runs/a%2Fb/cancel')
  assert.equal(cancel.length, 1, 'cancel encodes the run id')
  cancel[0].settled = true; cancel[0].resolve({}); await h.flush()
  settle('/overview', {benchmarks: [], runs: [], system: {}, summary: {}}); await h.flush()
  const late = find(h, '/runs/a%2Fb').filter(r => !r.settled)
  assert.equal(late.length, 1)
  h.route('#/runs/history?run=other'); await h.flush()
  settle('/runs/other', run('other')); settle('/runs/other/logs?cursor=0', {lines: [], cursor: 0})
  await h.flush()
  assert.equal(detail().props.run.id, 'other')
  late[0].settled = true; late[0].resolve(run('a/b')); await h.flush()
  assert.equal(detail().props.run.id, 'other')
  h.unmount()
})
