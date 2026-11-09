export type ProtocolExecutionView = 'libero' | 'robotwin' | 'robocasa' | 'robodojo' | 'maniskill' | 'simpler'

export type ProtocolInfo = {
  title: string
  benchmark: string
  label: string
  view: ProtocolExecutionView | null
  canCreatePlan: boolean
  modelScope: string
  reason: string
}

const liberoModels = '支持 LIBERO Panda 接口的固定模型版本；模型资格需在执行页核对。'
const protocols: Record<string, Omit<ProtocolInfo, 'canCreatePlan'>> = {
  'libero-benchmark-default.v2': {
    title: 'LIBERO · 原生基准默认 v2', benchmark: 'LIBERO', label: '基准作者默认规则 · 待完整验收', view: 'libero',
    modelScope: 'OFT、GR00T的LIBERO-10专属checkpoint；π0.5已登记五套件，均需当前前向资格。',
    reason: '原始metric每任务20次、最多20并行、初态0–19、128×128相机、5步零动作等待、600评分步。130任务目录共2600例，按套件分别统计；同一策略RNG跨任务连续。官方模型成绩的可比性另行验证。',
  },
  'libero-benchmark-default.v1': {
    title: 'LIBERO · 基准默认协议', benchmark: 'LIBERO', label: '基准作者默认规则', view: 'libero',
    modelScope: liberoModels,
    reason: '按基准作者评测规则，每任务默认依次运行 20 回合（初态 0–19），使用 128×128 原生相机、5 步零动作等待和 600 步上限；完整目录共 2600 回合。执行资格和官方成绩资格分别核对。',
  },
  'libero-full130-reference.v1': {
    title: 'LIBERO · 历史参考协议（自定义）', benchmark: 'LIBERO', label: '历史自定义实验', view: 'libero',
    modelScope: liberoModels,
    reason: '保留旧版参考条件与历史记录，可继续用于自定义实验；不代表已复现官方评测流水线或排行榜成绩。新建基准评测优先使用基准默认协议。',
  },
  'libero-full130-platform-adapter.v2': {
    title: 'LIBERO · 历史平台适配 v2（自定义）', benchmark: 'LIBERO', label: '历史自定义实验', view: 'libero',
    modelScope: liberoModels,
    reason: '保留旧版平台适配条件与历史记录，可继续用于自定义实验；完整目录表示协议覆盖范围，不代表官方排行榜成绩。',
  },
  'robotwin-serial-native.v3': {
    title: 'RoboTwin · 原生串行 v3', benchmark: 'RoboTwin', label: '官方原生流程 · 待完整验收', view: 'robotwin',
    modelScope: 'π0.5 · Aloha-AgileX 双臂专属版本，使用独立 checkpoint 与真实前向资格。',
    reason: '直接运行锁定原生 evaluator。官方参考50任务×100次×两条件，共10000例；自定义次数也改变原生指令生成数量。中断重试从该配置首例开始，不能复用LIBERO单臂模型资格。',
  },
  'robocasa-target50-pretrain.v3': {
    title: 'RoboCasa · 50 任务 / pretrain 原生 v3', benchmark: 'RoboCasa', label: '原生同划分评测', view: 'robocasa',
    modelScope: 'π0.5 · RoboCasa PandaOmron 专属 pretrain checkpoint 与真实前向资格。',
    reason: 'pretrain 使用同划分 checkpoint，在原生工作台检查模型资格与顺序种子流条件。',
  },
  'robocasa-target50-target.v3': {
    title: 'RoboCasa · 50 任务 / target 原生 v3', benchmark: 'RoboCasa', label: '原生迁移测试', view: 'robocasa',
    modelScope: 'π0.5 · RoboCasa PandaOmron 专属 pretrain checkpoint；target 使用该版本做迁移测试。',
    reason: 'target 使用 pretrain checkpoint 做迁移测试；不表示已使用 target 专属训练权重。',
  },
  'maniskill-ppo-readme-example.v1': {
    title: 'ManiSkill · 官方 PPO 调用示例', benchmark: 'ManiSkill', label: '官方示例 · 待原生验收', view: 'maniskill',
    modelScope: '固定 PushCube / Panda / 关节增量 PPO 权重；state 观测，无图像输入。',
    reason: '锁定 v3.0.1 README 的单环境、1000步、seed 1 示例，即20个原生回合。不是通用榜单协议；原生小规模冒烟已有证据，现可核验输入并提交原生执行，完整验收仍待完成。',
  },
  'maniskill-ppo-checkpoints.v1': {
    title: 'ManiSkill · 固定 PPO 权重自定义验证', benchmark: 'ManiSkill', label: '自定义 · 待原生验收', view: 'maniskill',
    modelScope: '11个任务、26组任务/机器人/原生控制模式专属权重，不能互换。',
    reason: '每组20回合，步数按任务原生上限计算，共520回合。这是平台自定义范围，不能作为官方默认或成绩；26组已有单回合开发冒烟，完整验收仍待完成。',
  },
  'simpler-octo-bridge.v1': {
    title: 'Simpler · Octo 1.0 Bridge 原生脚本', benchmark: 'Simpler', label: '官方脚本 · 待原生验收', view: 'simpler',
    modelScope: 'Octo 1.0 small/base 固定权重，仅 WidowX Bridge 四任务，原生第三视角 RGB。',
    reason: '4任务×2权重×3个策略RNG×24个原生episode ID，共576例。RNG只初始化策略，不作为环境reset seed；自定义预算保留从episode 0开始的前缀。可核验当前安装并提交原生调用，模型闭环与完整验收仍待完成。',
  },
}

const historical: Record<string, {title: string; benchmark: string}> = {
  'robocasa-target50-pretrain.v2': {title: 'RoboCasa · 历史逐案例执行 pretrain v2', benchmark: 'RoboCasa'},
  'robocasa-target50-target.v2': {title: 'RoboCasa · 历史逐案例执行 target v2', benchmark: 'RoboCasa'},
  'robotwin-easy-hard.v2': {title: 'RoboTwin · 历史平台候选执行 v2', benchmark: 'RoboTwin'},
  'libero-full130-platform-adapter.v1': {title: 'LIBERO · 平台实验适配协议 v1', benchmark: 'LIBERO'},
  'robotwin-easy-hard.v1': {title: 'RoboTwin · Easy / Hard v1', benchmark: 'RoboTwin'},
  'robocasa-target50-pretrain.v1': {title: 'RoboCasa · pretrain v1', benchmark: 'RoboCasa'},
  'robocasa-target50-target.v1': {title: 'RoboCasa · target v1', benchmark: 'RoboCasa'},
}

/** Exact protocol IDs define navigation capability, never runtime admission. */
export function protocolInfo(id: string): ProtocolInfo {
  if (Object.prototype.hasOwnProperty.call(protocols, id)) return {...protocols[id], canCreatePlan: true}
  if (id === 'robodojo-simulation42.v1') return {
    title: 'RoboDojo · 42 基础任务',
    benchmark: 'RoboDojo', label: '原生验收待完成', view: 'robodojo', canCreatePlan: true,
    modelScope: '固定 Pi05 / arx_x5 / seed 0 检查点；仅匹配机器人、相机与14维双臂关节动作。',
    reason: '保留官方参考范围；当前执行仅支持seed 0子集及减少案例预算。环境、原生闭环和录像仍需验收，不提供官方成绩。',
  }
  if (Object.prototype.hasOwnProperty.call(historical, id)) return {
    ...historical[id], label: '历史协议', view: null, canCreatePlan: false,
    modelScope: '历史协议不提供当前模型执行入口。',
    reason: '保留原协议身份与案例快照；不能自动升级为当前版本或重新执行。',
  }
  return {
    title: id || '未知协议', benchmark: '未识别', label: '未知协议', view: null, canCreatePlan: false,
    modelScope: '尚未确认此协议的模型与执行能力。',
    reason: '此协议版本未列入当前能力范围；仅保留记录，不推断执行入口。',
  }
}

type AvailabilityRecord = {
  deleted?: boolean
  archived: boolean
  binding?: {catalog_status: string; planner_status: string}
  plan: {protocol: {id: string}}
}

export type PlanAvailability = {
  label: string
  reason: string
  /** Permits navigation to qualification checks; does not certify execution. */
  canExecute: boolean
  view: ProtocolExecutionView | null
}

function identityReason(subject: string, status: string | undefined): string {
  if (status === 'current') return ''
  if (status === 'changed') return `${subject}身份已变化，当前身份与保存快照不一致。`
  if (status === 'unavailable') return `${subject}身份不可用，无法核对保存的固定身份。`
  return `${subject}身份状态未知，尚未确认与保存快照一致。`
}

export function planAvailability(record: AvailabilityRecord): PlanAvailability {
  const info = protocolInfo(record.plan.protocol.id)
  if (record.deleted) return {label: '已删除', reason: '此方案已删除，仅保留历史快照，不能再用于创建或启动任务。', canExecute: false, view: null}
  const catalog = record.binding?.catalog_status, planner = record.binding?.planner_status
  const reasons = [
    record.archived ? '此方案已归档；解除归档后仍需重新核对固定身份与执行资格。' : '',
    info.view ? '' : info.reason,
    identityReason('协议目录', catalog),
    identityReason('规划器', planner),
  ].filter(Boolean)
  if (reasons.length) return {
    label: record.archived ? '已归档' : !info.view ? info.label
      : catalog === 'changed' || planner === 'changed' ? '固定身份已变化'
      : catalog === 'unavailable' || planner === 'unavailable' ? '固定身份不可用' : '固定身份待核对',
    reason: reasons.join(' '), canExecute: false, view: null,
  }
  return {
    label: '待检查执行资格',
    reason: '固定协议与规划器身份一致；前往执行页绑定模型并检查当前模型、环境与案例条件。保存方案本身不表示执行资格通过。',
    canExecute: true, view: info.view,
  }
}
