# LIBERO 回放镜像干净构建核验

2026-11-27，北京时间。固定源码 `d5572ecfa485685925613d7499e628fdf79bcef9`，
在独立干净工作树使用标准 `scripts/dev/build_capability_image.py native` 和
`config/runtime-specs/libero/generation-image-build.json` 完成冷构建。
R-79 所推断的 `invalid command 'bdist_wheel'` 在此固定组合上未复现；本轮无需修改安装代码。
本文件保留构建阶段身份和证据；后续正式新候选已完成同digest的原生回放、质检及官方导出，
新task/Job/Pod和版本见[第二轮交付表](workstation-launch-20261127.md)。构建/import本身不计原生episode。

| 检查 | 状态 | 证据 |
| --- | --- | --- |
| 干净源码标准冷构建 | 已通过 | 242.305 秒，`layers_disabled=true`。只有固定基础镜像的 FROM 显示 CACHED；系统安装、Python 依赖安装、源码 editable 安装和验证均实际执行。 |
| 源码 editable 安装 | 已通过 | `--network=none ... install_native.py --install-sources` 实际构建并安装 `libero 0.1.0`；随后 `--verify-sources` 成功。 |
| `bdist_wheel` 与运行时 | 已通过 | 目标 generation-libero 环境实际导入 `setuptools.command.bdist_wheel`。pip 23.0.1、setuptools 79.0.1、MuJoCo 2.3.7、Torch 2.2.2+cpu。 |
| 内部 Registry 发布 | 已通过 | 新唯一 tag 与按摘要读取的 manifest 完全相同，config 中源码 revision 与固定提交相同。保留旧 tag 和镜像。 |
| K3s 按摘要拉取和启动 | 已通过 | 新镜像拉取 15.634 秒，1,031,035,150 字节；一次性 Job 成功，退出码 0，CUDA 设备数 0。 |
| 新镜像原生回放、质检和 LeRobot 官方读回 | 已通过 | 本文件记录时尚待验；后续Chrome新freeze后执行N1和D3，真实身份及官方导出见第二轮交付表，未复用旧镜像资格。 |

基础镜像为
`docker.io/library/python@sha256:5be5aaecb962a41567bc8041f1e9e3432cb085b037fe057f9a562630b2e4b370`。
运行时锁 SHA-256 为 `b616019a735e72aee73b39a58fe80370afa72ced5448aa4e725243697c0c835e`，
官方 LIBERO 源提交为 `8f1084e3132a39270c3a13ebe37270a43ece2a01`。
使用已有下载材料和 BuildKit 下载缓存，不将成品层命中作为安装证据。

新镜像：

```text
registry.sim-platform.internal:15445/workstation/libero-suite-replay@sha256:fbb6b8d6c9950ccbcf4c51106b0b707874ad885326fe185b7d9416ca066dd444
```

写入 tag 为 `workstation/libero-suite-replay:d5572ecfa485-fbb6b8d6c995`。
宿主 Docker 的 reader 域名解析未配置，初次直接 pull 在 DNS 阶段失败；未跳过 TLS。
随后通过现有 K3s 节点的已配置 Registry 路径完成真实按摘要拉取。

独立探针命名空间 `sim-round2-libero-build`，Job UID
`ec49487a-d77d-4913-8c7b-f0ce8b61e7a5`，Pod UID
`f570f7b1-75ae-40fa-a06e-8169fbef561a`，节点 `k3d-sim-workstation-server-0`。
探针回执封存后已按 namespace/Pod UID 核对并删除该专用命名空间，确认无残留；所有镜像保留。
该探针明确申请并限制 1 CPU、1 GiB 内存、128 MiB 暂存，使用非 root、只读根文件系统、
无 ServiceAccount token 和全隔离 NetworkPolicy。它只验证镜像与库，不计作原生 episode。

## 最终候选回放步骤

1. 从实时 Helm 配置的完整 profiles 列表中，仅替换 `registered-libero-replay` 的 image。
   Helm 会整体替换数组，不可传入只有一个 profile 的列表。
   保留 2 CPU、6 GiB 内存、4 GiB 暂存、CPU runtime、原源数据绑定及全部超时预算。
2. 本轮只读快照中旧 profile SHA-256 为
   `3b78418ee931a8dcaf3e810282a5e433f75f4e655563504099bfb68938398ff3`；
   只换上述 image 后为
   `767723f39578dcf39f77746677b70f233f0da297d7f998190fbbe0adaf77d5d6`。
   若最终配置还有其他变化，以最终重新计算并冻结的身份为准。
3. 正式网页为 `libero.libero_90.KITCHEN_SCENE5_close_the_top_drawer_of_the_cabinet.source_replay.v1`
   创建新的 `NATIVE_VALIDATION`，1 个目标 episode、1 个候选、seed 42、最多 1,000 步、
   600 秒、64 MiB 输出预算，TRAIN 划分。该步骤产生新的 `generation.freeze` 与计划，
   不改写或重用旧计划的镜像字段。
4. 核对真实 Worker 的新镜像、profile、Job/Pod UID，原生成功轨迹、质检、T+1 观测，
   llvmpipe 渲染身份和 CUDA 设备数 0。网页对该原作业完成官方 LeRobot 验收，
   核对导出 Worker 的实现身份、官方写入/读回、精确对象版本和网页读取。
   这份新数据和导出随后纳入最终联合恢复点。

源数据仍为正式项目的 `artifact://default/c6278c99-b6c9-4709-be48-32e06a8ea909@1`，
清单 SHA-256 `25615afef1874efca3f1d02e1a38f765231360e21eb178f7b1060ad80465590b`，
973 个文件、812,418,600 展开字节。对应 ZIP VersionId
`67146345ee5604e94429c9751535f954`，398,196,915 字节，内容 SHA-256
`621655b2d0e203d3c62af6a06fb017cee82d74b1d24efd1b704963bed23e9151`。

工作站原始证据位于
`.local-data/maintenance/round2-20261127/libero-build/`：
`baseline-receipt.json`、`baseline-build.log`、`registry-readback.json`、
`registry-push.log`、`registry-pull.log`、`k3s-image-probe.json`、
`k3s-image-probe.log`、`probe-cleanup.json` 和 `candidate-profile-plan.json`。
该目录中的脚本保存发布、读回及候选配置核对过程。正式 profile 没有被本构建检查修改；后续正式部署和执行单列于交付表。

参见[执行与镜像合同](../guides/kubernetes-execution.md)和
[首轮工作站验收](workstation-launch-20261126.md)。
