# RS6130 V30 CALREF DIAG

本目录是 RS6x/7x mmWave SDK V2.0.6 的定制覆盖层。请准备配套厂商 SDK、CDK 和工具链，并在副本上操作。仓库中的 `sdk/` 子目录只包含定制文件，不能单独构建。

1. 把完整 `psdf_sdk` 的内容放到本目录的 `sdk/` 下，同时保留本目录已经提供的 V30 定制文件。`build_radar.ps1` 默认把 `sdk/` 作为 SDK 根目录。
2. 从仓库的 `radar_protocol_v29/sdk/` 复制以下三个文件到 SDK 副本中的对应路径：
   - `subsys/mmw/mmw_cmd/src/mmw_shell.c`
   - `subsys/mmw/mmw_cmd_sleep/src/mmw_report.c`
   - `subsys/shell/letter_shell/src/shell_port.c`
3. 回到仓库根目录，执行 `git apply --check --ignore-space-change --unidiff-zero --directory=radar_v30_fielddiag/sdk radar_v30_fielddiag/v29-to-v30-sdk.patch`，通过后去掉 `--check` 应用补丁。再用同一命令将最后的补丁路径换成 `radar_v30_fielddiag/calibration-sdk.patch`，先检查，再应用。
4. 将本目录的 `packet_main_safe.py` 复制到 SDK 的 `tools/scripts/image_packet/`，检查 `build_radar.ps1` 中 CDK、RISC-V 工具链和 Python 路径，以及 `build-safe.mk` 中 `ToolchainPath`。路径匹配后运行 `build_radar.ps1`。脚本沿用本项目的 SDK 构建环境和预置对象；若缺少 `Obj/src_hal_board.o` 或 `Obj/utils_version.o`，先用配套 CDK 工程准备构建环境。

公开目录不含烧录镜像；协议文档列出配套镜像名。
