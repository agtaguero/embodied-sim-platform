# 可移植任务示例

`mock_a` / `mock_b` 是两个不同绑定的 CPU 数值替身；backend 均为 MOCK。
三个 `*.DRAFT.json` 仅演示同一 TaskRelease 如何绑定 MUJOCO / SAPIEN / ISAAC_SIM，均未接入真实引擎。
DRAFT 的镜像 digest、资产引用与配置是结构占位；禁止直接部署，render_worker 会拒绝非发布配置。
生产必须由 ENG 替换为实际资产、控制/相机/物理参数、依赖锁和验证证据，再生成新的发布 ID。
每一份请求只含一个 compatibility_profile_id；更换引擎需要新建作业或新建会话。
原生评测继续使用 examples/evaluation.create.json，不经过可移植 TaskBackendBinding。
