const assert = require('node:assert/strict')
const { test } = require('node:test')
const fs = require('node:fs')
const ts = require('typescript')
const vm = require('node:vm')
const THREE = require('three')
const { sourceFile } = require('./source-files.cjs')

function load(name, imports = {}) {
  const module = { exports: {} }
  const code = ts.transpileModule(fs.readFileSync(sourceFile(name), 'utf8'), {
    fileName: name,
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022 },
  }).outputText
  vm.runInNewContext(
    code,
    {
      module,
      exports: module.exports,
      require: (id) => imports[id] ?? require(id),
      crypto: require('node:crypto').webcrypto,
      TextDecoder,
      Uint8Array,
      DataView,
      URL,
      Error,
      AbortController,
      DOMException,
    },
    { filename: name },
  )
  return module.exports
}
const asset = { kind: 'asset', resource_id: 'asset', version_id: 'v1', content_sha256: 'a'.repeat(64) }
const adaptation = { kind: 'adaptation', resource_id: 'adaptation', version_id: 'v2', content_sha256: 'b'.repeat(64) }
const fixed = load('fixed-asset-model.ts', { './AssetPreview': { disposeObject() {} } })
const refs = load('generation-navigation.ts')
const { capabilityKey } = load('asset-capabilities.ts')
const signal = new AbortController().signal
const data = { format: 'primitive', asset_type: 'object', units: 'm', coordinate_frame: 'right_handed_z_up' }
function reader(record, summary, model) {
  const calls = []
  const draft = load('scene-draft-models.ts', {
    '../../shared/api': {
      api: async (path) => {
        calls.push(path)
        return path.startsWith('/resources/') ? record : summary
      },
    },
    '../generation/generation-navigation': refs,
    './asset-capabilities': { capabilityKey },
    './fixed-asset-model': {
      ...fixed,
      loadPreviewModel: async (source, signal) => {
        calls.push(source)
        return model || fixed.loadPreviewModel(source, signal)
      },
    },
  })
  return { read: draft.readDraftModel, key: draft.draftModelKey, calls }
}
test('declared primitive half extents and goal height match scene composition in metres', async () => {
  for (const [props, expected] of [
    [{ shape: 'box', half_size_m: [0.1, 0.2, 0.3] }, [0.2, 0.4, 0.6]],
    [{ shape: 'sphere', radius_m: 0.12 }, [0.24, 0.24, 0.24]],
    [{ shape: 'plane', dynamic: false }, [4, 4, 0]],
    [{ shape: 'goal_marker', radius_m: 0.2 }, [0.4, 0.4, 0.002]],
  ]) {
    const source = fixed.declaredPrimitive({ ...asset, data: { ...data, declared_properties: props } })
    assert.ok(source)
    const model = await fixed.loadPreviewModel(source, signal)
    const size = new THREE.Box3().setFromObject(model.root).getSize(new THREE.Vector3()).toArray()
    assert.ok(size.every((n, i) => Math.abs(n - expected[i]) < 1e-6))
    model.dispose()
  }
  for (const props of [
    { shape: 'box', half_size_m: [1, -1, 1] },
    { shape: 'plane', dynamic: true },
    { builtin_id: 'unknown' },
  ]) {
    assert.equal(fixed.declaredPrimitive({ ...asset, data: { ...data, declared_properties: props } }), null)
  }
})
test('draft models use exact version and adaptation binding and never substitute another mesh', async () => {
  const stale = { ...asset, content_sha256: 'c'.repeat(64) }
  const original = reader({ ...asset, data }, { resource: stale })
  await assert.rejects(original.read({ asset, adaptation: null }, signal), /固定版本不符/)
  assert.notEqual(original.key({ asset, adaptation: null }), original.key({ asset: stale, adaptation: null }))
  assert.notEqual(original.key({ asset, adaptation: null }), original.key({ asset, adaptation }))
  const selected = reader(
    { ...adaptation, data: { engine: 'mujoco' } },
    { resource: adaptation, source_asset: stale, engine: 'mujoco' },
  )
  const mismatch = await selected.read({ asset, adaptation }, signal)
  assert.equal(mismatch.needsAdaptation, true)
  assert.equal(mismatch.model, undefined)
  assert.ok(selected.calls.every((path) => path.endsWith('/adaptation/versions/v2')))
  const empty = reader(
    { ...adaptation, data: { engine: 'mujoco' } },
    { resource: adaptation, source_asset: asset, engine: 'mujoco', preview: null },
  )
  assert.equal((await empty.read({ asset, adaptation }, signal)).model, undefined)
  assert.equal(empty.calls.length, 2)
})
test('GLB draft preserves its authored origin and converts registered units and up axis once', async () => {
  const root = new THREE.Group()
  root.position.set(20, 30, 40)
  const model = { root, partial: false, dispose() {} }
  const payload = { kind: 'glb', url: '/mesh', resource_sha256: asset.content_sha256 }
  const glb = reader(
    { ...asset, data: { format: 'glb', units: 'cm', coordinate_frame: 'right_handed_y_up' } },
    { resource: asset, preview: payload },
    model,
  )
  const item = await glb.read({ asset, adaptation: null }, signal)
  item.model.root.updateMatrixWorld(true)
  assert.ok(root.getWorldPosition(new THREE.Vector3()).distanceTo(new THREE.Vector3(0.2, -0.4, 0.3)) < 1e-9)
  assert.equal(item.needsAdaptation, true)
  assert.equal(glb.calls.at(-1), payload)
})
test('a mismatched historical geometry digest is rejected before constructing meshes', async () => {
  let parsed = false
  const loader = load('fixed-asset-model.ts', {
    './AssetPreview': {
      readServer: async () => new Response('{"geoms":[]}'),
      nativeObjects: () => {
        parsed = true
      },
      disposeObject() {},
    },
  })
  await assert.rejects(
    loader.loadPreviewModel(
      { kind: 'native', url: '/fixed', sha256: '0'.repeat(64), report_id: 'r', historical: true },
      signal,
    ),
    /摘要/,
  )
  assert.equal(parsed, false)
})

test('joint editing composes parent motion about native anchors and restores an inspected pose exactly', () => {
  const { poseArticulation, nodeRig } = load('scene-articulation.ts')
  const hinge = { name: 'arm/turn', kind: 'hinge', body: 1, axis: [0, 0, 1], anchor: [2, 1, 0], value: 0, reference: 0 }
  const slide = {
    name: 'arm/slide',
    kind: 'slide',
    body: 2,
    axis: [1, 0, 0],
    anchor: [3, 1, 0],
    value: 0.2,
    reference: 0,
  }
  const rig = nodeRig(
    { parents: [0, 0, 1], joints: [hinge, slide] },
    'arm',
    new THREE.Matrix4().makeTranslation(-2, -1, 0),
  )
  const group = new THREE.Group(),
    mesh = new THREE.Object3D()
  mesh.userData = { nativeGeom: true, bodyId: 2 }
  mesh.matrixAutoUpdate = false
  mesh.matrix.makeTranslation(1, 0, 0)
  group.add(mesh)
  const frames = poseArticulation(group, rig, { turn: Math.PI / 2, slide: 0.7 })
  assert.ok(new THREE.Vector3().setFromMatrixPosition(mesh.matrix).distanceTo(new THREE.Vector3(0, 1.5, 0)) < 1e-10)
  assert.ok(frames.get('slide').axis.distanceTo(new THREE.Vector3(0, 1, 0)) < 1e-10)
  poseArticulation(group, rig, { slide: 0.2 })
  assert.deepEqual(mesh.matrix.elements, new THREE.Matrix4().makeTranslation(1, 0, 0).elements)
  poseArticulation(group, rig, {})
  assert.equal(mesh.matrix.elements[12], 0.8)
})

test('scene check links use reported nodes and task creation requires the matching clean checked version', () => {
  const { SceneCheckResults, requestIssue } = load('SceneCheckResults.tsx', {
    '../generation/generation-navigation': refs,
  })
  const { createElement } = require('react')
  const { renderToStaticMarkup } = require('react-dom/server')
  const resource = { ...asset, kind: 'scene', revision: 3 }
  const report = {
    resource,
    status: 'completed',
    engine_load: { status: 'passed' },
    physics: { status: 'passed', completed_steps: 10 },
  }
  const props = { resource, report, canLocate: (id) => id === 'robot', onTask() {}, onLocate() {} }
  const view = (changes) => renderToStaticMarkup(createElement(SceneCheckResults, { ...props, ...changes }))
  const canCreate = (markup) => !/<button[^>]*disabled/.test(markup)
  assert.ok(canCreate(view({})))
  for (const state of [
    { dirty: true },
    { pending: true },
    { report: undefined },
    { report: { ...report, archived: true } },
    { report: { ...report, status: 'queued' } },
    { report: { ...report, resource: { ...resource, content_sha256: 'wrong' } } },
    { report: { ...report, physics: { status: 'failed' } } },
  ]) {
    assert.equal(canCreate(view(state)), false)
  }
  const issue = requestIssue(Object.assign(new Error('输入无效'), { detail: { node_ids: ['robot', 'removed'] } }))
  const failure = view({ rejection: issue })
  assert.match(failure, /检查未能启动/)
  assert.match(failure, /aria-label="定位对象 robot"/)
  assert.doesNotMatch(failure, /aria-label="定位对象 removed"/)
  assert.match(failure, /removed（已移除或替换）/)
  const global = view({ report: { ...report, engine_load: { status: 'failed', diagnosis: 'global error' } } })
  assert.match(global, /global error/)
  assert.doesNotMatch(global, /aria-label="定位对象/)
  const contact = view({
    report: {
      ...report,
      physics: {
        ...report.physics,
        contacts_initial: {
          count: 1,
          min_distance: -0.001,
          pairs: [{ node_ids: ['robot'], distance_m: -0.001 }],
        },
      },
    },
  })
  assert.ok(canCreate(contact))
  assert.match(contact, /查看接触对象/)
})
