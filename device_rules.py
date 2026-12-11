"""显式参考电路契约；补充 KiCad 简化符号未标注的复用功能。

ATmega328P 的 SPI/USART 端口功能：厂商数据手册的端口复用、SPI、USART 和串行编程章节。
https://content.arduino.cc/assets/ATmega328P_Datasheet.pdf
按端口名从真实 KiCad 引脚表取封装引脚号，不把 TQFP 脚号套到 DIP 上。
这些是 atmega328p_minimal 参考任务的约束，不是所有电路的通用规律。
"""
from __future__ import annotations

import re

ATMEGA_SYMBOL = ("MCU_Microchip_ATmega", "ATmega328P-P")
ATMEGA_SYMBOLS = {ATMEGA_SYMBOL, ("MCU_Microchip_ATmega", "ATmega328P-A")}
PORT_FUNCTIONS = {"PB3": "MOSI", "PB4": "MISO", "PB5": "SCK", "PD0": "RXD", "PD1": "TXD",
                  "PB6": "XTAL1", "PB7": "XTAL2"}
EXTERNAL_5V_PROFILE = "atmega328p_external_5v"
USB_5V_PROFILE = "atmega328p_usb_5v_ch340c"
EXTERNAL_USB_PROFILE = "atmega328p_external_5v_usb_download"
PROFILES = ("atmega328p_minimal", EXTERNAL_5V_PROFILE, USB_5V_PROFILE, EXTERNAL_USB_PROFILE)
CH340_USB_UART = {("Interface_USB", "CH340G"), ("Interface_USB", "CH340C")}
# Relay.kicad_sym 的 SANYOU_SRD_Form_C 图形有线圈与静态触点位置，五个引脚名为空。
SRD_FORM_C_PINS = {"1": "COM", "2": "COIL", "3": "NO", "4": "NC", "5": "COIL"}
SPDT_PINS = {"11": "COM", "12": "NC", "14": "NO", "A1": "COIL", "A2": "COIL"}
SRD_FORM_C_FOOTPRINT = "Relay_THT:Relay_SPDT_SANYOU_SRD_Series_Form_C"
SRD_FORM_C_SYMBOL = "SANYOU_SRD_Form_C"


def normalize_srd_bom_item(item) -> None:
    if (item.lib == "Relay" and item.value.strip().upper() == "SRD-05VDC-SL-C"
            and item.symbol in {"Relay_SPDT", SRD_FORM_C_SYMBOL}
            and item.footprint in {"", SRD_FORM_C_FOOTPRINT, "Relay_THT:Relay_SPDT_Songle_SRD"}):
        item.symbol = SRD_FORM_C_SYMBOL
        item.footprint = SRD_FORM_C_FOOTPRINT


def symbol_pin_functions(lib: str, symbol: str, pins: dict[str, str]) -> dict[str, str]:
    if (lib, symbol) == ("Relay", SRD_FORM_C_SYMBOL) and pins.keys() == SRD_FORM_C_PINS.keys():
        return SRD_FORM_C_PINS
    if (lib, symbol) == ("Relay", "Relay_SPDT") and pins.keys() == SPDT_PINS.keys():
        return SPDT_PINS
    return {}


def port_functions(lib: str, symbol: str, pins: dict[str, str]) -> dict[str, str]:
    if (lib, symbol) not in ATMEGA_SYMBOLS:
        return {}
    return {number: PORT_FUNCTIONS[token] for number, name in pins.items()
            for token in re.split(r"[/~{}]+", name) if token in PORT_FUNCTIONS}


def check_device_topology(data: dict, pin_table: dict[str, dict[str, str]]) -> list[str]:
    """保守的器件契约：被放入 BOM 的晶振须接线，显式 ISP 必须接实际 SPI 端口。

    不依赖网络名，也不自动启用 Arduino 示例模板；无法唯一定位主控时不猜测。
    """
    bom = data.get("bom", [])
    mapping = {node: net["name"] for net in data.get("nets", []) for node in net["nodes"]}
    errors = []
    errors.extend(check_component_selection(bom))
    for item in bom:
        if item.get("lib") != "Regulator_Linear":
            continue
        for number, name in pin_table.get(item["ref"], {}).items():
            if name.upper() == "ADJ" and f"{item['ref']}.{number}" not in mapping:
                errors.append(f"稳压器调节脚悬空: {item['ref']}.{number} (ADJ) 必须按可调稳压器方案连接反馈网络；"
                              "若器件为固定输出型号，应选择匹配的固定输出符号并接好 GND")
    crystals = [c for c in bom if c.get("lib") == "Device" and c.get("symbol") in {"Crystal", "Crystal_GND2"}]
    for crystal in crystals:
        ref = crystal["ref"]
        a, b = mapping.get(f"{ref}.1"), mapping.get(f"{ref}.2")
        if a is None or b is None or a == b:
            errors.append(f"晶振连接错误: {ref}.1 / {ref}.2 必须接到两个不同网络，"
                          "不能悬空、标 no_connect 或短接；外接晶振两端应分别接振荡器两端")
    mcus = [c for c in bom if (c.get("lib"), c.get("symbol")) in ATMEGA_SYMBOLS]
    errors.extend(check_ch340_connections(bom, mapping, pin_table, mcus))
    if len(mcus) != 1:
        return errors
    mcu = mcus[0]
    ref = mcu["ref"]
    pins = pin_table.get(ref, {})
    ports = {token: f"{ref}.{number}" for number, name in pins.items()
             for token in re.split(r"[/~{}]+", name) if token}
    # AVR 的标准晶振端口在 KiCad 中简写为 PB6/PB7；按当前封装查号。
    oscillator = [mapping.get(ports.get(p)) for p in ("PB6", "PB7")]
    if len(crystals) == 1 and all(p in ports for p in ("PB6", "PB7")):
        crystal = crystals[0]["ref"]
        electrode = [mapping.get(f"{crystal}.{p}") for p in ("1", "2")]
        if (not all(oscillator) or len(set(oscillator)) != 2
                or set(electrode) != set(oscillator)):
            errors.append(f"ATmega328P 外部晶振: {crystal} 两端须分别连接 "
                          f"{ports['PB6']} (PB6/XTAL1) 与 {ports['PB7']} (PB7/XTAL2)，"
                          "不能将 XTAL1 与 XTAL2 合成同网，也不能遗漏晶振")
    for header in bom:
        is_isp = ((header.get("lib"), header.get("symbol")) == ("Connector", "AVR-ISP-6") or
                  (str(header.get("lib", "")).startswith("Connector") and
                   re.search(r"\b(?:ICSP|ISP)\b", str(header.get("value", "")), re.IGNORECASE)))
        if not is_isp:
            continue
        header_ref = header["ref"]
        connected = {net for node, net in mapping.items() if node.startswith(header_ref + ".")}
        for port in ("PB3", "PB4", "PB5"):
            node = ports.get(port)
            if node and (mapping.get(node) is None or mapping[node] not in connected):
                errors.append(f"ATmega328P ISP: {header_ref} 必须引出 {node} "
                              f"({port}/{PORT_FUNCTIONS[port]})，不能用 PB0/PB1/PB2 替代 SPI")
    return errors


def check_ch340_connections(bom: list[dict], mapping: dict[str, str],
                            pin_table: dict[str, dict[str, str]], mcus: list[dict]) -> list[str]:
    """Require USB data nets and reject directly crossed USB or reversed UART wiring."""
    bridges = [item for item in bom if (item.get("lib"), item.get("symbol")) in CH340_USB_UART]
    receptacles = [item for item in bom if item.get("lib") == "Connector"
                   and item.get("symbol", "").startswith("USB_")]
    errors = []
    for bridge in bridges:
        ref = bridge["ref"]
        pins = {name: f"{ref}.{number}" for number, name in pin_table.get(ref, {}).items()}
        if not {"UD+", "UD-", "TXD", "RXD"} <= pins.keys():
            continue
        positive, negative = (mapping.get(pins[name]) for name in ("UD+", "UD-"))
        if not positive or not negative or positive == negative:
            errors.append(f"USB 数据连接错误: {pins['UD+']} (UD+) 与 {pins['UD-']} (UD−) "
                          "须各自接入独立的数据网络，不能悬空或短接")
        if len(bridges) == len(receptacles) == 1:
            usb_ref = receptacles[0]["ref"]
            usb_pins = pin_table.get(usb_ref, {})
            for signal, wrong_net in (("D+", negative), ("D-", positive)):
                nodes = [f"{usb_ref}.{number}" for number, name in usb_pins.items() if name == signal]
                if usb_pins and not any(mapping.get(node) for node in nodes):
                    errors.append(f"USB 数据接口错误: {usb_ref} 必须引出并连接 {signal}，仅供电插座无法连接 {ref}")
                for node in nodes:
                    if wrong_net and mapping.get(node) == wrong_net:
                        errors.append(f"USB 数据极性错误: {node} ({signal}) 与 {ref} 的反极性数据脚直接同网")
        if len(bridges) == len(mcus) == 1:
            mcu = mcus[0]
            mcu_ref = mcu["ref"]
            functions = port_functions(mcu["lib"], mcu["symbol"], pin_table.get(mcu_ref, {}))
            uart = {name: f"{mcu_ref}.{number}" for number, name in functions.items()}
            for signal, target in (("TXD", "RXD"), ("RXD", "TXD")):
                net = mapping.get(pins[signal])
                if net and net == mapping.get(uart.get(signal)):
                    errors.append(f"UART 方向错误: {pins[signal]} ({signal}) 与 {uart[signal]} ({signal}) 直接同网，"
                                  f"请将 {ref} 的 {signal} 接到 {mcu_ref} 的 {target}")
    return errors


def check_component_selection(bom: list[dict]) -> list[str]:
    errors = check_regulator_selection(bom)
    for item in bom:
        if (item.get("lib") == "Relay" and item.get("symbol") == "Relay_SPDT"
                and (item.get("footprint") == SRD_FORM_C_FOOTPRINT
                     or item.get("value", "").strip().upper() == "SRD-05VDC-SL-C")):
            errors.append(f"{item['ref']} 的 SANYOU SRD 封装焊盘为 1–5，请使用脚号匹配的 "
                          "Relay:SANYOU_SRD_Form_C 符号并按该符号的引脚功能接线")
    return errors


def check_regulator_selection(bom: list[dict]) -> list[str]:
    errors = []
    for item in bom:
        if item.get("lib") != "Regulator_Linear" or item.get("symbol") != "AMS1117":
            continue
        match = re.search(r"AMS1117[- ](1\.2|1\.5|1\.8|2\.5|3\.3|5\.0)(?!\d)",
                          str(item.get("value", "")), re.IGNORECASE)
        if match:
            expected = "AMS1117-" + match.group(1)
            errors.append(f"{item['ref']} 型号与符号不符: value 是 {expected} 固定输出型，"
                          f"symbol=AMS1117 是带 ADJ 的可调型；请使用 Regulator_Linear:{expected}，其 1 脚为 GND")
    return errors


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

    if profile in (EXTERNAL_5V_PROFILE, USB_5V_PROFILE, EXTERNAL_USB_PROFILE):
        aref = mapping.get(mcu_pin("AREF"))
        if aref is None or aref in (supply, ground):
            errors.append("参考契约要求 AREF 有独立网络并通过电容接地")
    if profile in (EXTERNAL_5V_PROFILE, EXTERNAL_USB_PROFILE):
        inputs = [c for c in bom if (c.get("lib"), c.get("symbol"), c.get("value")) ==
                  ("Connector_Generic", "Conn_01x02", "5V IN")]
        if len(inputs) != 1:
            errors.append("外部供电契约要求独立的双针 5V IN 电源入口")
        else:
            inlet = inputs[0]["ref"]
            same(f"{inlet}.2", f"{ref}.8", "电源入口 GND")
            incoming = mapping.get(f"{inlet}.1")
            if not incoming or not supply or (incoming != supply and not any(
                (c.get("lib"), c.get("symbol")) == ("Device", "D_Schottky")
                and mapping.get(f"{c['ref']}.2") == incoming and mapping.get(f"{c['ref']}.1") == supply
                for c in bom
            )):
                errors.append("5V IN 的正端必须直接连接 VCC，或通过正向串联肖特基二极管供电")

    caps = [c for c in bom if c.get("lib") == "Device" and c.get("symbol") in {"C", "C_Small"}]
    if profile in (USB_5V_PROFILE, EXTERNAL_USB_PROFILE):
        receptacles = [c for c in bom if (c.get("lib"), c.get("symbol")) == ("Connector", "USB_B_Micro")]
        converters = [c for c in bom if (c.get("lib"), c.get("symbol")) == ("Interface_USB", "CH340C")]
        if len(receptacles) != 1 or len(converters) != 1:
            errors.append("USB 下载契约要求一个 Micro-B 数据插座和一个 CH340C")
        else:
            j, u = receptacles[0]["ref"], converters[0]["ref"]
            usb = {n: f"{j}.{p}" for p, n in pin_table.get(j, {}).items()}
            bridge = {n.strip("~{}"): f"{u}.{p}" for p, n in pin_table.get(u, {}).items()}
            for a, b, label in (
                (usb.get("VBUS"), bridge.get("VCC"), "CH340C 供电"),
                (usb.get("GND"), f"{ref}.8", "USB 共地"),
                (bridge.get("GND"), f"{ref}.8", "CH340C 共地"),
                (usb.get("D+"), bridge.get("UD+"), "USB D+"),
                (usb.get("D-"), bridge.get("UD-"), "USB D−"),
            ):
                same(a, b, label)
            dtr = bridge.get("DTR")
            if profile == USB_5V_PROFILE:
                same(usb.get("VBUS"), mcu_pin("VCC"), "USB VBUS 供电")
                same(bridge.get("TXD"), mcu_pin("PD0"), "CH340C TXD → MCU RXD")
                same(bridge.get("RXD"), mcu_pin("PD1"), "CH340C RXD ← MCU TXD")
            else:
                vbus = mapping.get(usb.get("VBUS"))
                inputs = [c for c in bom if c.get("value") == "5V IN"]
                inlet = mapping.get(f"{inputs[0]['ref']}.1") if len(inputs) == 1 else None
                if not vbus or vbus in (supply, ground, inlet):
                    errors.append("外部供电 USB 下载契约：VBUS 必须与系统电源、外部电源入口分网")
                translators = [c for c in bom if (c.get("lib"), c.get("symbol")) ==
                               ("Logic_LevelTranslator", "TXU0304PW")]
                if len(translators) != 1:
                    errors.append("外部供电 USB 下载契约要求 TXU0304 隔离掉电侧的串口与复位信号")
                else:
                    t = translators[0]["ref"]
                    for number, target, label in (
                        ("1", usb.get("VBUS"), "译码器 A 侧 VCC"), ("8", usb.get("VBUS"), "译码器使能"),
                        ("14", mcu_pin("VCC"), "译码器 B 侧 VCC"), ("7", f"{ref}.8", "译码器 GND"),
                        ("2", bridge.get("TXD"), "CH340C TXD"), ("13", mcu_pin("PD0"), "MCU RXD"),
                        ("5", bridge.get("RXD"), "CH340C RXD"), ("10", mcu_pin("PD1"), "MCU TXD"),
                        ("3", bridge.get("DTR"), "CH340C DTR"),
                    ):
                        same(f"{t}.{number}", target, label)
                    dtr = f"{t}.12"
                    signals = [bridge.get("TXD"), mcu_pin("PD0"), bridge.get("RXD"), mcu_pin("PD1"),
                               bridge.get("DTR"), dtr]
                    if len({mapping.get(node) for node in signals} - {None, supply, vbus, ground}) != 6:
                        errors.append("外部供电 USB 下载契约：TX/RX/DTR 隔离器两侧必须各自分网")
            v3 = mapping.get(bridge.get("V3"))
            if v3 in (supply, ground, mapping.get(usb.get("VBUS"))) or not any(bridges(c, v3, ground) for c in caps):
                errors.append("USB 下载契约要求 CH340C 的 V3 经独立电容接地")
            if not any(bridges(c, mapping.get(dtr), reset) for c in caps):
                errors.append("USB 下载契约要求 DTR 经串联电容接 RESET")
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
