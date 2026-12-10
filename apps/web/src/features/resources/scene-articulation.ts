import * as THREE from 'three'
export type Joint = {
  name: string
  body: number
  kind: 'hinge' | 'slide'
  axis: number[]
  anchor: number[]
  range: [number, number] | null
  value: number
  reference: number
  coupling?: { driver: string | null; coefficients: number[] }
}
export type Rig = { parents: number[]; joints: Joint[] }
export type JointValues = Record<string, number>
export type JointFrame = { axis: THREE.Vector3; anchor: THREE.Vector3 }
export function jointValues(parameters: Record<string, unknown>): JointValues {
  return (parameters.joint_positions || {}) as JointValues
}
export function withJointValues(parameters: Record<string, unknown>, values: JointValues) {
  const next = { ...parameters }
  if (Object.keys(values).length) next.joint_positions = values
  else delete next.joint_positions
  return next
}
export function nodeRig(rig: Rig | undefined, node: string, inverse: THREE.Matrix4): Rig | undefined {
  if (!rig) return
  const prefix = node + '/'
  return {
    parents: rig.parents,
    joints: rig.joints
      .filter((j) => j.name.startsWith(prefix))
      .map((j) => ({
        ...j,
        name: j.name.slice(prefix.length),
        axis: new THREE.Vector3(...j.axis).transformDirection(inverse).toArray(),
        anchor: new THREE.Vector3(...j.anchor).applyMatrix4(inverse).toArray(),
        coupling: j.coupling
          ? {
              ...j.coupling,
              driver: j.coupling.driver?.startsWith(prefix) ? j.coupling.driver.slice(prefix.length) : null,
            }
          : undefined,
      })),
  }
}
export function posedValues(rig: Rig, overrides: JointValues) {
  const values = new Map<string, number>(),
    changed = new Set(Object.keys(overrides))
  for (const j of rig.joints) values.set(j.name, Object.hasOwn(overrides, j.name) ? overrides[j.name] : j.reference)
  const refs = new Map(rig.joints.map((j) => [j.name, j.reference]))
  let pending = rig.joints.filter((j) => j.coupling?.driver)
  while (pending.length) {
    const next: Joint[] = []
    for (const j of pending) {
      const c = j.coupling!,
        driver = c.driver!
      if (!changed.has(driver)) {
        next.push(j)
        continue
      }
      const delta = values.get(driver)! - refs.get(driver)!
      values.set(j.name, j.reference + c.coefficients.reduceRight((v, n) => v * delta + n, 0))
      changed.add(j.name)
    }
    if (next.length === pending.length) break
    pending = next
  }
  return values
}
const restMatrices = new WeakMap<THREE.Object3D, THREE.Matrix4>()
export function poseArticulation(group: THREE.Group, rig: Rig, overrides: JointValues) {
  const values = posedValues(rig, overrides),
    frames = new Map<string, JointFrame>()
  const bodyTransforms: (THREE.Matrix4 | undefined)[] = []
  const byBody = new Map<number, Joint[]>()
  for (const j of rig.joints) {
    const list = byBody.get(j.body)
    if (list) list.push(j)
    else byBody.set(j.body, [j])
  }
  // MuJoCo numbers parents before children and lists same-body joints in transform order.
  for (let body = 0; body < rig.parents.length; body++) {
    let transform = bodyTransforms[rig.parents[body]]
    for (const j of byBody.get(body) || []) {
      const axis = new THREE.Vector3(...j.axis),
        anchor = new THREE.Vector3(...j.anchor)
      const live = { axis: axis.clone(), anchor: anchor.clone() }
      if (transform) {
        live.axis.transformDirection(transform)
        live.anchor.applyMatrix4(transform)
      }
      frames.set(j.name, live)
      const delta = values.get(j.name)! - j.value
      if (delta === 0) continue
      const motion =
        j.kind === 'slide'
          ? new THREE.Matrix4().makeTranslation(axis.multiplyScalar(delta))
          : new THREE.Matrix4()
              .makeTranslation(anchor)
              .multiply(new THREE.Matrix4().makeRotationAxis(axis, delta))
              .multiply(new THREE.Matrix4().makeTranslation(anchor.negate()))
      transform = transform ? transform.clone().multiply(motion) : motion
    }
    bodyTransforms[body] = transform
  }
  group.traverse((object) => {
    if (!object.userData.nativeGeom) return
    let rest = restMatrices.get(object)
    if (!rest) {
      rest = object.matrix.clone()
      restMatrices.set(object, rest)
    }
    const delta = bodyTransforms[object.userData.bodyId]
    if (delta) object.matrix.multiplyMatrices(delta, rest)
    else object.matrix.copy(rest)
    object.matrixWorldNeedsUpdate = true
  })
  return frames
}
