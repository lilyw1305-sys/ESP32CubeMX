# ESP32CubeMX

**在接线前规划 ESP32 引脚，检查外设冲突，生成 ESP-IDF v6.1 工程。**

ESP32CubeMX 是一款中文桌面工具。选好芯片或模组后，你可以在封装图上分配信号，在左侧调整外设参数，随时查看诊断结果和即将生成的 C 代码。规划引脚时无需连接开发板。

**[下载 Windows x64 免安装版](https://github.com/lilyw1305-sys/ESP32CubeMX/releases/latest)** · [从源码运行](#从源码运行) · [创建第一个工程](#创建第一个工程) · [支持的硬件](#支持的硬件)

![ESP32-S3-WROOM-1 引脚规划界面，左侧设置 UART1，底部列出已分配的引脚和路由](screenshots/pinout.png)

*图中使用 ESP32-S3-WROOM-1 N16R8。UART1 通过 IO_MUX 直连 GPIO17 和 GPIO18，I²C 信号通过 GPIO Matrix 路由到 GPIO8 和 GPIO9。*

## 主要功能

| 任务 | 可以做什么 |
| --- | --- |
| 规划引脚 | 切换芯片与模组视图，搜索 GPIO，区分直连、矩阵路由和固定模拟通道。为引脚添加标签、锁定分配，导出 CSV 或 Markdown 引脚表。 |
| 配置外设 | 按芯片能力显示 UART、I²C、SPI、ADC、PWM、RMT、I²S、TWAI 等实例及 DMA 选项。分别设置 Wi-Fi STA 和 AP 凭据。 |
| 检查冲突 | 实时检查 Flash 和 PSRAM 保留脚、启动绑带、仅输入引脚、默认控制台占用、USB 共享 PHY 和 DMA 资源预算。 |
| 分配 Flash | 从单应用、双 OTA 等预设开始编辑分区，检查地址对齐、重叠和容量，生成 `partitions.csv`。 |
| 管理组件 | 离线浏览精选组件，按目标芯片筛选，也可主动在线检索。选择依赖后预览 `main/idf_component.yml`。 |
| 生成工程 | 预览 C 源码、头文件、CMake 配置和 `sdkconfig.defaults`。再次生成时保留指定用户代码区。 |

## Windows 免安装版

在 [GitHub Releases](https://github.com/lilyw1305-sys/ESP32CubeMX/releases) 的 **Assets** 中下载文件名以 `Windows-x64.exe` 结尾的程序，双击即可启动。程序已包含 Python、Qt、芯片数据库和代码模板，无需另装 Python 或运行安装向导。

首次启动时，程序会把运行文件解压到临时目录，可能需要等待几秒。规划引脚和生成工程无需安装 ESP-IDF，编译导出的工程需要 [ESP-IDF v6.1](https://docs.espressif.com/projects/esp-idf/en/v6.1/esp32/get-started/index.html)。

## 从源码运行

需要 **Python 3.12 或更高版本**。推荐在虚拟环境中安装，pip 会自动安装 PySide6、Pydantic 和 Jinja2。

先获取源码。也可以在 GitHub 点击 **Code → Download ZIP**，解压后进入含有 `pyproject.toml` 的目录。

```sh
git clone https://github.com/lilyw1305-sys/ESP32CubeMX.git
cd ESP32CubeMX
```

### Windows PowerShell

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe -m esp32cubemx
```

### Linux 和 macOS

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/python -m esp32cubemx
```

以后启动时只需在同一目录运行对应的最后一行。更新源码后，重新执行安装命令即可。

## 创建第一个工程

下面用 **ESP32-S3-WROOM-1 N16R8** 配置一个 115200 波特率的 UART1 串口。

<p align="center"><img src="screenshots/welcome.png" width="620" alt="欢迎页上的新建工程、打开工程和六款芯片快捷入口"></p>

1. 点击 **新建工程**，选择模组、型号及变体，将工程命名为 `sensor_hub`。工程名可使用英文字母、数字、下划线和连字符，以字母或下划线开头。
2. 在画布上右键点击 **IO17**，从 **IO_MUX 直连** 中选择 `UART1_TX`。再把 **IO18** 设为 `UART1_RX`。
3. 在左侧选择 **UART1**，确认波特率为 `115200`。打开 **引脚总表** 核对分配，再到 **DRC 诊断** 排除错误并检查警告。
4. 按 **Ctrl+S** 保存 `sensor_hub.esp32mx`。要继续修改配置，重新打开这个文件即可。
5. 打开 **代码预览**，检查 `main/esp32mx_periph.c` 中的串口初始化。点击 **生成代码 (ESP-IDF v6.1)**，首次导出时选择一个空目录。
6. 在已激活 ESP-IDF v6.1 的终端中，进入导出目录，确认当前目录包含顶层 `CMakeLists.txt`，然后运行 `idf.py build`。

![代码预览显示外设初始化函数、驱动组件依赖和 USER CODE 标记](screenshots/preview.png)

需要在生成文件中添加业务逻辑时，将代码写在匹配的 `USER CODE BEGIN` 和 `USER CODE END` 标记之间，并保留标记。区块外的修改可能在重新生成时被覆盖。

### 配置双 OTA 分区

在 **分区表** 中选择 **双 OTA + LittleFS**，点击 **套用预设**。上方容量条显示两个应用槽和文件系统的占用。导出前核对实际 Flash 容量，并确认每个应用槽都能容纳固件。

![16 MB Flash 的双 OTA 加 LittleFS 分区，两个应用槽各为 3 MB](screenshots/partitions.png)

## 支持的硬件

| 芯片 | 内置模组 |
| --- | --- |
| ESP32 | ESP32-WROOM-32 |
| ESP32-C3 | ESP32-C3-MINI-1 |
| ESP32-C5 | ESP32-C5-WROOM-1 |
| ESP32-C6 | ESP32-C6-WROOM-1 |
| ESP32-C61 | ESP32-C61-WROOM-1 |
| ESP32-S3 | ESP32-S3-WROOM-1 |
| ESP32-P4 | 仅芯片视图 |
| ESP32-S31（预览） | ESP32-S31-WROOM-1 |

ESP32-S31 需要使用 `idf.py --preview build`。生成结果取决于目标芯片和已启用的外设。USB OTG、显示、摄像头等配置提供引脚或初始化提示，以太网仍需按开发板配置 PHY 和时钟。上板前请核对模组规格和开发板原理图。

新增两款的可复现样例：[ESP32-C5 双路 CAN FD](examples/esp32c5/README.md) · [ESP32-C61 传感器节点](examples/esp32c61/README.md)。

> **分享工程前请检查 Wi-Fi 凭据。** `.esp32mx` 和生成的 C 文件可能包含明文密码。请先替换为示例值，再上传或发送给他人。

## 许可证

ESP32CubeMX 采用 [MIT 许可证](LICENSE)。第三方依赖及所选 ESP-IDF 组件遵循各自的许可证。

本项目由社区独立开发，与 Espressif Systems 和 STMicroelectronics 无隶属关系。
