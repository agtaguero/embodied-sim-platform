# 手动 MuJoCo 采集环境

`portable_panda_push_cube_v1` 是独立的简化 Panda 推方块任务，供手动采集、场景编辑与
资源评测共享使用，不是官方 benchmark，也不再提供自动生成或示范扩增。
共享任务与物理实现保留在 `local_platform/generation/portable/`。

安装新环境（拒绝覆盖已有环境，复用工程安装缓存）：

```bash
bash scripts/setup/setup_capture_mujoco.sh
```

在独立数据根的 settings.json 中设置 `runtimes.generation-mujoco.python` 为新环境的
绝对解释器路径。该配置键为既有手动采集兼容保留，不注册任何合成 provider。
采集使用 `portable.panda_push_cube.mujoco.capture.v1`，运行时可用后仍需独立采集验收。
`validate_data_capture.py` 和 `audit_portable_capture.py` 验证自动输入的采集协议；
它们不构成物理设备验收，也不提供 benchmark 合成能力。

旧跨引擎生成报告原字节归档至
[历史报告](../../../docs/validation/validation-retired-portable-generation-20261024.json)，
仅记录历史，不能作为当前准入。旧环境、缓存和用户数据未删除。
