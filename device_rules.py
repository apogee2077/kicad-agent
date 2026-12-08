"""显式参考电路契约；补充 KiCad 简化符号未标注的复用功能。

ATmega328P 的 SPI/USART 端口功能：厂商数据手册的端口复用、SPI、USART 和串行编程章节。
https://content.arduino.cc/assets/ATmega328P_Datasheet.pdf
按端口名从真实 KiCad 引脚表取封装引脚号，不把 TQFP 脚号套到 DIP 上。
这些是 atmega328p_minimal 参考任务的约束，不是所有电路的通用规律。
"""
from __future__ import annotations

import re

ATMEGA_SYMBOL = ("MCU_Microchip_ATmega", "ATmega328P-P")
PORT_FUNCTIONS = {"PB3": "MOSI", "PB4": "MISO", "PB5": "SCK", "PD0": "RXD", "PD1": "TXD"}
PROFILES = ("atmega328p_minimal",)


def port_functions(lib: str, symbol: str, pins: dict[str, str]) -> dict[str, str]:
    if (lib, symbol) != ATMEGA_SYMBOL:
        return {}
    return {number: PORT_FUNCTIONS[name] for number, name in pins.items() if name in PORT_FUNCTIONS}


def check_reference_design(data: dict, pin_table: dict[str, dict[str, str]]) -> list[str]:
    profile = data.get("meta", {}).get("validation_profile")
    if not profile:
        return []
    if profile not in PROFILES:
        return [f"未知 validation_profile: {profile}"]
    bom = data.get("bom", [])
    mcus = [c for c in bom if (c.get("lib"), c.get("symbol")) == ATMEGA_SYMBOL]
    if len(mcus) != 1:
        return ["atmega328p_minimal 契约要求恰好一个 ATmega328P-P，不能用其他封装或主控代替"]
    ref = mcus[0]["ref"]
    pins = pin_table.get(ref, {})
    mapping = {node: net["name"] for net in data["nets"] for node in net["nodes"]}
    errors = []

    def mcu_pin(port):
        matches = [f"{ref}.{n}" for n, name in pins.items()
                   if port in re.split(r"[/~{}]+", name)]
        if len(matches) != 1:
            errors.append(f"无法从 {ref} 的真实符号中唯一定位 {port}")
            return ""
        return matches[0]

    def same(a, b, label):
        if not a or a not in mapping or b not in mapping or mapping[a] != mapping[b]:
            errors.append(f"参考契约 {label}: {a} 必须与 {b} 同网；实际分别为 "
                          f"{mapping.get(a, '未连接')} / {mapping.get(b, '未连接')}。请修正接线，不能仅修改断言")

    isp = [c for c in bom if (c.get("lib"), c.get("symbol")) == ("Connector", "AVR-ISP-6")]
    if len(isp) != 1:
        errors.append("参考契约要求恰好一个 Connector:AVR-ISP-6 标准 ISP 接口")
    else:
        header = isp[0]["ref"]
        for hpin, port in {"1": "PB4", "2": "VCC", "3": "PB5", "4": "PB3", "5": "PC6", "6": "GND"}.items():
            # GND 在 DIP 符号中有两个，接口需要与两个地脚的公共地网相连。
            target = f"{ref}.8" if port == "GND" else mcu_pin(port)
            same(f"{header}.{hpin}", target, f"ISP {PORT_FUNCTIONS.get(port, port)}")

    supply, ground, reset = mapping.get(mcu_pin("VCC")), mapping.get(f"{ref}.8"), mapping.get(mcu_pin("PC6"))
    same(mcu_pin("AVCC"), mcu_pin("VCC"), "AVCC 直接供电")
    same(f"{ref}.22", f"{ref}.8", "共同地")

    def bridges(item, a, b):
        first, second = mapping.get(f"{item['ref']}.1"), mapping.get(f"{item['ref']}.2")
        return a is not None and b is not None and a != b and {first, second} == {a, b}

    caps = [c for c in bom if c.get("lib") == "Device" and c.get("symbol") in {"C", "C_Small"}]
    if len([c for c in caps if bridges(c, supply, ground)]) < 2:
        errors.append("参考契约 VCC/AVCC 去耦: 电源与地之间至少需要两个去耦电容")
    if not any(bridges(c, mapping.get(mcu_pin("AREF")), ground) for c in caps):
        errors.append("参考契约 AREF: AREF 必须通过独立电容接地")
    resistors = [c for c in bom if c.get("lib") == "Device" and c.get("symbol") in {"R", "R_Small"}]
    if not any(bridges(r, reset, supply) for r in resistors):
        errors.append("参考契约 RESET: 复位脚必须通过电阻上拉到 VCC")
    if not any(bridges(c, reset, ground) for c in bom if c.get("lib") == "Switch" and c.get("symbol") == "SW_Push"):
        errors.append("参考契约 RESET: 复位按键必须连接复位网与地")
    xtal1, xtal2 = mapping.get(mcu_pin("PB6")), mapping.get(mcu_pin("PB7"))
    crystals = [c for c in bom if c.get("lib") == "Device" and c.get("symbol") in {"Crystal", "Crystal_GND2"}]
    if not any(bridges(c, xtal1, xtal2) for c in crystals):
        errors.append("参考契约时钟: 晶振必须跨接 XTAL1/PB6 与 XTAL2/PB7")
    for net, label in ((xtal1, "XTAL1"), (xtal2, "XTAL2")):
        if not any(bridges(c, net, ground) for c in caps):
            errors.append(f"参考契约时钟: {label} 必须通过负载电容接地")
    uart = [c for c in bom if (c.get("lib"), c.get("symbol")) == ("Connector_Generic", "Conn_01x04")]
    tx, rx = mapping.get(mcu_pin("PD1")), mapping.get(mcu_pin("PD0"))
    if not all((supply, ground, tx, rx)) or len({supply, ground, tx, rx}) != 4 or not any(
        {mapping.get(f"{c['ref']}.{pin}") for pin in ("1", "2", "3", "4")} == {supply, ground, tx, rx} for c in uart
    ):
        errors.append("参考契约 UART: 四针接口必须分别引出 VCC、GND、PD1/TXD 和 PD0/RXD")
    return errors
