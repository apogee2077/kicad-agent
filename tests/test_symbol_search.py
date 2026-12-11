"""tests/test_symbol_search.py — 符号检索的单元测试

检索层的价值在于「需求变了不用改代码」。所以测试的重点是：
中文需求能不能翻译成检索词、同分器件能不能排出合理顺序、
派生符号的引脚数能不能继承。

不需要 KiCad：索引用假数据注入，扫描用临时文件。

    .venv\\Scripts\\python.exe tests/test_symbol_search.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from symbol_search import (_resolve_pins, _scan_file,  # noqa: E402
                           _terms_for, search)

FAKE_INDEX = {
    "MCU_Microchip_ATmega": [
        ("ATmega128-16A", "16MHz, 128kB Flash", 64),
        ("ATmega328P-P", "20MHz, 32kB Flash", 28),
        ("ATmega48-20P", "20MHz, 4kB Flash", 28),
    ],
    "Device": [
        ("R", "Resistor", 2),
        ("C", "Capacitor", 2),
        ("LED", "Light emitting diode", 2),
    ],
    "MCU_Module": [
        ("Arduino_UNO_R3", "Arduino UNO Microcontroller Module", 32),
    ],
}


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}  {detail}")
        raise SystemExit(1)


def test_terms_translation() -> None:
    print("中文需求 -> 英文检索词：")
    terms = _terms_for("设计一块 Arduino 最小系统板")
    check("认出 arduino", "arduino" in terms, str(terms))
    check("补出 mcu/atmega", "mcu" in terms and "atmega" in terms, str(terms))
    check("保留英文单词", "arduino" in terms, str(terms))

    terms2 = _terms_for("带按键和蜂鸣器的灯")
    check("按键 -> switch/button", any(t in terms2 for t in ("switch", "button")), str(terms2))
    check("灯 -> led", "led" in terms2, str(terms2))
    check("蜂鸣器 -> buzzer", "buzzer" in terms2, str(terms2))

    check("需求里的英文原样保留", _terms_for("ESP32 主控")[:1] == ["mcu"], str(_terms_for("ESP32 主控")))
    check("纯中文且无对应概念时返回空", _terms_for("量子纠缠") == [], str(_terms_for("量子纠缠")))
    check("英文单词直接拿去检索", _terms_for("opamp") == ["opamp"], str(_terms_for("opamp")))


def test_scoring_and_pin_tiebreak() -> None:
    print("打分与同分排序：")
    hits = search(["atmega"], index=FAKE_INDEX)
    names = [h[1] for h in hits]
    check("命中 3 个 ATmega", len(hits) == 3, str(names))
    check("同分时引脚少的排前面", names[0] == "ATmega328P-P", str(names))
    check("返回引脚数", hits[0][3] == 28, str(hits[0]))

    hits2 = search(["arduino"], index=FAKE_INDEX)
    check("arduino 命中模块", any("Arduino" in h[1] for h in hits2), str(hits2))


def test_per_library_cap() -> None:
    print("单库配额：")
    hits = search(["atmega"], index=FAKE_INDEX, limit=10, per_library=2)
    check("ATmega 库最多 2 条", len(hits) == 2, str([h[1] for h in hits]))


def test_requested_model_prefix_beats_generic_candidates() -> None:
    index = {
        "Connector": [("USB_B_Micro", "USB connector", 5)],
        "Logic_LevelTranslator": [("TXU0304PW", "Level translator", 14)],
    }
    hits = search(["txu0304", "usb", "connector"], index=index, limit=1)
    check("明确型号优先进入有限候选", hits[0][1] == "TXU0304PW", str(hits))


def test_exact_names_with_punctuation() -> None:
    cases = [
        ("接口使用 AVR-ISP-6。", "Connector", "AVR-ISP-6"),
        ("稳压使用 AMS1117-5.0。", "Regulator_Linear", "AMS1117-5.0"),
        ("数据接口用 Connector:USB_C_Receptacle_USB2.0_16P。",
         "Connector", "USB_C_Receptacle_USB2.0_16P"),
        ("使用 Device:R。", "Device", "R"),
    ]
    for requirement, library, symbol in cases:
        terms = _terms_for(requirement)
        entry = (symbol, "", 16)
        index = {library: [(symbol + "_other", "", 2), entry]}
        if ":" in requirement:
            index["Alternative"] = [(symbol, "", 2)]
        hits = search(terms, index=index, limit=1)
        check(f"精确找回 {library}:{symbol}", hits == [(library, *entry)], str(hits))

    terms = _terms_for("接口用 Connector:A-01 和 Connector:B-02")
    index = {"Connector": [("A-01", "", 2), ("B-02", "", 2), ("Other", "connector", 2)]}
    hits = search(terms, index=index, per_library=1)
    check("同库精确符号不因模糊候选配额而丢失", [hit[1] for hit in hits] == ["A-01", "B-02"], str(hits))


def test_scan_file() -> None:
    print("扫描 .kicad_sym：")
    text = (
        '\t(symbol "DEMO_A"\n'
        '\t\t(property "Description" "demo part A"\n'
        '\t\t(symbol "DEMO_A_0_1"\n'
        '\t\t\t(pin passive line\n'
        '\t\t\t(pin passive line\n'
        '\t\t)\n'
        '\t)\n'
        '\t(symbol "DEMO_DERIVED"\n'
        '\t\t(extends "DEMO_A")\n'
        '\t)\n'
    )
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "Demo.kicad_sym"
        path.write_text(text, encoding="utf-8")
        symbols = _scan_file(path)

    check("抽出 2 个顶层符号", len(symbols) == 2, str([s["name"] for s in symbols]))
    check("没有把子符号当顶层",
          all("_0_1" not in s["name"] for s in symbols), str([s["name"] for s in symbols]))
    check("读到描述", symbols[0]["desc"] == "demo part A", symbols[0]["desc"])
    check("数到 2 个引脚", symbols[0]["pins"] == 2, str(symbols[0]["pins"]))
    check("派生符号记下 extends", symbols[1]["extends"] == "DEMO_A", symbols[1]["extends"])

    _resolve_pins(symbols)
    check("派生符号继承父符号引脚数", symbols[1]["pins"] == 2, str(symbols[1]["pins"]))


def main() -> int:
    test_terms_translation()
    test_scoring_and_pin_tiebreak()
    test_per_library_cap()
    test_requested_model_prefix_beats_generic_candidates()
    test_exact_names_with_punctuation()
    test_scan_file()
    print("\n全部通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
