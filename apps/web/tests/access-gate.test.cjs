const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports: {}}
vm.runInNewContext(source.slice(0, source.indexOf("test('")).replace('const context = {', 'const context = {Error,') + '\nmodule.exports={harness,nodes,text,find};', {require, module: holder, __dirname, setImmediate, AbortController, URLSearchParams, Event, console, Error})
const {harness, nodes, text, find} = holder.exports
const workbench = {type: 'Workbench', props: {}}
const start = (props = {}) => harness('AccessGate.tsx', {children: workbench, ...props})
const shown = h => nodes(h.tree).some(node => node?.type === 'Workbench')
const control = (h, label) => nodes(h.tree).find(node => node?.props?.['aria-label'] === label)
const projectSession = {authenticated: true, mode: 'oidc', project: 'team-b'}
const returnRouteKey = 'sim-platform.auth.return-route'
const signIn = h => nodes(h.tree).find(node => node?.type === 'button' && text(node).includes('使用本人账号登录'))
const tabStorage = () => {
  const values = new Map()
  return {getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key)}
}

test('the workbench stays hidden until the session check confirms access', async () => {
  const h = start()
  assert.equal(shown(h), false)
  assert.match(text(h.tree), /正在检查登录状态/)
  find(h, '/auth/session')[0].resolve({authenticated: true})
  await h.flush()
  assert.equal(shown(h), true)
  h.unmount()
})

test('a rejected token keeps the form; the correct token opens the workbench', async () => {
  const h = start()
  find(h, '/auth/session')[0].resolve({authenticated: false})
  await h.flush()
  assert.equal(shown(h), false)
  control(h, '访问令牌').props.onChange({target: {value: 'wrong'}}); await h.flush()
  control(h, '平台登录').props.onSubmit({preventDefault() {}}); await h.flush()
  const first = find(h, '/auth/login')[0]
  assert.equal(first.init.method, 'POST')
  assert.deepEqual(JSON.parse(first.init.body), {token: 'wrong'})
  first.reject(new Error('访问令牌无效')); await h.flush()
  assert.match(text(h.tree), /访问令牌无效/)
  assert.equal(shown(h), false)
  control(h, '访问令牌').props.onChange({target: {value: 'right'}}); await h.flush()
  control(h, '平台登录').props.onSubmit({preventDefault() {}}); await h.flush()
  find(h, '/auth/login')[1].resolve({authenticated: true}); await h.flush()
  assert.equal(shown(h), true)
  assert.equal(control(h, '访问令牌'), undefined)
  assert.equal(h.tree.props.value.authenticated, true)
  assert.equal(find(h, '/auth/session').length, 1)
  h.unmount()
})

test('a login response without session confirmation leaves the local workbench closed', async () => {
  const h = start()
  find(h, '/auth/session')[0].resolve({authenticated: false}); await h.flush()
  control(h, '访问令牌').props.onChange({target: {value: 'placeholder'}}); await h.flush()
  control(h, '平台登录').props.onSubmit({preventDefault() {}}); await h.flush()
  find(h, '/auth/login')[0].resolve({authenticated: false}); await h.flush()
  assert.equal(shown(h), false)
  assert.match(text(h.tree), /未确认登录状态/)
  h.unmount()
})

test('a later 401 in a local-token session returns to the token form', async () => {
  const h = start()
  find(h, '/auth/session')[0].resolve({authenticated: true}); await h.flush()
  assert.equal(shown(h), true)
  h.emit('sim-platform:auth-required'); await h.flush()
  assert.equal(shown(h), false)
  assert.ok(control(h, '访问令牌'))
  assert.equal(signIn(h), undefined)
  h.unmount()
})

test('an expired OIDC session reopens the root login and recovers the route once in the same tab', async () => {
  const testStorage = tabStorage()
  const routeHash = '#/data/create?method=recipe&recipe_id=draft'
  const h = start({testStorage, routeHash, documentPath: '/?from=workbench'})
  find(h, '/auth/session')[0].resolve(projectSession)
  await h.flush()
  h.emit('sim-platform:auth-required')
  assert.equal(shown(h), false)
  assert.equal(control(h, '访问令牌'), undefined)
  assert.equal(testStorage.getItem(returnRouteKey), null)
  control(h, '平台登录').props.onSubmit({preventDefault() {}})
  signIn(h).props.onClick()
  assert.deepEqual(Array.from(h.reloads), ['/'])
  assert.equal(find(h, '/auth/login').length, 0)
  h.unmount()

  const reopened = start({testStorage, routeHash: ''})
  find(reopened, '/auth/session')[0].resolve(projectSession)
  await reopened.flush()
  assert.equal(shown(reopened), true)
  assert.equal(reopened.hash, routeHash)
  assert.equal(testStorage.getItem(returnRouteKey), null)
  reopened.unmount()
})

test('OIDC recovery keeps an explicit route and discards another project or an external address', async () => {
  for (const [project, savedHash, currentHash] of [
    ['team-b', '#/data/create', '#/resources/assets'],
    ['team-other', '#/data/create', ''],
    ['team-b', '//external.example.test/', ''],
  ]) {
    const testStorage = tabStorage()
    testStorage.setItem(returnRouteKey, JSON.stringify({project, hash: savedHash}))
    const h = start({testStorage, routeHash: currentHash})
    find(h, '/auth/session')[0].resolve(projectSession)
    await h.flush()
    assert.equal(shown(h), true)
    assert.equal(h.hash, currentHash)
    assert.equal(testStorage.getItem(returnRouteKey), null)
    h.unmount()
  }
})

test('OIDC login is available when the browser blocks tab storage', async () => {
  const h = start()
  find(h, '/auth/session')[0].resolve({...projectSession, authenticated: false})
  await h.flush()
  assert.equal(shown(h), false)
  assert.equal(control(h, '访问令牌'), undefined)
  signIn(h).props.onClick()
  assert.deepEqual(Array.from(h.reloads), ['/'])
  assert.equal(find(h, '/auth/login').length, 0)
  h.unmount()
})

test('an unreachable service is reported and can be checked again', async () => {
  const h = start()
  find(h, '/auth/session')[0].reject(new Error('connection refused')); await h.flush()
  assert.match(text(h.tree), /无法连接平台服务/)
  nodes(h.tree).find(node => node?.type === 'button' && text(node).includes('重试')).props.onClick(); await h.flush()
  assert.equal(find(h, '/auth/session').length, 2)
  h.unmount()
})

test('a failed logout reports the failure and keeps the session UI until a successful retry', async () => {
  const errors = []
  const h = harness('AccessGate.tsx', {onError: error => errors.push(error)}, undefined, 'LogoutButton')
  control(h, '退出登录').props.onClick(); await h.flush()
  assert.equal(control(h, '退出登录').props.disabled, true)
  find(h, '/auth/logout')[0].reject(new Error('Failed to fetch')); await h.flush()
  assert.match(errors[0], /退出登录失败.*会话仍可能有效.*Failed to fetch/)
  assert.equal(control(h, '退出登录').props.disabled, false)
  assert.equal(h.events.includes('sim-platform:auth-required'), false)
  control(h, '退出登录').props.onClick(); await h.flush()
  find(h, '/auth/logout')[1].resolve({authenticated: false}); await h.flush()
  assert.deepEqual(Array.from(h.events), ['sim-platform:auth-required'])
  h.unmount()
})

test('an invited login exposes only the server-returned project choices to the workbench', async () => {
  const h = start()
  const session = {authenticated: true, mode: 'oidc', project: 'team-b',
    projects: [{id: 'team-b', name: 'Project B', origin: 'https://team-b.example.test'}]}
  find(h, '/auth/session')[0].resolve(session)
  await h.flush()
  assert.equal(shown(h), true)
  assert.equal(h.tree.props.value, session)
  assert.equal(control(h, '访问令牌'), undefined)
  h.unmount()
})


test('a token login after a failed chunk reloads the original document once', async () => {
  const h = start({routeHash:'#/data'})
  find(h, '/auth/session')[0].resolve({authenticated:true}); await h.flush()
  h.emit('sim-platform:auth-required', {reloadAfterLogin:true})
  control(h, '平台登录').props.onSubmit({preventDefault(){}})
  find(h, '/auth/login')[0].resolve({authenticated:true}); await h.flush()
  assert.deepEqual(Array.from(h.reloads), ['/#/data'])
  h.unmount()
})

test('a section-only route survives a project login', async () => {
  const testStorage = tabStorage(), h = start({testStorage, routeHash:'#/data'})
  find(h, '/auth/session')[0].resolve(projectSession); await h.flush()
  h.emit('sim-platform:auth-required'); signIn(h).props.onClick(); h.unmount()
  const restored = start({testStorage, routeHash:''})
  find(restored, '/auth/session')[0].resolve(projectSession); await restored.flush()
  assert.equal(restored.hash, '#/data'); restored.unmount()
})
