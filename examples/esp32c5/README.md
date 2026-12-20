# ESP32-C5-WROOM-1-N16R8：双路 CAN FD 工程

用 ESP32CubeMX 的「文件 → 打开工程」打开 `c5_dual_twai_fd.esp32mx`。引脚图应显示四个 GPIO，DRC 不应报告错误或警告。这个示例只初始化两路片上 TWAI 控制器，不发送或转发报文。

| 控制器 | TX（模组焊盘） | RX（模组焊盘） | 仲裁段 | 数据段 |
| --- | --- | --- | --- | --- |
| TWAI0 | GPIO6（8） | GPIO8（10） | 500 kbit/s | 5 Mbit/s |
| TWAI1 | GPIO9（11） | GPIO10（12） | 500 kbit/s | 5 Mbit/s |

**导出并编译：** 在「文件 → 生成代码 (ESP-IDF v6.1)」选择空目录，或在安装本仓库 Python 依赖后从仓库根目录运行：

```sh
python scripts/export_example.py examples/esp32c5/c5_dual_twai_fd.esp32mx out/c5
cd out/c5
# 在已激活 ESP-IDF v6.1 的终端中
idf.py build
```

工程目标是 `esp32c5`，Flash 为 16 MB、Quad PSRAM 为 8 MB，保留 GPIO13/14 用于 USB Serial/JTAG。上表是模组焊盘号，实际开发板排针可能不同。编译可检验驱动 API 及 SDK 配置，不会烧录。要进行总线收发测试，两路分别需要支持 CAN FD 的外部收发器；不要将逻辑 GPIO 直接接 CANH/CANL。

资料：[ESP32-C5-WROOM-1/1U 规格书（表 1-1、3-1）](https://www.espressif.com/sites/default/files/documentation/esp32-c5-wroom-1_wroom-1u_datasheet_en.pdf) · [ESP-IDF v6.1 C5 TWAI 驱动](https://docs.espressif.com/projects/esp-idf/en/v6.1/esp32c5/api-reference/peripherals/twai.html)
