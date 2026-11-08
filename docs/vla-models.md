# 公开 VLA 模型集成

当前模型入口使用固定评测方案，按具体 checkpoint 登记有意义的兼容组合；
本页三个 LIBERO 检查点仅提供 LIBERO 入口。接入职责见[算法与基准边界](algorithm-benchmark-integration.md)，
新版验收状态见[改造进度](native-modules-progress.md)。以下旧版本协议和验收记录仅作历史资料，
不代表当前代码、环境或新版完整评测已通过。更新执行身份后须正式重新验证本地权重。

当前开发版本 `0.10.0-dev` 提供三套官方模型适配器、独立运行环境安装脚本、异步前向验证和原生 LIBERO 评测。GR00T N1.7、π0.5 和 OpenVLA-OFT 均已完成本机真实 GPU 前向、同案例原生闭环、录像与动作记录验收，在前端显示“可评测”。工作台按实际文件与验证结果开放入口；当前结果是指定案例的功能验收，不是公开榜单或完整套件能力排名。

| 模型 | 官方检查点 / 来源 | 推理方式 | 动作预测 / 执行长度 |
| --- | --- | --- | --- |
| NVIDIA GR00T N1.7 | [GR00T-N1.7-LIBERO](https://huggingface.co/nvidia/GR00T-N1.7-LIBERO) 的 `libero_10` | PyTorch、safetensors；Cosmos 依赖需用户授权 | 16 / 8 |
| Physical Intelligence π0.5 | [OpenPI](https://github.com/Physical-Intelligence/openpi) 的官方 `pi05_libero` | JAX、Flax、Orbax/OCDBT | 10 / 5 |
| OpenVLA-OFT | [openvla-7b-oft-finetuned-libero-10](https://huggingface.co/moojink/openvla-7b-oft-finetuned-libero-10) | PyTorch、官方 Transformers fork、safetensors | 8 / 8 |

上游源码、检查点 revision 和依赖选择记录在 `config/runtime-specs/policy-*`。这些是面向 LIBERO 的公开模型，不把无任务微调的基础权重标成可用机器人策略。模型的公开论文指标不作为本机结果。

## 安装与使用

先使用 `scripts/setup/setup_libero.sh` 准备独立环境，再分别运行 `scripts/setup/setup_groot17.sh`、`scripts/setup/setup_pi05.sh`、`scripts/setup/setup_oft.sh`。所有环境、源码和权重放在项目 `.runtimes/`、`.models/`，均不进入 Git。安装脚本支持恢复已下载文件并验证内容，实际前向过程使用本地文件，不在线拉取或自动替换模型。

GR00T 所需 [Cosmos-Reason2-2B](https://huggingface.co/nvidia/Cosmos-Reason2-2B) 需要用户在 Hugging Face 取得访问许可并在本机登录。安装器保留默认登录位置，不要求在聊天或接口提交 Token。缺少授权时仅公开文件可继续准备，不宣称 GR00T 可用。

若 Cosmos 的 Hub 下载过慢，可先停止该下载进程，再使用可选并行路径恢复已有部分文件：

```bash
.runtimes/policy-groot17/bin/python config/runtime-specs/policy-groot17/prepare_assets.py \
  --cosmos --cosmos-aria2 --cosmos-connections 16 --migrate-cosmos-partial
```

后续恢复同一并行下载可省略 `--migrate-cosmos-partial`。安装器会检查原下载锁，保留断点，校验官方文件大小和 SHA256 后才发布文件；授权重定向仅通过管道传递。默认 `setup_groot17.sh --cosmos` 继续使用 Hub 下载。并行路径的验证范围见 [安装器检查](../config/runtime-specs/policy-groot17/asset-download-validation.json)。

生成真实输入样本：

```bash
.runtimes/libero/bin/python scripts/dev/create_vla_fixture.py
```

在“模型评测 → 待评测算法 → 安装与验证”中查看对应算法的安装命令。GR00T 先执行
`bash scripts/setup/setup_groot17.sh --all`，完成访问授权与本机登录后，再执行
`bash scripts/setup/setup_groot17.sh --cosmos` 准备必需依赖。首次部署还需准备上述
LIBERO 环境和真实输入样本；已有有效样本无需重复生成。

安装在平台所在机器的终端执行，页面不伪装成下载任务。安装完成后刷新状态，再点击
“验证当前安装”。控制服务异步启动隔离策略进程，核对文件 SHA256、源码、依赖、
适配代码和真实观测；实际完成 checkpoint forward 后才发布 `READY`。页面分别显示
排队、真实前向、通过、失败和取消，只有对应安装与固定版本匹配时开放版本选择。
RoboTwin / RoboCasa 适配版本使用独立验证记录，不由此处的 LIBERO 验证更新。
验证可以取消；重启会明确结束未完成验证。验证和仿真共享串行算力锁，避免多个
大模型同时争用本机显存。

目录接口 `GET /api/models/pretrained` 分别返回 `installation_status`（完整、缺失、
无效）及 `installation_error`、`validation_stage`、`validation_created_at`。
`validated_installation_matches` 核对当前完整安装的清单与权重摘要是否与最近一次
单臂登记相同；不符或记录缺少摘要时显示待重新验证，不沿用旧 `READY`。这只是
只读目录投影（`vla/installation_catalog.py`），不重写历史记录，也不额外启动
运行环境探测或权重扫描。展示逻辑须与参与原生资格文件身份的验证控制模块分开。
已保存任务仍使用各自冻结身份，在执行时完成严格准入检查。

`READY` 后选择一个 LIBERO-10 任务、官方初态索引 `0–49`、连续 `1–10` 个案例以及录像模式。初态索引加回合数不能超过 50。环境与模型保持独立进程，原始图像和状态经过 loopback gRPC 传递；模型进程负责各自官方预处理、归一化、夹爪映射和动作序列缓存，环境每次只执行一个已确认动作。重试和查询不会重复消费动作，也不会推进物理。

也可通过本地 HTTP API 顺序验收已安装模型，保存真实前向报告、同案例评测结果和完整视频解码证据：

```bash
.venv/bin/python scripts/validation/validate_vla_http.py \
  --model groot17-libero10 --model pi05-libero --model oft-libero10 \
  --output-dir .local-data/vla-validation/public-comparison
```

输出目录必须不存在。默认使用任务 0、初态 0、种子 42、单回合 520 步上限；可指定 `--task-index` 和 `--init-state-index`。`--wait-install-seconds` 可以等待正在独立进行的安装。脚本不安装权重，不读取凭证，也不重试已失败的真实前向。模型未完成任务会保留原生失败成绩；策略执行错误会使验收明确失败。`report.json` 记录模型和运行 ID，录像检查包含完整帧解码与 HTTP Range 拖动播放支持。

评测完成后，运行详情的“回合结果”提供逐步动作记录下载。`policy-actions.jsonl` 每行对应一次已成功返回的原生 `env.step`，包含任务案例、控制步、7 维指令、动作块位置、请求指纹、原生时间/奖励及执行后状态；预热、未执行的预测和通信重试不产生记录。文件行数必须等于实际控制步数，大小与 SHA256 写入运行来源，未完成或被修改的文件不开放下载。验收脚本同时核对行数、案例、动作范围和模拟时间；该记录不是完整的图像训练数据集。

## 比较协议

`libero10-local-comparison.v1` 固定每例最多 520 控制步、20 Hz、10 步张开夹爪预热；种子从 42 起、初态从所选索引起递增。输入为两个原始 256×256 RGB 相机、末端位置、xyzw 四元数、夹爪关节位置和任务语言。原生 BDDL 成功条件决定成功率；录像来自实际仿真相机。预热不计入动作数、奖励或成绩。

比较时必须使用相同任务、初态列表、种子和协议 SHA。它是平台共同案例协议，**不是各论文完整榜单复现**；例如 GR00T 官方示例的时长设置不同。单个任务的一次运行也不能代表整个 LIBERO-10 成绩。策略错误可作为明确失败案例，身份错误、无法确认的 RPC 结果和基础设施错误不会伪造评分。

注册清单冻结全部推理文件、运行时和验证样本的图像/状态/语言身份。仅元数据匹配不会使未验证权重成为 `READY`；每次策略进程启动仍校验实际文件内容。OFT 的官方辅助 `.pt` 只在受限、现代 PyTorch 转换器中使用 `weights_only=True`，运行时读取转换后的 safetensors。

## 当前验证范围

- 已完成：三适配器预处理实现、原始输入与动作序列的 RPC 契约、注册/取消/评分边界测试、前端状态与评测入口。
- 已完成：原生 LIBERO 双相机 → 独立测试策略错误端点，收到错误后零次策略步进；五个输入张量逐项 SHA 与固定真实样本一致。这项只验证环境/通信链路，**不是模型推理成绩**。
- 已完成：三个隔离运行环境的原生导入与 GPU 内核检查，π0.5 的完整官方权重校验和真实 GPU 前向。内核检查本身不算模型验收。
- 已完成：π0.5 在任务 0 的初态 0、1、2 上分别用 256、275、235 步达到原生成功条件，三段 640×480、20 FPS 录像全部解码并通过 HTTP Range 检查，766 条实际动作记录完整可下载。初态 0 使用 API 验收，初态 1、2 由前端提交。详细证据见 [本机 π0.5 验收](validation/validation-vla-pi05.json)。这些是三个指定案例，不能推算完整套件成功率。
- 已完成：切换到“放碗并关抽屉”“放杯子并关微波炉”继续原生评测，并在运行中观察到前端从第 1 回合第 15 步更新至第 2 回合第 420 步。新增四例中三例成功、一例达到 520 步仍未完成；平台保留失败评分、视频及实际动作。累计覆盖三项任务的七个指定案例，六成功、一失败，2006 条实际动作；不据此报告完整套件成功率。见 [任务切换与实时预览证据](validation/validation-vla-pi05-live.json)。
- 已完成：OpenVLA-OFT 的 18 个完整推理文件校验、真实 GPU 前向、任务 0 / 初态 0 / seed 42 原生闭环，255 步成功、256 帧视频完整解码和全部实际动作校验通过。浏览器实际播放至结尾且无解码错误，见 [OFT 本机验收](validation/validation-vla-oft.json)。
- 已完成：GR00T 的 18 个推理文件（含获准访问的 Cosmos 依赖）完整校验、真实 GPU 前向、任务 0 / 初态 0 / seed 42 原生闭环，294 步成功、295 帧录像完整解码和全部实际动作校验通过。浏览器播放至 14.75 秒结尾且无错误，见 [GR00T 本机验收](validation/validation-vla-groot.json)。首次离线加载错误保留为拒绝记录；修复仅把官方 processor 的固定模型名路由到已校验的本地快照，未修改官方源码、权重或分词规则。
- 已完成：三个模型的上述单案例使用相同协议 SHA、任务/资产、初始状态和预热后状态。见 [同案例证据](validation/validation-vla-same-case.json)；单案例不用于模型能力排名，也不代表独立官方 runner 一致性验收。
- 独立对照的限制：π0.5 平台和官方预处理逐位一致，同一 fixture 重置 RNG 的两次官方前向也与平台保存的完整动作块一致。完整官方参考运行在 278 / 268 步成功，平台为 256 步；补测已保存实际首输入并确认逐位一致，但预测动作仍有数值差异，具体推理运行原因未证明，逐步一致性尚未通过。方法、容差及全部差异见 [独立 QA](../scripts/QA/README.md)。

`scripts/dev/generate_rpc.py` 使用固定 `grpcio-tools==1.62.3` 生成共享通信代码，以兼容官方模型的 protobuf 4.25 和控制面的 protobuf 7；两个原始 `.proto` 及序列化描述符身份均未改变。不要直接使用控制面较新的 protoc 覆盖生成文件，否则会强制旧模型环境升级依赖。
