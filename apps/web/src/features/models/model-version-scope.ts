import type { Model } from '../../shared/api'
import { isRobocasaModel, isRobotwinModel } from './external-models'
import { workspaceHref } from '../../shared/workspace-navigation'

type ScopedModel = Pick<Model, 'model_kind' | 'algorithm' | 'execution_profile' | 'io_profile_id'>

export type ModelVersionScope = {
  label: string
  robot: string
  io: string
  description: string
  view: 'libero' | 'robotwin' | 'robocasa'
  benchmarkIds: string[]
}

/** Interface scope describes available adapters, not current execution admission. */
export function modelVersionScope(model: ScopedModel): ModelVersionScope {
  if (isRobotwinModel(model))
    return {
      label: 'RoboTwin 双臂',
      robot: 'ALOHA-AgileX',
      io: '三相机 + 双臂状态 + 指令 → 14 维双臂关节目标',
      description: '通过 RoboTwin 原生双臂工作台绑定固定计划；执行前检查模型资格与任务资源。',
      view: 'robotwin',
      benchmarkIds: ['robotwin'],
    }
  if (isRobocasaModel(model))
    return {
      label: 'RoboCasa 移动机械臂',
      robot: 'PandaOmron',
      io: '三相机 + 16 维状态 + 指令 → 12 维臂、夹爪、底盘及躯干动作',
      description: '通过 RoboCasa 原生工作台绑定固定计划；执行前检查模型资格与任务资源。',
      view: 'robocasa',
      benchmarkIds: ['robocasa'],
    }
  if (model.model_kind === 'external_policy_v2')
    return {
      label: 'LIBERO 外部服务',
      robot: 'Panda',
      io: '真实观测与动作协议 → LIBERO Panda OSC_POSE',
      description: '当前外部服务桥接仅支持 LIBERO Panda。部署 I/O 检查通过不代表任务成功率；其他声明目标尚未开放。',
      view: 'libero',
      benchmarkIds: ['libero'],
    }
  return {
    label: 'LIBERO 检查点',
    robot: 'Panda',
    io: '双相机 + 状态 + 指令 → 7 维单臂动作',
    description: '此检查点针对 LIBERO Panda；选择固定评测方案后检查任务、初态和执行资格。',
    view: 'libero',
    benchmarkIds: ['libero'],
  }
}

/** Keep the exact fixed version when entering its compatible execution workspace. */
export function modelExecutionHref(model: ScopedModel & Pick<Model, 'id'>, benchmarkId?: string): string {
  const scope = modelVersionScope(model)
  const benchmark = benchmarkId || scope.benchmarkIds[0]
  if (!scope.benchmarkIds.includes(benchmark)) throw new Error('此模型版本没有该 Benchmark 的执行入口')
  return workspaceHref('evaluation', scope.view, {
    algorithm: model.algorithm,
    model: model.id,
    ...(scope.view === 'libero' ? { page: 'new' } : {}),
  })
}

export function modelAdmissionLabel(model: Pick<Model, 'model_kind' | 'status'>): string {
  const external = model.model_kind === 'external_policy_v2'
  switch (model.status) {
    case 'READY':
      return external ? '部署 I/O 检查通过' : '前向验证通过'
    case 'VALIDATING':
      return external ? '部署 I/O 检查中' : '前向验证中'
    case 'REJECTED':
      return external ? '部署 I/O 检查未通过' : '前向验证未通过'
    case 'UNVERIFIED':
      return external ? '待部署 I/O 检查' : '待前向验证'
  }
}
