# 数据合成后续推进记录

本轮于 2026-10-24 从 `main` 的 `fe0b38f` 开始，用户授权持续推进此前列明的全部
未完成范围。以下是工作范围和验收账本，不以一个总百分比代替逐任务证据。
原始第一阶段证据见 [第一阶段验收](validation/validation-data-generation.json)。

## 范围与完成条件

| 工作项 | 起始状态 | 本轮完成条件 |
|---|---|---|
| ManiSkill 12 个规划器 | 3 个任务开放 | 每任务完整成功轨迹、预算内批量统计、RGB/动作读回、当前身份门禁 |
| RoboTwin 50 个任务的 clean/randomized | 1 个 clean 配方开放 | 100 个组合分别验收；失败和依赖缺失单独记录 |
| RoboCasa 365、LIBERO 130、Simpler 72、其余 ManiSkill 41 任务 | 无生成配方 | 可靠专家或真实示范采集/扩增来源，逐任务原生验收 |
| 已有原生任务示范扩增 | 仅独立 Portable 任务完成 | 正确分段、接触/参考系重定向、全程执行与新场景成功，源家族划分不泄漏 |
| 原生任务多引擎 | 两 Benchmark 专家仅 SAPIEN | 明确任务资产/动力学/控制/成功语义，在 MuJoCo、Isaac Sim 分别验收 |
| 人工示范采集 | ZIP 导入 | 键鼠/手柄原生采集闭环，外部设备协议，VR/真机实连验收分别记录 |
| 训练格式与生命周期 | 原始 ZIP/读取器 | 有语义约束的训练导出、源引用保护、可预览的保留与删除操作 |
| 批量与分布式生产 | 主线验收 10 条 | 可恢复的有界批量，明确数量目标，多节点/GPU实机验收 |

## 实施安排

各功能在独立 `codex/generation-*` worktree 实现；完成、合入和复核后清理其分支。
批量和集成由 `codex/generation-completion` 负责。原生矩阵运行期间冻结代码树，
新的门禁报告在独立证据工作区汇总。代码与运行数据目录隔离，GPU 作业串行交接。
112 个原有配方的依赖/资产预检通过不等同于原生成功。

本轮原始验收数据使用 `.local-data/validation/generation-expansion-20261024/`，
不覆盖主服务现有数据和历史验收输出。真实用户数据不作为生命周期删除测试对象。
每个完成单元经回归后本地提交、线性合入 main、合后复核并清理对应完成分支；
在途和未通过的工作保留在其主题分支。

## 外部输入

规模化生产的每任务目标数量、额外计算节点和 VR/真机设备尚待用户提供。
在此期间采用每配方 20 条的批量验收目标，完成现有硬件能够验证的部分。
接口或模拟设备测试不能冒充物理设备验收；多节点协议测试不能冒充多 GPU 实机吞吐。

批量生产命令与恢复规则见 [批量数据生产](generation-campaigns.md)。后续实现和
验收结果将追加对应提交与精简报告，未通过项不会通过编辑历史摘要直接开闸。

## 已验证的实现单元

批量协调器已实现有界派发、持久化恢复、响应丢失后的幂等追踪、取消及跨节点源家族
划分检查。18 项针对性测试和 744 项平台完整回归通过；本机现有服务的只读预检通过，
未用模拟节点的测试结果替代实机产量。证据见
[批量协调器验收](validation/validation-generation-campaigns-20261024.json)。

截至主线 `b80297b`，以下独立单元已完成本地合入及合后复核，未推送远程：

| 单元 | 已完成证据 | 仍未覆盖 |
|---|---|---|
| 有界批量协调 | `0dd5812`；恢复、幂等追踪、取消、源家族跨节点划分检查 | 额外 GPU/节点实机吞吐与生产数量目标 |
| 数据导出与生命周期 | `a83602e`；原生无损 HDF5、受约束 robomimic 导出、保留预览、pin、引用保护和确认删除 | 未实际训练模型；不自动批量删除数据 |
| 原生人工采集 | `23d7aa5` 至 `95d6ca7`；Portable MuJoCo 键鼠/手柄入口、外部设备协议；真实浏览器键盘控制及释放/取消验收 | ManiSkill/RoboTwin 原生任务采集、物理 VR/真机实连 |
| ManiSkill 12 个规划器 | `b8435fd` 至 `361d2c5`；修复绘图兼容性；正式批量 240 条成功/303 候选，36,670 控制周期、48,842 RGB 帧 | 新 provider 登记身份迁移后的当前门禁需另行复验 |
| Provider 登记 | `f0e89c0`；固定 schema、限定模块、分层身份；834 项完整回归、主线 72 项复核；新身份 MuJoCo 1/1 | 登记本身不替代各 provider 的当前轨迹证据 |
| ManiSkill 原生示范扩增 | `2aa5b7d`、`b80297b`；PushCube/PickCube 各 20/20、共 2,886 控制周期；源家族/划分/变换审计通过；853 项完整回归、主线 83 项复核 | 仅同任务 Panda 的 XY 平移；旋转、其他任务和跨引擎重定向尚未完成 |

详细证据与使用方法：

- [数据管理](generation-data-management.md)、[Provider 接入](generation-providers.md)。
- [ManiSkill 批量轨迹](validation/validation-generation-native-expansion-batches.json)。
- [Provider 登记验收](validation/validation-generation-provider-registry.json)。
- [原生示范扩增](native-demonstration-augmentation.md)、[40 条正式验收](validation/validation-native-augmentation-20261024.json)。

## 在途与剩余范围

- 新登记身份下的 ManiSkill 12 个配方复验、Portable 两引擎及扩增复验、RoboTwin
  100 个 clean/randomized 组合原生扫描正在推进；未更新门禁的结果不能称为当前可用。
- 官方 ManiSkill PokeCube/RollBall 来源回放已有原生小批量成功结果，但接入分支仍在
  验证；LIBERO 官方来源正在完整下载与校验，未经校验的下载不能安装或标记可用。
- RoboTwin 原生示范扩增、ManiSkill 原版 Panda/PushCube 的 MuJoCo/Isaac Sim
  任务绑定在独立分支实现；原版资产适配不能沿用简化 Portable 任务证据。
- RoboCasa、其余 LIBERO/Simpler/ManiSkill 任务仍需逐任务可用专家或真实示范来源、
  原生采集/扩增和正式验收。已有评测任务、依赖预检、接口测试均不算生成覆盖。
- 物理 VR/真机、额外计算节点和生产规模目标仍待外部输入。当前可用硬件上的软件
  实现和验收继续推进；不把缺少这些输入扩大为其他工作的阻塞。

所有原始数据继续保留在忽略的验收目录；历史报告、旧模型身份和用户数据不回写。
本表是阶段账本，不表示全部范围完成。
