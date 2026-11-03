// Run: node --test apps/web/tests/external-model-drafts.test.cjs
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8')
const moduleHarness = {exports: {}}
const harnessSource = source.slice(0, source.indexOf("test('")).replace("if (dependency === './api')", "if (dependency === './external-models') return load('external-models.ts'); if (dependency === './api')")
vm.runInNewContext(harnessSource + '\nmodule.exports = {harness,nodes,text,find};', {require, module: moduleHarness, __dirname, setImmediate, AbortController, URLSearchParams, Event, console})
const {harness, nodes, text, find} = moduleHarness.exports
const component = (h, name) => nodes(h.tree).find(node => node?.type?.name === name)
const button = (h, label) => nodes(h.tree).find(node => node?.type === 'button' && text(node).includes(label))
const submit = (h, index = 0) => nodes(h.tree).filter(node => node?.type === 'form')[index].props.onSubmit({preventDefault() {}})
const page = (items = []) => ({items, total: items.length, pages: 1, page: 1, page_size: 10})
const algorithm = {id: 'pi05-libero', name: 'π0.5'}
const descriptor = {schema_version: 'external-policy-model.v1', algorithm: algorithm.id, release_id: 'release-1', weights_sha256: 'weight-digest', input_profile: 'libero', output_profile: 'panda', prediction_horizon: 1, execution_horizon: 1, targets: ['libero'], weights_attestation: 'provider_declared'}
const version = {id: 'new-version', family_id: 'family', family_name: 'Team', version: 1, name: 'release-1', archived: false, status: 'UNVERIFIED', descriptor, content_sha256: 'content-digest', deployment_revision: 0, deployment: null, supported_targets: ['libero'], unsupported_targets: []}
const connection = {endpoint: 'http://127.0.0.1:9001', auth: 'POLICY_TOKEN'}

test('hidden external registry retains its unsaved group draft without fetching', async () => {
  const h = harness('ExternalModelRegistry.tsx', {algorithm, refreshToken: 0, active: true, onChanged() {}, onSelect() {}})
  h.requests[0].resolve(page()); await h.flush()
  button(h, '新建版本分组').props.onClick(); await h.flush()
  const input = () => nodes(h.tree).find(node => node?.type === 'input' && node.props.maxLength === 200 && node.props.required)
  input().props.onChange({target: {value: 'Unsaved team group'}}); await h.flush()
  h.update({active: false}); await h.advance(10000)
  assert.equal(h.requests.length, 1)
  assert.equal(input().props.value, 'Unsaved team group')
  h.update({active: true})
  assert.equal(input().props.value, 'Unsaved team group')
  assert.equal(h.requests.length, 2)
  h.unmount()
})

test('saving a fixed version carries the discovered connection without creating a deployment implicitly', async () => {
  let created
  const h = harness('ExternalModelRegistry.tsx', {family: {id: 'family', revision: 3}, algorithm: algorithm.id, onCreated: (...args) => {created = args}, onRefresh() {}}, undefined, 'CreateVersion')
  component(h, 'EndpointFields').props.onEndpoint(` ${connection.endpoint} `)
  component(h, 'EndpointFields').props.onAuth(` ${connection.auth} `)
  await h.flush(); submit(h)
  assert.deepEqual(JSON.parse(h.requests[0].init.body), {endpoint_url: connection.endpoint, auth_env_var: connection.auth})
  h.requests[0].resolve({descriptor, content_sha256: 'content-digest', readiness: 'DECLARED'}); await h.flush()
  submit(h, 1)
  assert.equal(h.requests[1].url, '/model-registry/families/family/versions')
  h.requests[1].resolve(version); await h.flush()
  assert.equal(created[0].id, version.id)
  assert.deepEqual(JSON.parse(JSON.stringify(created[1])), connection)
  assert.equal(h.requests.length, 2, 'saving a version must not silently register or validate a deployment')
  h.unmount()
})

test('discovered connection is attached only to its newly saved version', async () => {
  const family = {id: 'family', name: 'Team', revision: 3, archived: false, description: ''}
  const h = harness('ExternalModelRegistry.tsx', {id: 'family', algorithm: algorithm.id, revision: 0, onChanged() {}, onSelect() {}}, undefined, 'FamilyDetail')
  find(h, '/model-registry/families/family')[0].resolve(family)
  find(h, '/model-registry/versions?family_id=family&algorithm=pi05-libero&page=1&page_size=10')[0].resolve(page([{...version, id: 'older-version'}]))
  await h.flush()
  button(h, '从服务新建版本').props.onClick(); await h.flush()
  component(h, 'CreateVersion').props.onCreated(version, connection); await h.flush()
  assert.equal(component(h, 'VersionDetail').props.id, 'new-version')
  assert.equal(component(h, 'VersionDetail').props.initialConnection.endpoint, connection.endpoint)
  button(h, 'release-1').props.onClick(); await h.flush()
  assert.equal(component(h, 'VersionDetail').props.id, 'older-version')
  assert.equal(component(h, 'VersionDetail').props.initialConnection, undefined)
  h.unmount()
})

test('first deployment is prefilled, retains edits while hidden, and clears the connection only after saving', async () => {
  let cleared = 0
  const h = harness('ExternalModelRegistry.tsx', {id: version.id, revision: 0, initialConnection: connection, onDeploymentSaved() {cleared++}, onChanged() {}, onSelect() {}}, undefined, 'VersionDetail')
  const resolveReads = () => {
    h.requests.filter(request => !request.init.method).forEach(request => request.resolve(request.url.endsWith('/new-version') ? version : page()))
  }
  resolveReads(); await h.flush()
  assert.equal(component(h, 'EndpointFields').props.endpoint, connection.endpoint)
  assert.equal(component(h, 'EndpointFields').props.auth, connection.auth)
  component(h, 'EndpointFields').props.onEndpoint('http://127.0.0.1:9012'); await h.flush()
  button(h, '新增部署修订').props.onClick(); await h.flush()
  assert.equal(component(h, 'EndpointFields'), undefined)
  button(h, '新增部署修订').props.onClick(); await h.flush()
  assert.equal(component(h, 'EndpointFields').props.endpoint, 'http://127.0.0.1:9012')
  h.update({active: false}); const before = h.requests.length
  await h.advance(10000)
  assert.equal(h.requests.length, before)
  h.update({active: true}); resolveReads(); await h.flush()
  submit(h)
  const save = h.requests.find(request => request.init.method === 'POST')
  assert.deepEqual(JSON.parse(save.init.body), {endpoint_url: 'http://127.0.0.1:9012', auth_env_var: connection.auth, expected_revision: 0})
  assert.equal(cleared, 0)
  save.resolve({id: 'deployment-1'}); await h.flush()
  assert.equal(cleared, 1)
  assert.equal(component(h, 'EndpointFields'), undefined)
  h.unmount()
})
