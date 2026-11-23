const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports: {}}
vm.runInNewContext(source.slice(0, source.indexOf("test('")).replace('const context = {', 'const context = {Error,') + '\nmodule.exports={harness,nodes,text,find};', {require, module: holder, __dirname, setImmediate, AbortController, URLSearchParams, Event, console, Error})
const {harness, nodes, text, find} = holder.exports
const workbench = {type: 'Workbench', props: {}}
const start = () => harness('AccessGate.tsx', {children: workbench})
const shown = h => nodes(h.tree).some(node => node?.type === 'Workbench')
const control = (h, label) => nodes(h.tree).find(node => node?.props?.['aria-label'] === label)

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
  h.unmount()
})

test('any later 401 returns to the login form', async () => {
  const h = start()
  find(h, '/auth/session')[0].resolve({authenticated: true}); await h.flush()
  assert.equal(shown(h), true)
  h.emit('sim-platform:auth-required'); await h.flush()
  assert.equal(shown(h), false)
  assert.ok(control(h, '访问令牌'))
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
