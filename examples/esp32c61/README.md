# ESP32-C61 传感器接口示例

目标为 **ESP32-C61-WROOM-1-N8R2**（8 MB Flash / 2 MB Quad PSRAM）。用 ESP32CubeMX 的「文件 → 打开」选择 `c61_sensor_hub.esp32mx`，在引脚图中查看分配、运行诊断，再生成代码。只初始化外设，不会读取传感器数据。GPIO 号与模组物理焊盘编号不同。

| 用途 | GPIO | WROOM-1 焊盘 |
| --- | --- | --- |
| 模拟输入 ADC1_CH0 | 1 | 9 |
| 传感器串口 UART2 TX / RX | 22 / 23 | 20 / 21 |
| LED PWM（1 kHz，25%） | 24 | 23 |
| I²C0 SDA / SCL | 25 / 26 | 16 / 17 |
| 保留的 USB Serial/JTAG D− / D+ | 12 / 13 | 13 / 14 |

焊盘 12 在这款带 PSRAM 的模组上不可用；它并非 GPIO12。示例不占用绑带脚或 Flash/PSRAM 总线。表中是应用示例的规划，不是对某款开发板板载器件的描述。

在仓库根目录、已安装本项目的 Python 环境下，可用相同生成器复现（输出目录需为空或不存在）：

```sh
python scripts/export_example.py examples/esp32c61/c61_sensor_hub.esp32mx out/c61_sensor_hub
```

在已激活 **ESP-IDF v6.1** 的终端编译，仅需：

```sh
cd out/c61_sensor_hub
idf.py build
```

验收项：导出无诊断错误，`build/project_description.json` 的 `target` 为 `esp32c61`，并生成 `build/c61_sensor_hub.bin`。如需核对实际生效的设置，还可查看 `sdkconfig` 的 160 MHz、8 MB Flash、Quad PSRAM 与 USB Serial/JTAG 控制台项。该流程不连接或写入硬件。

依据：[ESP32-C61 系列数据手册](https://www.espressif.com/sites/default/files/documentation/esp32-c61_datasheet_en.pdf)、[ESP32-C61-WROOM-1/1U 数据手册：模组对比、引脚定义与备注](https://www.espressif.com/sites/default/files/documentation/esp32-c61-wroom-1_wroom-1u_datasheet_en.pdf)、[ESP-IDF v6.1 C61 SoC 能力表](https://github.com/espressif/esp-idf/blob/v6.1/components/soc/esp32c61/include/soc/soc_caps.h)。
