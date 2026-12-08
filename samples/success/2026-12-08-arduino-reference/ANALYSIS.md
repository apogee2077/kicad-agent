# Arduino 最小系统：真实生成 + 独立参考契约

2026-12-08；`qwen-plus`、temperature=0、KiCad 10.0.8。
输入为外部稳压 5V、ATmega328P-P、16MHz 晶振与负载电容、复位上拉与按键、
VCC/AVCC/AREF 去耦、AVR ISP 和四针 UART；不含 USB 转串口、稳压器和 LED。
这比早期笼统的“Arduino 最小系统板”需求更明确，不能与历史五轮简单合并为成功率统计。

- BOM 与连接各一次请求，11 个真实器件、11 个网络、39 个连接节点；运行 50.564 秒。
- 模型用 `pin_nets` 输出；代码聚合为 `design.json` 的兼容 `nets`。
- 显式 `atmega328p_minimal` 契约检查 ISP、时钟、复位、去耦和 UART；检查不依赖模型是否主动声明断言。
- 结构/语义/参考契约、模型断言及导出网表的连通性分区比对通过。
- 最终 `design-erc.json`：0 error / 2 warning；两条都是封装库链接问题（晶振与复位按键），尚未修复。

ISP 连接为 MOSI→U1.17/PB3、MISO→U1.18/PB4、SCK→U1.19/PB5，已核对。
UART 引出 U1.3/PD1/TXD 和 U1.2/PD0/RXD。
未验证仿真、熔丝位/固件、实物启动、PCB DRC、KiCad 8 实机或跨需求稳定性。

`run.json` 如实记录基准代码提交及 dirty 状态：实验在本轮工作树编码期间运行，
不是对旧提交原样运行。源代码随同这批样例提交，不将单次成功外推为通用电路生成能力。
