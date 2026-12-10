"""Scalar joint kinematics at the exact configuration used for the geometry export."""


def joint_couplings(mj, model):
    """Active MuJoCo joint equalities prescribe joint1 as a polynomial of joint2."""
    result = {}
    for i in range(model.neq):
        if model.eq_active0[i] and model.eq_type[i] == mj.mjtEq.mjEQ_JOINT:
            result[int(model.eq_obj1id[i])] = (int(model.eq_obj2id[i]), model.eq_data[i, :5].tolist())
    return result


def joint_structure(mj, model, data):
    couplings = joint_couplings(mj, model)
    joints = []
    for i in range(model.njnt):
        kind = model.jnt_type[i]
        if kind not in (int(mj.mjtJoint.mjJNT_HINGE), int(mj.mjtJoint.mjJNT_SLIDE)):
            continue
        name = mj.mj_id2name(model, mj.mjtObj.mjOBJ_JOINT, i)
        if not name:
            continue
        address = int(model.jnt_qposadr[i])
        joint = {'name': name, 'body': int(model.jnt_bodyid[i]),
                 'kind': 'hinge' if kind == mj.mjtJoint.mjJNT_HINGE else 'slide',
                 'axis': data.xaxis[i].tolist(), 'anchor': data.xanchor[i].tolist(),
                 'range': model.jnt_range[i].tolist() if model.jnt_limited[i] else None,
                 'value': float(data.qpos[address]), 'reference': float(model.qpos0[address])}
        if i in couplings:
            driver, coefficients = couplings[i]
            joint['coupling'] = {'driver': mj.mj_id2name(model, mj.mjtObj.mjOBJ_JOINT, driver) if driver >= 0 else None,
                                 'coefficients': coefficients}
        joints.append(joint)
    return {'parents': model.body_parentid.tolist(), 'joints': joints}
