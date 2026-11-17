# 验收脚本

`validate_*.py` 执行本地 HTTP、原生 Benchmark、模型或媒体验收。
通过对应 Python 环境运行，先使用 `--help` 查看参数；实际执行可能提交运行、调用 GPU 并写入验收产物。

例如：`.venv/bin/python scripts/validation/validate_media_http.py --help`。
新版模型评测从前端固定方案创建，旧跨基准快速试跑脚本及调用旧 `/api/evaluations` 的 `validate_vla_http.py` 已退役。
使用 `scripts/validation/` 下的真实脚本。显式提供的相对输出路径仍相对于调用目录；
`validate_media_http.py` 的默认输出位于项目的 `validation-local/media-http/`。

`validate_local_gpu_workflows.py` 在同一独立实例内调用正式合成、原生评测和 CPU 导出服务，
使用已安装的 ManiSkill PPO 权重与 LeRobot 0.4.4。当前验收场景需要两张空闲可见 GPU；
不指定物理卡号，由资源池自动分配。输出目录必须尚不存在，安装根由参数提供：

```bash
.venv/bin/python scripts/validation/validate_local_gpu_workflows.py \
  --runtime-root "$PWD" --output .local-data/validation/local-gpu-workflows-new
```

脚本保存资源与进程采样、完整视频读回和官方导出证据，并验证运行中/排队取消、内存不足等待及
回收后复用。`--timeout` 控制原生任务、轮询和并发导出预算；首次验收登记沿用正式服务的
1800 秒官方导出上限。合成成功样本和当前资格引用的导出须保留，不能把测试目录整体删除后
仍声称产物可读回。该检查证明所选工作流的资源合同，不发布完整 Benchmark 成绩。

`validate_robodojo_policy_transport.py` 用已有固定 Pi05 权重比较原生直接调用与
原生 WebSocket 调用。先检查 GPU 空闲，再从工程根目录加载
`scripts/lib/runtime_paths.sh` 的 `sim_platform_runtime_environment "$PWD"`，运行：

```bash
.venv/bin/python scripts/validation/validate_robodojo_policy_transport.py \
  --project-root "$PWD" --gpu 0 --output .local-data/validation/robodojo-policy-transport-new
```

输出目录必须不存在。两个独立策略子进程依次运行，各限时 900 秒；输入为合成 fixture，
不授予任务执行资格。任何跨进程数值差异都会记录并失败，不自动容忍误差；
排查时可用独立环境的 `--mode direct --output <新JSON路径>` 复测直接路径。
`--mode wire` 在 CPU 检查同一 fixture 经原生编码/解码及模型输入编码后逐值一致，
不加载权重，不代替 GPU 推理对照。
当前真实结果及限制见 [RoboDojo 接入记录](../../docs/benchmarks/robodojo.md)。

`readback_robodojo_invocation.py` 对一个已完成调用做离线结果与完整录像读回。
从冻结执行取得预期执行ID及案例数，不能用已经完成的部分案例数代替预算：

```bash
.venv/bin/python -m scripts.validation.readback_robodojo_invocation \
  --result <本次运行native/platform-result.json> \
  --execution-id <冻结执行ID> --expected-cases <冻结调用案例数> \
  --ffmpeg .runtimes/tools/bin/ffmpeg --output <尚不存在的审计JSON>
```

工具校验结果封印、原始 `_result.json`、逐例结果及统计，检查三相机录像摘要、完整解码
和同回合帧数一致性；CPU单线程、低优先级，不启动模型或模拟器，不生成媒体副本。
调用成功后由owner终止的策略进程可以保留原始 `-15`，不能因此误判任务失败。
脚本拒绝未完成调用与执行异常，不修改封存资格，也不单独证明完整评测计划通过。

`readback_native_sequence.py` 使用同样的CLI参数，核验一个完整的LIBERO或RoboCasa序列。
通过 `python -m scripts.validation.readback_native_sequence` 运行；它复用两基准已有采集器，
从磁盘原始请求重新核对任务/初态/结果/媒体摘要，再复用上述单线程完整解码函数。
LIBERO额外核对媒体清单、帧尺寸与 `frames = steps + 1`；RoboCasa保留上游录像采样，
不把控制步数当录像帧数。任何不一致直接失败；输出不改写原结果中的资格或解码标记。

`validate_octo_policy_transport.py` 使用本次准备的 Simpler 原生相机输入，分别启动独立的
Octo 直接调用进程和平台实际 `octo_worker`。安装及权重完成后，检查 GPU 空闲并加载
上述运行环境变量，使用控制面 Python 运行：

```bash
.venv/bin/python scripts/validation/validate_octo_policy_transport.py \
  --checkpoint octo-small --gpu 0 \
  --input-directory <本次首帧目录> \
  --output .local-data/validation/octo-small-transport-new
```

可重复 `--input-directory` 指定多个任务，每个目录须有 `native-camera.npy` 和原始
`report.json`。每项输入执行两次连续推理，再 reset 后推理一次；保存原始和处理后
动作的 dtype、形状和数值。输出目录必须不存在；跨进程差异保存到摘要并失败，
不调整容差或重试推理。原始调用最多900秒、worker启动最多600秒，进程使用现有
生命周期登记与清理。当前身份的验证边界见[工程状态](../../docs/status.md)。
