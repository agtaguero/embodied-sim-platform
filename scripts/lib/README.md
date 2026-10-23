# 共用脚本函数

`project_root.sh` 的 `sim_platform_root <script-path>` 解析脚本软链接，再向上查找
`.sim-platform-root` 标记；也支持以同时包含 `local_platform/` 和 `scripts/` 的目录定位项目根。
函数只读取目录，不切换调用方的工作目录。
