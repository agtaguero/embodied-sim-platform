export type ProtocolExecutionView = 'libero' | 'robotwin' | 'robocasa' | 'robodojo' | 'maniskill' | 'simpler'

export type ProtocolInfo = {
  title: string
  benchmark: string
  label: string
  view: ProtocolExecutionView | null
  canCreatePlan: boolean
  modelScope: string
  recordingLabel?: string
  reason: string
}

const protocols: Record<string, Omit<ProtocolInfo, 'canCreatePlan'>> = {
  'libero-vla-default.v1': {
    title: 'LIBERO · 四套件 40×50',
    benchmark: 'LIBERO',
    label: '已确认 VLA 默认协议',
    view: 'libero',
    modelScope: 'OFT、GR00T的LIBERO-10专属checkpoint；π0.5覆盖默认四套件，均需当前前向资格。',
    reason:
      '40任务×50回合，共2000例；初态0–49，256×256相机，10步零位移/夹爪−1预热。Spatial/Object/Goal/Long上限220/280/300/520步，成功即停止。全局/策略seed=7、环境seed=0；每套件独立随机流，套件间可并行，内部串行。完整结果按四套件等权平均。',
  },
  'robotwin-serial-native.v4': {
    title: 'RoboTwin · Easy / Hard v4',
    benchmark: 'RoboTwin',
    label: '官方原生流程',
    view: 'robotwin',
    modelScope: 'π0.5 · Aloha-AgileX 双臂专属版本，使用独立 checkpoint 与真实前向资格。',
    reason:
      '直接运行锁定原生 evaluator。不同任务与档位可并行，各配置内部串行。官方参考50任务×100次×两条件，共10000例；自定义次数也改变原生指令生成数量。中断重试从该配置首例开始，不能复用LIBERO单臂模型资格。',
  },
  'robocasa-pretrain-default.v4': {
    title: 'RoboCasa · pretrain 50×50',
    benchmark: 'RoboCasa',
    label: '原生同划分评测',
    view: 'robocasa',
    modelScope: 'π0.5 · RoboCasa PandaOmron 专属 pretrain checkpoint 与真实前向资格。',
    reason: '默认 seed 7，50 个任务按固定顺序各运行 50 回合。三个任务组分别报告成功率，总分按 50 个任务等权计算。',
  },
  'maniskill-visual-default.v1': {
    title: 'ManiSkill · 七任务视觉评测 7×100',
    benchmark: 'ManiSkill',
    label: '平台默认协议',
    view: 'maniskill',
    modelScope: '从已安装的视觉模型中选择，按机器人与任务声明覆盖范围。',
    recordingLabel: '视觉策略输入的 RGB 相机画面',
    reason:
      '每任务独立初始化策略 seed 7、环境 seed 0，串行执行 100 个完整回合。按原生 success_once 计分，七个任务完整覆盖后等权平均。',
  },
  'maniskill-ppo-readme-example.v1': {
    title: 'ManiSkill · 官方 PPO 调用示例',
    benchmark: 'ManiSkill',
    label: '官方调用示例',
    view: 'maniskill',
    modelScope: '固定 PushCube / Panda / 关节增量 PPO 权重；state 观测，无图像输入。',
    recordingLabel: '原生渲染录像（策略仅使用 state）',
    reason:
      '锁定 v3.0.1 README 的单环境、1000步、seed 1 示例，即20个原生回合。不是通用榜单协议；输入资格、执行结果及案例证据须分别核验。',
  },
  'maniskill-ppo-checkpoints.v1': {
    title: 'ManiSkill · 固定 PPO 权重自定义验证',
    benchmark: 'ManiSkill',
    label: '自定义验证范围',
    view: 'maniskill',
    modelScope: '11个任务、26组任务/机器人/原生控制模式专属权重，不能互换。',
    recordingLabel: '原生渲染录像（策略仅使用 state）',
    reason:
      '每组20回合，步数按任务原生上限计算，共520回合。这是平台自定义范围，不能作为官方默认或成绩；各组合的执行结果和案例证据见具体任务。',
  },
  'simpler-visual-matching.v1': {
    title: 'SimplerEnv · Visual Matching',
    benchmark: 'Simpler',
    label: '平台默认方案',
    view: 'simpler',
    modelScope: '选择具备对应机器人视觉与动作接口的已训练模型。',
    reason:
      '每模型覆盖 Google Robot 2,592 回合和 WidowX 288 回合，按任务、原生配置及策略种子调度。各机器人分别按任务统计种子均值。',
  },
  'simpler-octo-bridge.v1': {
    title: 'Simpler · Octo 1.0 Bridge 原生脚本',
    benchmark: 'Simpler',
    label: '官方脚本范围',
    view: 'simpler',
    modelScope: 'Octo 1.0 small/base 固定权重，仅 WidowX Bridge 四任务，原生第三视角 RGB。',
    reason:
      '4任务×2权重×3个策略RNG×24个原生episode ID，共576例。RNG只初始化策略，不作为环境reset seed；自定义预算保留从episode 0开始的前缀。输入资格、执行结果及案例证据须分别核验；完成运行不代表官方成绩可比。',
  },
}

const historical: Record<string, { title: string; benchmark: string }> = {
  'robodojo-simulation42.v1': { title: 'RoboDojo · 逐种子绑定权重', benchmark: 'RoboDojo' },
  'robotwin-serial-native.v3': { title: 'RoboTwin · 历史串行 v3', benchmark: 'RoboTwin' },
  'libero-benchmark-default.v2': { title: 'LIBERO · 历史原生 metric v2', benchmark: 'LIBERO' },
  'libero-benchmark-default.v1': { title: 'LIBERO · 历史串行基准 v1', benchmark: 'LIBERO' },
  'libero-full130-reference.v1': { title: 'LIBERO · 历史逐案例参考 v1', benchmark: 'LIBERO' },
  'libero-full130-platform-adapter.v2': { title: 'LIBERO · 历史平台适配 v2', benchmark: 'LIBERO' },
  'robocasa-target50-pretrain.v3': { title: 'RoboCasa · pretrain v3', benchmark: 'RoboCasa' },
  'robocasa-target50-target.v3': { title: 'RoboCasa · target v3', benchmark: 'RoboCasa' },
  'robocasa-target50-pretrain.v2': { title: 'RoboCasa · 历史逐案例执行 pretrain v2', benchmark: 'RoboCasa' },
  'robocasa-target50-target.v2': { title: 'RoboCasa · 历史逐案例执行 target v2', benchmark: 'RoboCasa' },
  'robotwin-easy-hard.v2': { title: 'RoboTwin · 历史平台候选执行 v2', benchmark: 'RoboTwin' },
  'libero-full130-platform-adapter.v1': { title: 'LIBERO · 平台实验适配协议 v1', benchmark: 'LIBERO' },
  'robotwin-easy-hard.v1': { title: 'RoboTwin · Easy / Hard v1', benchmark: 'RoboTwin' },
  'robocasa-target50-pretrain.v1': { title: 'RoboCasa · pretrain v1', benchmark: 'RoboCasa' },
  'robocasa-target50-target.v1': { title: 'RoboCasa · target v1', benchmark: 'RoboCasa' },
}

/** Exact protocol IDs define navigation capability, never runtime admission. */
export function protocolInfo(id: string): ProtocolInfo {
  if (Object.prototype.hasOwnProperty.call(protocols, id)) return { ...protocols[id], canCreatePlan: true }
  if (id === 'robodojo-simulation42.v2')
    return {
      title: 'RoboDojo · 42 基础任务',
      benchmark: 'RoboDojo',
      label: '平台默认协议',
      view: 'robodojo',
      canCreatePlan: true,
      modelScope: '选择一个已登记检查点，三个布局与采样种子共用同一组权重。当前 Pi05 适配使用 ARX X5 双臂关节动作。',
      reason:
        '官方参考为54配置×3个seed，共6300例。完整范围或自定义子集均逐项核验当前权重、布局与环境；登记不代表已安装或原生验收通过，不提供官方成绩。',
    }
  if (Object.prototype.hasOwnProperty.call(historical, id))
    return {
      ...historical[id],
      label: '历史协议',
      view: null,
      canCreatePlan: false,
      modelScope: '历史协议不提供当前模型执行入口。',
      reason: '保留原协议身份与案例快照；不能自动升级为当前版本或重新执行。',
    }
  return {
    title: id || '未知协议',
    benchmark: '未识别',
    label: '未知协议',
    view: null,
    canCreatePlan: false,
    modelScope: '尚未确认此协议的模型与执行能力。',
    reason: '此协议版本未列入当前能力范围；仅保留记录，不推断执行入口。',
  }
}

type AvailabilityRecord = {
  deleted?: boolean
  archived: boolean
  binding?: { catalog_status: string; planner_status: string }
  plan: { protocol: { id: string } }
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
  if (record.deleted)
    return {
      label: '已删除',
      reason: '此方案已删除，仅保留历史快照，不能再用于创建或启动任务。',
      canExecute: false,
      view: null,
    }
  const catalog = record.binding?.catalog_status,
    planner = record.binding?.planner_status
  const reasons = [
    record.archived ? '此方案已归档；解除归档后仍需重新核对固定身份与执行资格。' : '',
    info.view ? '' : info.reason,
    identityReason('协议目录', catalog),
    identityReason('规划器', planner),
  ].filter(Boolean)
  if (reasons.length)
    return {
      label: record.archived
        ? '已归档'
        : !info.view
          ? info.label
          : catalog === 'changed' || planner === 'changed'
            ? '固定身份已变化'
            : catalog === 'unavailable' || planner === 'unavailable'
              ? '固定身份不可用'
              : '固定身份待核对',
      reason: reasons.join(' '),
      canExecute: false,
      view: null,
    }
  return {
    label: '待检查执行资格',
    reason:
      '固定协议与规划器身份一致；前往执行页绑定模型并检查当前模型、环境与案例条件。保存方案本身不表示执行资格通过。',
    canExecute: true,
    view: info.view,
  }
}
