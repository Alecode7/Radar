# MRS6130 / W803 双芯片睡眠雷达

当前联调主线：**W803 P2 FieldDiag + RS6130 V30 CALREF DIAG**。协议文档 V2.2，线协议 RSP 1.1，业务修订 D0.10（29 类请求、5 类主动上报）。RS6130 负责采样、在床判定和呼吸处理；W803 负责心率估计、监护状态和产品串口；电脑端展示和记录设备结果。

| 入口 | 用途 |
| --- | --- |
| [串口协议 V2.2](docs/protocol-v2.2/MRS6130串口通信协议_V2.2.md) / [报文示例](docs/protocol-v2.2/协议报文示例.json) | 六针接线、自检、自动监护、启停和串口交互；示例为仿真数据 |
| [W803 FieldDiag](w803_protocol_p2_fielddiag/) / [主板 C 参考](w803_protocol_p2_fielddiag/protocol/reference/) | 心率、产品协议、启动控制、安装目标诊断和双芯片版本查询 |
| [RS6130 V30 定制文件](radar_v30_fielddiag/README.md) | 雷达采集、呼吸、在床和三路补偿来源诊断 |
| [波形上位机](host_app_p2_waveform/p2_waveform_app.py) / [客户演示界面](host_app_customer/customer_monitor.py) | 02 口原始波形调试；客户界面使用六针产品口 |

## 运行与验证

从仓库根目录安装上位机依赖：`python -m pip install -r host_app_p2_waveform/requirements.txt`（Python 需带 Tkinter）。波形窗口运行 `python -B host_app_p2_waveform/p2_waveform_app.py`；客户界面运行 `python -B host_app_customer/customer_monitor.py`。客户界面可以实时连接模块；实录回放所需的本地采集文件不随仓库提供。



六针产品口使用 115200 8N1、3.3 V TTL，对外提供自检、监护结果和配置控制；02 调试口用于文本流和原始 IQ，六针产品协议不提供原始 IQ。自检和配置可运行 `python w803_protocol_p2_fielddiag/Host/protocol_gui.py`，先安装同目录 `requirements.txt`。

[W803 心率核心](w803_protocol_p2_fielddiag/Algorithm/heart_rate_core.c)按三天线 IQ 的真实时间戳计算；频谱采用双精度沿频率递推，每 16 点重算旋转起点。候选还需通过天线一致性、呼吸谐波和历史确认条件，才成为新接受值。PC 界面显示模块结果。保活和保持值不会生成新测量。协议列明功能量程和无值语义。

W803 构建需要厂商 WM IoT SDK 和目标工具链，默认查找 `w803_sdk/wm_iot_sdk`，也可设置 `SDK_PATH`。Windows 上可运行 `w803_protocol_p2_fielddiag/tools/build_protocol_native.cmd` 和 `build_runtime_native.cmd` 后，再执行 `python -B -m unittest discover -s w803_protocol_p2_fielddiag/tests` 运行离线回归。P1/V29 及[原构建说明](docs/build-and-verification.md)保留供历史对照。

V2.2 为联调版。历史实板已检查自检、版本、补偿来源、目标诊断及在床出值、离床清值；完整床区覆盖、长期运行和同期参考准确度仍待验证。代码和协议不用于医疗诊断。公开仓库不分发完整厂商 SDK、安装包、烧录镜像、内部日志或人体 IQ；配套固件通过独立交付包提供。
