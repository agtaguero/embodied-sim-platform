"""Associate observed native results with the immutable scene's object names."""
import math
import re


class NodeProblem(ValueError):
    def __init__(self, message, *node_ids):
        super().__init__(message)
        self.issues = [{"message": message[:1500], "node_ids": list(dict.fromkeys(node_ids))}]


def compile_problem(error, nodes):
    # MuJoCo specifies the offending named element on a separate diagnostic line.
    match = re.search(r"^Element name '([^']+)'", str(error), re.MULTILINE)
    if match:
        prefix, separator, _ = match[1].partition('/')
        if separator and prefix in nodes:
            return NodeProblem(str(error), prefix)
    return None


def _owner(mj, model, kind, index, nodes):
    if index < 0:
        return None
    name = mj.mj_id2name(model, kind, index) or ''
    prefix, separator, _ = name.partition('/')
    return prefix if separator and prefix in nodes else None


def contact_pairs(mj, model, data, nodes):
    """Keep the deepest measured penetration per pair, including self-contact."""
    pairs = {}
    for index in range(data.ncon):
        contact = data.contact[index]
        distance = float(contact.dist)
        if distance >= 0 or not math.isfinite(distance):
            continue
        owners = [_owner(mj, model, mj.mjtObj.mjOBJ_GEOM, int(index), nodes)
                  for index in (contact.geom1, contact.geom2)]
        if None in owners:
            continue
        pair = tuple(sorted(set(owners)))
        pairs[pair] = min(pairs.get(pair, 0.), distance)
    return [{'node_ids': list(pair), 'distance_m': distance}
            for pair, distance in sorted(pairs.items(), key=lambda item: (item[1], item[0]))[:12]]


def physics_issues(mj, model, data, nodes, warnings, diagnosis):
    owners = set()
    for warning in warnings:
        index, kind = warning['last_info'], warning['type']
        owner = None
        if kind == 'mjWARN_BADCTRL' and 0 <= index < model.nu:
            owner = _owner(mj, model, mj.mjtObj.mjOBJ_ACTUATOR, index, nodes)
        elif kind in {'mjWARN_INERTIA', 'mjWARN_BADQACC', 'mjWARN_BADQVEL'} and 0 <= index < model.nv:
            owner = _owner(mj, model, mj.mjtObj.mjOBJ_JOINT, int(model.dof_jntid[index]), nodes)
        elif kind == 'mjWARN_BADQPOS' and 0 <= index < model.nq:
            joint = int(model.jnt_qposadr.searchsorted(index, side='right')) - 1
            owner = _owner(mj, model, mj.mjtObj.mjOBJ_JOINT, joint, nodes)
        if owner:
            owners.add(owner)
    for joint, start in enumerate(model.jnt_qposadr):
        end = model.jnt_qposadr[joint+1] if joint+1 < model.njnt else model.nq
        v = model.jnt_dofadr[joint]
        vend = model.jnt_dofadr[joint+1] if joint+1 < model.njnt else model.nv
        if any(not math.isfinite(float(x)) for a in (data.qpos[start:end], data.qvel[v:vend], data.qacc[v:vend]) for x in a):
            owner = _owner(mj, model, mj.mjtObj.mjOBJ_JOINT, joint, nodes)
            if owner:
                owners.add(owner)
    return [{'node_ids': sorted(owners), 'message': diagnosis}] if owners else []
