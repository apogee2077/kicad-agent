"""tests/test_pin_rules.py — 引脚语义规则的单元测试

这三条规则是整个校验层里唯一"懂电"的部分，写错了会导致两种后果：
误报（挡住本来能用的设计）或漏报（放行短路的板子）。所以逐条覆盖。

不需要 KiCad，也不需要 API key —— 规则是纯函数：

    .venv\\Scripts\\python.exe tests/test_pin_rules.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pin_rules import (check_pin_semantics, is_ground_name,  # noqa: E402
                       is_ground_net, is_power_name)
from symbol_lib import PinInfo  # noqa: E402


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}  {detail}")
        raise SystemExit(1)


def pin(number: str, name: str, type_: str = "passive") -> PinInfo:
    return PinInfo(number=number, name=name, type=type_)


#: 实测取值：ESP32-WROOM-32 的 4 个地脚，注意 15/38/39 的类型是 passive
ESP32_PINS = {
    "1": pin("1", "GND", "power_in"),
    "2": pin("2", "VDD", "power_in"),
    "3": pin("3", "EN", "input"),
    "15": pin("15", "GND", "passive"),
    "25": pin("25", "IO0", "bidirectional"),
    "38": pin("38", "GND", "passive"),
    "39": pin("39", "GND", "passive"),
}


def test_name_classification() -> None:
    print("引脚名 / 网络名分类：")
    check("GND 是地脚", is_ground_name("GND"))
    check("VSS 是地脚", is_ground_name("VSS"))
    check("GNDPWR 是地脚（前缀匹配）", is_ground_name("GNDPWR"))
    check("SENSOR_VP 不是地脚", not is_ground_name("SENSOR_VP"))
    check("IO0 不是地脚", not is_ground_name("IO0"))

    check("GND 是地网", is_ground_net("GND"))
    check("AGND 是地网", is_ground_net("AGND"))
    check("+3V3 不是地网", not is_ground_net("+3V3"))
    check("BT_POS 不是地网", not is_ground_net("BT_POS"))

    check("VDD 是电源脚", is_power_name("VDD"))
    check("+5V 是电源脚", is_power_name("+5V"))
    check("VBAT 是电源脚", is_power_name("VBAT"))
    check("VO（LDO 输出）不算通用电源脚", not is_power_name("VO"))
    check("VI（LDO 输入）不算通用电源脚", not is_power_name("VI"))
    check("空名不算电源脚", not is_power_name(""))


def test_ground_pins_split() -> None:
    """R1：地脚被分散 —— 复现 Arduino 那次失败的真实形状。"""
    print("R1 地脚未连在一起：")
    placement = {
        ("U1", "1"): None,        # 漏接的 GND
        ("U1", "2"): "+3V3",
        ("U1", "15"): "+3V3",     # 地脚被接到电源网
        ("U1", "38"): "+3V3",
        ("U1", "39"): "+3V3",
        ("U1", "3"): "ESP32_EN",
        ("U1", "25"): "LED_D1_GPIO",
    }
    errors = check_pin_semantics({"U1": ESP32_PINS}, placement)
    r1 = [e for e in errors if "接地脚" in e and "没有连在一起" in e]
    check("报出 1 条地脚分散", len(r1) == 1, str(errors))
    check("指出 4 个地脚", "4 个接地脚" in r1[0], r1[0])
    check("指出 +3V3 上的三个", "U1.15、U1.38、U1.39" in r1[0], r1[0])
    check("指出被标 no_connect 的那个", "U1.1" in r1[0], r1[0])


def test_ground_pin_on_power_net() -> None:
    """R2：接地脚接到电源网。"""
    print("R2 接地脚接到电源网：")
    placement = {"U1": {p: "+3V3" for p in ("1", "15", "38", "39")}}
    flat = {(ref, p): net for ref, d in placement.items() for p, net in d.items()}
    flat[("U1", "2")] = "+3V3"
    errors = check_pin_semantics({"U1": ESP32_PINS}, flat)
    r2 = [e for e in errors if "接地脚必须接 GND" in e]
    check("4 个地脚各报 1 条", len(r2) == 4, str(errors))
    check("错误信息带引脚名", "引脚名 GND" in r2[0], r2[0])
    check("错误信息说明后果", "短路" in r2[0], r2[0])


def test_ground_pin_no_connect() -> None:
    """R2：接地脚被标成 no_connect。"""
    print("R2 接地脚标 no_connect：")
    flat = {(("U1", p)): None for p in ("1", "15", "38", "39")}
    errors = check_pin_semantics({"U1": ESP32_PINS}, flat)
    check("报出 no_connect 的地脚", any("被标成 no_connect" in e for e in errors), str(errors))


def test_power_pin_on_ground() -> None:
    """R3：电源脚接到地网。"""
    print("R3 电源脚接到地网：")
    flat = {("U1", "2"): "GND", ("U1", "1"): "GND",
            ("U1", "15"): "GND", ("U1", "38"): "GND", ("U1", "39"): "GND"}
    errors = check_pin_semantics({"U1": ESP32_PINS}, flat)
    r3 = [e for e in errors if "电源脚不能接在地网上" in e]
    check("报出 VDD 接地", len(r3) == 1, str(errors))
    check("指出是 U1.2", "U1.2" in r3[0], r3[0])


def test_legal_design_not_flagged() -> None:
    """合法设计不能被误报 —— 用真实光闹钟里的三种"看起来像但合法"的接法。"""
    print("合法接法不误报：")
    pins = {
        # ESP32：VDD 接 +3V3，4 个 GND 全在 GND
        "U2": ESP32_PINS,
        # DS3231M：VBAT 接 VBAT 网络
        "U3": {"14": pin("14", "VBAT", "power_in"), "2": pin("2", "VCC", "power_in")},
        # 电池：正极叫 '+'，接 BT_POS 而不是电源轨
        "BT1": {"1": pin("1", "+", "passive")},
        # LDO：VI 接 +5V，VO 接 +3V3（专有名，不按通用电源脚处理）
        "U1": {"1": pin("1", "GND", "power_in"),
               "2": pin("2", "VO", "power_out"),
               "3": pin("3", "VI", "power_in")},
    }
    placement = {
        ("U2", "1"): "GND", ("U2", "15"): "GND", ("U2", "38"): "GND", ("U2", "39"): "GND",
        ("U2", "2"): "+3V3", ("U2", "3"): "ESP32_EN", ("U2", "25"): "LED_D1_GPIO",
        ("U3", "14"): "VBAT", ("U3", "2"): "+3V3",
        ("BT1", "1"): "BT_POS",
        ("U1", "1"): "GND", ("U1", "2"): "+3V3", ("U1", "3"): "+5V",
    }
    errors = check_pin_semantics(pins, placement)
    check("零误报", not errors, "；".join(errors))


def test_dangling_is_not_this_modules_job() -> None:
    """漏接由 validate_design 负责，本模块不该重复报。"""
    print("漏接不重复报：")
    placement = {("U1", "1"): "GND", ("U1", "2"): "+3V3"}
    errors = check_pin_semantics({"U1": {"1": pin("1", "GND", "power_in"),
                                         "2": pin("2", "VDD", "power_in"),
                                         "3": pin("3", "EN", "input")}}, placement)
    check("缺失的 EN 不在这里报", not any("U1.3" in e for e in errors), str(errors))


def test_unconnectable_pin_type() -> None:
    pins = {"U1": {"7": pin("7", "NC", "no_connect")},
            "K1": {"2": pin("2", "NC", "passive")},
            "J1": {"3": pin("3", "~", "passive")}}
    placement = {("U1", "7"): "NC", ("K1", "2"): "NC", ("J1", "3"): "NC"}
    errors = check_pin_semantics(pins, placement)
    check("禁止连接的引脚不可进入信号网", len(errors) == 1 and "U1.7" in errors[0], str(errors))
    placement[("U1", "7")] = None
    check("同名的常闭触点仍可接线", not check_pin_semantics(pins, placement))


def main() -> int:
    test_name_classification()
    test_ground_pins_split()
    test_ground_pin_on_power_net()
    test_ground_pin_no_connect()
    test_power_pin_on_ground()
    test_legal_design_not_flagged()
    test_dangling_is_not_this_modules_job()
    test_unconnectable_pin_type()
    print("\n全部通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
