# ManiSkill 原生 PPO 评测接入

本页记录当前接入边界，不授予正式评测资格。原生执行和证据采集已有小规模验证；
协议计划、完整预检、队列恢复和前端入口尚待接入，全部代码完成后才提交正式回归。

## 固定输入与调用

[`ppo-checkpoints.json`](../config/runtime-specs/maniskill/ppo-checkpoints.json) 登记11个任务、
26组 checkpoint/机器人/原生控制模式候选组合。权重来自固定的
`haosulab/ManiSkill_Demonstrations` revision
`d674485bbffdd533914e52d272fdda34c0515608`；每项绑定权重、元数据摘要、观测和动作维度、
任务源码摘要及原生 horizon。登记不表示26组均已通过原生闭环。

执行入口为未经修改的 ManiSkill v3.0.1 `examples/baselines/ppo/ppo.py`。
上游 tag 对应 Git revision `a4a4f9272ad64b1564035874b605ceb687b63ed8`，本地源文件单独绑定 SHA256。
[`native.py`](../local_platform/maniskill_execution/native.py) 只准备命令、独立输出和权重副本，
不替代 reset、RNG、控制器、终止或统计。原生 `FlattenActionSpaceWrapper` 负责双机器人动作，
平台不拼接、补齐或转换动作。观测使用原生扁平 state，不为这些 state PPO 权重补图像。

SAPIEN 的公开 loader 从私有输出 home 的 `.sapien/physx` 读取固定本地物理库，
该路径绑定独立资产目录；不改 SAPIEN 源码，不引用其他 Python 环境。
`test_videos` 写入作业目录，原始 `.models` 权重目录保持只读。

## 官方示例与自定义预算

[固定版本 README](https://github.com/mani-skill/ManiSkill/blob/a4a4f9272ad64b1564035874b605ceb687b63ed8/examples/baselines/ppo/README.md)
给出的评测示例是 PushCube、1个 eval 环境、1,000步；脚本默认 seed=1、
`pd_joint_delta_pos`，任务原生 horizon=50，因此为20个完整回合。
这是官方调用示例，不能推广成全部任务的官方统一预算或该 checkpoint 的发布成绩。

候选组合的自定义参考预算为每项20回合，步数按各自原生 horizon 计算。
例如 RollBall 的 horizon=80，20回合应为1,600步；1,000步会留下半个回合。
不通过覆盖任务 horizon 来凑相同次数。当前没有可比较的固定官方成绩。

## 统计与证据

原生评测设置 `ignore_terminations=True`，运行至任务截断边界，分别输出
`success_once` 和 `success_at_end`。`RecordEpisode` JSON 的 `success` 是末步值，
不能代替 `success_once`，也不能因此把短暂成功后离开目标的案例改写为执行异常。

[`results.py`](../local_platform/maniskill_execution/results.py) 保留上游打印的统计并用原生
HDF5核对：动作T、观测T+1、固定维度、有限数值、完整原生 horizon、逐步成功、截断、
回报和末步成功。记录原生 episode seed，不使用 `base_seed + episode_index` 冒充。
每例绑定 `traj_i` 和原生 `i.mp4` 摘要。非零退出、traceback、缺失案例、部分轨迹或统计
不一致均拒绝生成完整结果；不会计成任务自身失败。普通采集不冒称录像已完整解码。

## 安装及本次验证

已有 CUDA 环境只补装评测入口的导入依赖：

```bash
bash scripts/setup/setup_maniskill.sh --assets-only --ppo-evaluation
```

安装优先缓存；只缺失包联网。固定 TensorBoard 2.20.0 及其依赖，保留现有
grpcio 1.62.3 / protobuf 4.25.8 / Torch 2.9.0+cu128。`wandb` 仅用于训练分支，无需安装。

2026-11-09 的证据位于
`.local-data/maintenance/native-modules-20261108/maniskill-native/`：

- 26组权重使用原始 `ppo_fast.py` 与 `ppo.py` Agent，在每组17个人工 state 上逐值一致。
  这只证明 actor 兼容性，不能证明两种评测循环等价。
- 原始 CLI `--help` 通过；安装仅新增4个包。
- PushCube `pd_joint_delta_pos`、seed=1，先1回合、再2个连续回合均正常退出。
  两回合的原生 `success_once=1.0`、`success_at_end=0.0`；轨迹核对一致。
  两个实际 episode seed 为1791095845、2135392491。
- 两个案例录像各51帧、512×512、30fps，均完整解码；保留两回合产物用于后续API/前端关联验证。
- 调用/安装测试57 passed；结果测试10 passed；最终调用/结果组24 passed，为重叠覆盖，不相加。
  临时fixture已检查无引用、保存逐文件清单后清理。

这些是开发阶段的小规模冒烟，未通过前端创建，不是正式全量验收。
其余25组组合、真实动作语义/机器人接口预检、资产与完整执行身份冻结、生命周期、
官方/自定义协议展示及前端正式回归仍待完成。
