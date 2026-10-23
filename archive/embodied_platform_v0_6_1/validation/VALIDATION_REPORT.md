# 验证报告｜0.6.1

日期：2026-10-22。当前最终交付在临时目录恢复后重新执行；以下均为本轮记录，不复用先前计数。范围是CPU合同、Mock和真实本机HTTP/gRPC，不是生产验收。

|检查|结果|
|---|---|
|完整pytest|198 passed；0 failed/error/skipped。新增打包测试50项|
|HTTP|35路径、37操作；路径集合与0.6一致|
|JSON Schema|31份，含新增GeneratorInstallation/GeneratorBuildManifest|
|Protobuf|两份proto文件与0.6字节相同；无新增RPC/字段号|
|打包准入|错版/方法不匹配拒绝且不创建Job；重复release身份冲突拒绝发布|
|库存/入口|纯评测空库存、缺包、多装、重复入口、错版本/目标、选择性加载|
|构建材料|合成wheel测试文件的摘要/元数据/入口校验；完整lock不能覆盖核心包版本或哈希|
|网络回归|HTTP评测、训练Reset/Step、两个可移植MOCK绑定示例退出0|
|独立策略进程|真实loopback gRPC，toy环境3步；重放动作一致|
|文档|18页DOCX渲染并逐页检查；不交付内部PNG|

## 未执行的验证

未构建真实生成器wheelhouse或环境/策略镜像；未运行三后端机器人生成；没有真实模型、GPU、K8s、PostgreSQL、生产身份/TLS或签名SBOM测试。官方protoc与跨语言互通未执行；沿用受限descriptor工具用于Mock。entrypoint和Dockerfile是工程模板，生产Worker整合及真实质量验收仍由工作包完成。

原0.6证据存validation/baseline_0_6/，仅作历史记录。当前junit.xml、pytest.log、network_demos.json、remote_policy_demo.json为当前执行证据；示例运行时/包摘要是MOCK占位，不得作为真实生成能力发布。
