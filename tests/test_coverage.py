"""tests/test_coverage.py — 覆盖率契约的单元测试

覆盖三条规则的边界：信号脚自动 no_connect、地脚自动并入地网、
电源脚**不猜**而是报错。最后一条最关键：替模型猜电源轨，猜错就是把
芯片接到错误电压上。

不需要 KiCad：引脚事实通过 `details=` 注入。

    .venv\\Scripts\\python.exe tests/test_coverage.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from coverage import complete_pins, pick_ground_net  # noqa: E402
from schema import BomStage, ConnectionStage  # noqa: E402
from symbol_lib import PinInfo  # noqa: E402


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}  {detail}")
        raise SystemExit(1)


def pin(number: str, name: str, type_: str = "passive") -> PinInfo:
    return PinInfo(number=number, name=name, type=type_)


#: ESP32 的 4 个地脚 + 1 个电源脚 + 2 个信号脚
DETAILS = {
    "U1": {
        "1": pin("1", "GND", "power_in"),
        "2": pin("2", "VDD", "power_in"),
        "3": pin("3", "EN", "input"),
        "15": pin("15", "GND", "passive"),
        "25": pin("25", "IO0", "bidirectional"),
        "38": pin("38", "GND", "passive"),
        "39": pin("39", "GND", "passive"),
    },
    "D1": {"1": pin("1", "K"), "2": pin("2", "A")},
}


def make_bom() -> BomStage:
    return BomStage(bom=[
        {"ref": "U1", "lib": "RF_Module", "symbol": "ESP32-WROOM-32", "value": "ESP32"},
        {"ref": "D1", "lib": "Device", "symbol": "LED", "value": "Red"},
    ])


def make_conn(nets: list[dict], no_connect: list[str] | None = None) -> ConnectionStage:
    return ConnectionStage(nets=nets, no_connect=no_connect or [])


def test_signal_pins_auto_no_connect() -> None:
    print("未提及的信号脚 -> 自动 no_connect：")
    conn = make_conn([
        {"name": "GND", "nodes": ["U1.1", "U1.15", "U1.38", "U1.39", "D1.1"]},
        {"name": "+3V3", "nodes": ["U1.2", "D1.2"]},
    ])
    new, cov = complete_pins(make_bom(), conn, details=DETAILS)
    check("U1.3 自动标 no_connect", "U1.3" in new.no_connect, str(new.no_connect))
    check("U1.25 自动标 no_connect", "U1.25" in new.no_connect, str(new.no_connect))
    check("不阻塞", not cov.blocking, str(cov.blocking))
    check("总数统计正确", cov.total_pins == 9, str(cov.total_pins))


def test_ground_pins_auto_merge() -> None:
    print("未提及的地脚 -> 自动并入地网：")
    conn = make_conn([
        {"name": "GND", "nodes": ["U1.1", "D1.1"]},
        {"name": "+3V3", "nodes": ["U1.2", "D1.2"]},
        {"name": "LED_GPIO", "nodes": ["U1.3", "U1.25"]},
    ])
    new, cov = complete_pins(make_bom(), conn, details=DETAILS)
    gnd = next(n for n in new.nets if n.name == "GND")
    check("三个地脚并入 GND",
          all(x in gnd.nodes for x in ("U1.15", "U1.38", "U1.39")), str(gnd.nodes))
    check("报告里记录了 3 个地脚", len(cov.auto_grounded) == 3, str(cov.auto_grounded))
    check("地脚没有进 no_connect",
          not any(x in new.no_connect for x in ("U1.15", "U1.38", "U1.39")),
          str(new.no_connect))


def test_power_pin_is_not_guessed() -> None:
    print("未提及的电源脚 -> 报错，不猜：")
    conn = make_conn([
        {"name": "GND", "nodes": ["U1.1", "U1.15", "U1.38", "U1.39", "D1.1"]},
        {"name": "LED_GPIO", "nodes": ["U1.3", "D1.2"]},
    ])
    _new, cov = complete_pins(make_bom(), conn, details=DETAILS)
    check("VDD 被列为阻塞", any("U1.2" in b for b in cov.blocking), str(cov.blocking))
    check("阻塞信息说明原因", any("电源脚" in b for b in cov.blocking), str(cov.blocking))


def test_ambiguous_ground_nets() -> None:
    print("多个地网 -> 不猜，报错：")
    net, why = pick_ground_net(["AGND", "DGND", "+3V3"])
    check("拒绝挑选", net is None, str(net))
    check("说明原因", "多个地网" in why, why)

    conn = make_conn([
        {"name": "AGND", "nodes": ["U1.1", "D1.1"]},
        {"name": "DGND", "nodes": ["U1.15", "U1.38"]},
        {"name": "+3V3", "nodes": ["U1.2", "D1.2"]},
    ])
    _new, cov = complete_pins(make_bom(), conn, details=DETAILS)
    check("地脚进阻塞而不是乱接", any("U1.39" in b for b in cov.blocking), str(cov.blocking))


def test_pick_ground_net_prefers_exact_gnd() -> None:
    print("多个地网时优先名字恰好是 GND 的：")
    net, _ = pick_ground_net(["GND", "AGND"])
    check("选中 GND", net == "GND", str(net))


def main() -> int:
    test_signal_pins_auto_no_connect()
    test_ground_pins_auto_merge()
    test_power_pin_is_not_guessed()
    test_ambiguous_ground_nets()
    test_pick_ground_net_prefers_exact_gnd()
    print("\n全部通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())