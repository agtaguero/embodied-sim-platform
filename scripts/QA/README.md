# 独立策略对照工具

`_pi05_common.py` 提供有界数组通信、源文件核验和轨迹比较，仍被当前 LIBERO/RoboCasa
策略对照脚本使用。CPU 回归为 `tests/models/test_pi05_reference_qa.py`。

本目录的 pi05_reference、pi05_reference_policy、pi05_capture_initial_input 和
pi05_policy_diagnostic 是固定旧协议的诊断工具，需要与其合同匹配的基线输入；
默认历史运行已退役，不能直接按旧默认路径运行或作为新版 LIBERO 原生资格。
历史结果通过 Git 查阅，无当前消费者的报告不继续保留在工作树。

当前原生评测对照从 `scripts/validation/` 的对应基准工具进入，先核对固定输入、
运行环境和参数，在独立输出目录执行；GPU 工作须协调设备。
实际准入与重测边界见[工程状态](../../docs/status.md)。
