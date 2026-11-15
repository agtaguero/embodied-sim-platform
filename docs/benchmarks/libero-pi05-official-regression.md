# π0.5 的 LIBERO 作者入口回归

用户于 2026-11-05 指定仅使用 π0.5。本轮范围为该 checkpoint 公开成绩对应的
Spatial、Object、Goal、Long（`libero_10`）四套件，各 10 任务、每任务 50 个保存初态，
共 2,000 回合。LIBERO-90 不在这份公开结果中，不混入四套件平均值。

## 冻结依据和比较口径

- OpenPI：`215abfb217dbac7d5f1273282331b9b1866c0479`。
- 其固定 LIBERO 子模块：`f78abd68ee283de9f9be3c8f7e2a9ad60246e95c`。
- 原始 Orbax checkpoint：`gs://openpi-assets/checkpoints/pi05_libero`，复用本地权重。
- [作者结果表](https://github.com/Physical-Intelligence/openpi/blob/215abfb217dbac7d5f1273282331b9b1866c0479/examples/libero/README.md#results)
  及[原评测循环](https://github.com/Physical-Intelligence/openpi/blob/215abfb217dbac7d5f1273282331b9b1866c0479/examples/libero/main.py)。

| 套件 | 保存初态/任务 | 评分步上限 | 公开成功率 |
| --- | --- | --- | --- |
| Spatial | 50 | 220 | 98.8% |
| Object | 50 | 280 | 98.2% |
| Goal | 50 | 300 | 98.0% |
| Long / LIBERO-10 | 50 | 520 | 92.4% |
| 四套件等权平均 | 2,000 总回合 | 分套件 | 96.85% |

每套件 NumPy seed=7，每任务环境 seed=7，每任务按保存初态索引 0–49 顺序执行。
评分前做 10 步 `[0,0,0,0,0,0,-1]` 暖机。双相机原始 256×256，按作者脚本旋转 180°、
pad-resize 至 224；一次预测 10 动作，执行 5 动作后重规划，直接使用作者服务返回值。
每套件新建官方策略服务，默认 JAX RNG=0，连续运行该套件全部 500 回合，不逐回合重置。
环境的原生 `done` 和作者计数器决定成绩，不新增暖机后成功判定或提前终止条件。

当前平台通用执行器采用逐 case 播种、策略重置和动作裁剪，与上述作者入口不同。
因此本轮是**现有 π0.5 权重的作者入口回归**，独立保存报告；没有更改现有任务记录、
冻结协议或模型准入，也不表示通用执行器已完全对齐作者协议。后续若把该协议作为平台
原生选项，应新增版本并通过正式验证，不能改写旧协议及其身份。

## 独立环境与执行

`prepare_pi05_official_libero.py` 按固定 Dockerfile 的三份依赖输入建立
`.runtimes/libero-pi05-official`：Python 3.8、robosuite 1.4.1、MuJoCo 3.2.3、
NumPy 1.22.4、torch 1.11.0+cu113。安装保留 hash 锁和包清单，不修改现有模拟环境或驱动。
采用固定源码和 Python 依赖；宿主 OS、GPU、驱动没有替换为作者 Docker 基础镜像。

执行辅助脚本直接导入未修改的官方循环和策略服务，只添加被动记录与视频落盘控制：

- 逐回合保存初态摘要、任务/初态索引、原生动作步数、动作摘要、成功计数增量和异常。
- 每套件最多保留首个成功及前两个失败的视频；视频存储策略不改变模拟、推理或评分。
- 异常会保存部分账本并停止；不跳过失败案例、不缩小分母、不将不完整结果标成可比成绩。
- 一套件必须包含 10×50 个唯一案例才能汇总；差值以“百分点”表达。
- 未完成套件不自动跳过已运行回合重启，因为这会改变连续 RNG；重跑使用新目录并完整执行。
- 策略端口只监听回环地址；各套件结束后清理本次子进程。真实源、权重和安装缓存保留。

从工程根目录准备和执行（路径按本机填写）：

```bash
python3 scripts/validation/prepare_pi05_official_libero.py --project-root /home/byd/Projects/sim-platform
python3 scripts/validation/run_pi05_libero_official.py \
  --detach \
  --platform-root /home/byd/Projects/sim-platform \
  --weights-report /绝对路径/weights-verified.json \
  --output /绝对路径/新的回归目录
```

执行前必须已通过完整权重核验。`campaign.json`、各套件 `episodes.jsonl`、`progress.json`
和最终 `result.json` 为证据，部分进度不替代最终成绩。单次本机复现存在硬件与数值差异，
公开成绩作为对应 checkpoint 的比较基线，不承诺逐回合或最终百分比完全一致。

长测使用 `--detach`，控制进程在独立会话运行，返回 PID 与日志路径，避免工具会话重启
中断控制进程。本轮首跑在全部子套件完成前后经历工具会话重启，控制进程消失；原始
2,000 条账本和四份完成结果均保留且通过独立初态/视频核对。收尾仅停止已核实属于
本轮的残留策略服务，并从完整账本恢复 campaign 最终状态，没有重算、补造或删除案例。
恢复证据位于本轮原始证据目录的 `campaign-controller-recovery.json`。


## 本轮结果

全部 2,000 回合完成，1,933 成功、67 任务失败、0 执行异常。独立重新读取 40 个任务的
官方初态文件，逐一核对全部 2,000 个初态摘要；12 段视频均完成解码、帧数和尺寸核对。

| 套件 | 本轮成功/回合 | 本轮成功率 | 作者公开值 | 差值（百分点） |
| --- | --- | --- | --- | --- |
| Spatial | 489/500 | 97.8% | 98.8% | -1.0 |
| Object | 492/500 | 98.4% | 98.2% | +0.2 |
| Goal | 487/500 | 97.4% | 98.0% | -0.6 |
| Long | 465/500 | 93.0% | 92.4% | +0.6 |
| 整体 | 1933/2000 | 96.65% | 96.85% | -0.20 |

逐任务结果、版本、摘要、环境边界和回归检查见[精简验收记录](../validation/validation-pi05-libero-full-20261105.json)。
本机完整账本及样例视频在 `.local-data/validation/libero-full-regression-20261105/campaign-01/`，
不提交原始录像和运行日志。
