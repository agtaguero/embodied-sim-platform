# LeRobot v3 数据导出

平台使用锁定的官方 `lerobot==0.4.4`、`CODEBASE_VERSION=v3.0` 执行
`LeRobotDataset.create/add_frame/save_episode/finalize`，随后使用同一官方类重新打开，
逐帧核对 episode、frame_index、任务、图像、数值数组和时间字段。核对失败不发布 ZIP。
实现依据为该分发包的 `lerobot/datasets/lerobot_dataset.py` 与 `datasets/utils.py`；
[官方数据集文档](https://huggingface.co/docs/lerobot/main/api/datasets) 可能随 main 更新，
不能替代本工程锁定 API 的验证。

## 独立 CPU 环境

默认解释器为本工程 `.runtimes/envs/lerobot-export/bin/python`，也可由部署方设置
`SIM_PLATFORM_LEROBOT_PYTHON`。不接受来自导出请求的解释器或脚本路径。
Python 3.11，依赖见 [独立导出锁](../config/requirements/lerobot-export.lock.txt)。
该锁只包含官方数据集写入/读回的依赖闭包，不包含训练、硬件或可选视频编码组件。
安装时使用 `--no-deps`，避免拉入完整训练环境；这不是完整 LeRobot 训练环境。

在工程根目录，使用已有 uv/Python 工具创建独立环境，优先从本地 wheel/cache 安装。
缓存缺包时可使用以下等价安装方式（`uv` 与 `python3.11` 应替换为本机工具路径）：

```bash
uv --cache-dir .cache/uv venv --python python3.11 .runtimes/envs/lerobot-export
uv --cache-dir .cache/uv pip install --python .runtimes/envs/lerobot-export/bin/python \
  --no-deps --extra-index-url https://download.pytorch.org/whl/cpu \
  --index-strategy unsafe-best-match -r config/requirements/lerobot-export.lock.txt
```

运行子进程禁用 CUDA、Hugging Face 网络下载，限制计算线程为 1；仅串行化本模块的
导出，不持有评测/GPU 调度锁。单次超时 30 分钟，失败或超时清理本次临时输出。
导出期间数据集删除受读取租约保护。环境缺失时接口返回 503，前端明确显示未安装。

2026-11-15 本机审计发现上述独立环境尚未安装，当前服务也没有解释器覆盖配置，
不能把既有 20 个环境的通过结论当作该导出环境可用。当前实现采用独立 CPU
子进程，暂不需要 GPU；写入、核验和打包仍需进一步统一到可取消、有资源预算的
导出作业队列。GPU 编码适用于另行验证的高吞吐视频场景，不能直接改变当前无损
语义。详细决定及 Kubernetes 边界见[调度与部署审计](design/scheduling-deployment-audit.md)。

## 格式与语义

- `POST /api/datasets/{id}/exports`，请求 `{"format":"lerobot_v3"}`；响应包含
  本次官方读回结果和下载地址。ZIP 根即 LeRobot 数据目录，包含官方 parquet/meta。
- 图像用官方 image feature 及无损 PNG 嵌入 parquet，不使用有损视频编码。
- 单命令使用 `action`，多命令使用 `action.<原字段名>`，保持密集子步维度，
  不拼接、归一化或裁剪动作。特权状态使用 `privileged_state.*`，不注入策略观测。
- 观测、状态、仿真时间另有 `next.*`，因此 T 个转移的最后一个 T+1 采样仍可读取。
  官方统计不接受布尔减法，布尔特征以等价 uint8 存储；映射记录原始 dtype。
- 官方 0.4.4 的 `add_frame` 验证器拒绝显式 `timestamp`。标准 `timestamp` 因而为
  `frame_index / 标称fps`；**真实时序以 `native.sim_time_ns` 和
  `next.native.sim_time_ns` 为准**。不重采样、不假称不规则采样已变成等间隔。
- 官方读取转换会把部分 Python 浮点列表转为 torch 默认精度；读回核对其实际表示。
  `provenance/native/` 另存校验过的完整原始 manifest、episode JSON 与 NPZ，保留
  原始数值精度、布尔类型、纳秒时间、动作语义及来源，可由平台 NumPy 读取器读回。
- `provenance/export.json` 保存字段映射、完整 profile/provenance、逐 episode 的
  source_family_id、内容指纹和原划分。相同来源家族或相同轨迹内容不得跨划分。
  导出不创建新的独立示范，不修改原数据集。

接受非空 READY 或 PARTIAL 数据集，逐轨迹 accepted/native_success 必须为真。
PARTIAL 仅导出已经合格的成功轨迹，保留原始状态、目标数量和实际成功数量，
不会因导出成功而把数量缺口改为完成；字段、机器人
控制 profile 与标称 fps 必须一致。格式可读不等于某个模型可直接训练，模型需按所用
动作与观测布局配置，密集子步不能自动变成单步控制。

## 验证

`tests/generation/test_generation_lerobot.py` 在独立环境存在时实际调用官方写入器和读取器，
覆盖图像、特权状态、密集控制与原样 NPZ 回读；未安装时明确 skip 原生库测试。
另有来源跨划分、环境缺失、错误动作转换和异构 profile 拒绝测试。
这些 CPU fixture 只验证导出实现，不替代 G2 六基准的重新原生执行验收。
