"""Apply explicit node-local joint coordinates to MjData, preserving the compiled reference frame."""
import math

from local_platform.asset_inspection.articulation import joint_couplings


class NodeProblem(ValueError):
    def __init__(self, message, *node_ids):
        super().__init__(message)
        self.node_ids = list(dict.fromkeys(node_ids))


def initial_joint_values(mj, model, nodes):
    assigned = {}
    owners = {}
    coupled = joint_couplings(mj, model)

    def assign(index, value, node_id, name):
        if type(value) not in (float, int) or not math.isfinite(value):
            raise NodeProblem(f'{name} requires a finite joint coordinate', node_id)
        if model.jnt_limited[index]:
            low, high = model.jnt_range[index]
            if not low <= value <= high:
                raise NodeProblem(f'{name} is outside its joint limits [{low:g}, {high:g}]', node_id)
        assigned[index] = float(value)
        owners[index] = node_id

    for node_id, node in nodes.items():
        values = node['parameters'].get('joint_positions', {})
        if not isinstance(values, dict) or len(values) > 256:
            raise NodeProblem('joint_positions must map up to 256 local joint names to coordinates', node_id)
        for name, value in values.items():
            index = mj.mj_name2id(model, mj.mjtObj.mjOBJ_JOINT, node['prefix'] + name)
            if index < 0 or model.jnt_type[index] not in (int(mj.mjtJoint.mjJNT_HINGE), int(mj.mjtJoint.mjJNT_SLIDE)):
                raise NodeProblem(f'{name} is not a scalar joint of the fixed model', node_id)
            if index in coupled:
                raise NodeProblem(f'{name} is controlled by a joint equality', node_id)
            assign(index, value, node_id, name)
    # Propagate only equalities affected by an explicit edit. Existing scenes retain qpos0.
    pending = dict(coupled)
    while assigned and pending:
        ready = [dependent for dependent, (driver, _) in pending.items() if driver in assigned]
        if not ready:
            break
        for dependent in ready:
            driver, coefficients = pending.pop(dependent)
            offset = assigned[driver] - model.qpos0[model.jnt_qposadr[driver]]
            reference = model.qpos0[model.jnt_qposadr[dependent]]
            value = float(reference + sum(c * offset ** k for k, c in enumerate(coefficients)))
            assign(dependent, value, owners[driver], mj.mj_id2name(model, mj.mjtObj.mjOBJ_JOINT, dependent))
    return {int(model.jnt_qposadr[index]): value for index, value in assigned.items()}
