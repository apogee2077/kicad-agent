"""tests/test_assertions.py — 断言校验的单元测试

断言层要解决的是"电路合法但功能不对"。所以测试的重点不是解析格式，
而是**错误接线能不能被抓住**：把限流电阻接到地，电路完全合法，
只有断言能发现它点不亮。

    .venv\\Scripts\\python.exe tests/test_assertions.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assertions import check_assertions  # noqa: E402


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}  {detail}")
        raise SystemExit(1)


#: U1.10 --R1-- D1(阳极)，D1 阴极到地：正确接法
GOOD_NETS = [
    {"name": "LED_GPIO", "nodes": ["U1.10", "R1.1"]},
    {"name": "LED_A", "nodes": ["R1.2", "D1.2"]},
    {"name": "GND", "nodes": ["D1.1", "U1.1"]},
]


def design(nets: list[dict], assertions: list[dict]) -> dict:
    return {"nets": nets, "assertions": assertions}


def test_series_passes() -> None:
    print("series 正确接线：")
    result = check_assertions(design(GOOD_NETS, [
        {"kind": "series", "from": "U1.10", "through": "R1", "to": "D1.2"},
    ]))
    check("通过", not result, str(result))


def test_series_catches_resistor_to_ground() -> None:
    """最典型的功能错误：GPIO—电阻—GND，LED 永远不会亮。"""
    print("series 抓住「电阻接下地」：")
    bad = [
        {"name": "LED_GPIO", "nodes": ["U1.10", "R1.1"]},
        {"name": "GND", "nodes": ["R1.2", "D1.1", "U1.1"]},
    ]
    result = check_assertions(design(bad, [
        {"kind": "series", "from": "U1.10", "through": "R1", "to": "D1.2"},
    ]))
    check("报错", bool(result), "应当报错")
    check("指出 D1.2 未接线", "D1.2" in result[0], result[0])


def test_series_catches_short() -> None:
    print("series 抓住「电阻被短接」：")
    shorted = [
        {"name": "LED_GPIO", "nodes": ["U1.10", "R1.1", "R1.2"]},
        {"name": "LED_A", "nodes": ["D1.2", "D1.1"]},
    ]
    result = check_assertions(design(shorted, [
        {"kind": "series", "from": "U1.10", "through": "R1", "to": "D1.2"},
    ]))
    check("报错", bool(result), str(result))
    check("指出被短接", any("短接" in r for r in result), str(result))


def test_same_net() -> None:
    print("same_net：")
    ok = check_assertions(design(GOOD_NETS, [
        {"kind": "same_net", "pins": ["D1.1", "U1.1"]},
    ]))
    check("同网通过", not ok, str(ok))

    bad = check_assertions(design(GOOD_NETS, [
        {"kind": "same_net", "pins": ["D1.2", "U1.1"]},
    ]))
    check("不同网报错", bool(bad), "应当报错")
    check("说明各自所在网络", "GND" in bad[0] and "LED_A" in bad[0], bad[0])


def test_net_includes_and_not_in_net() -> None:
    print("net_includes / not_in_net：")
    ok = check_assertions(design(GOOD_NETS, [
        {"kind": "net_includes", "net": "GND", "pins": ["D1.1"]},
        {"kind": "not_in_net", "pin": "D1.2", "net": "GND"},
    ]))
    check("通过", not ok, str(ok))

    bad = check_assertions(design(GOOD_NETS, [
        {"kind": "not_in_net", "pin": "D1.1", "net": "GND"},
    ]))
    check("not_in_net 报错", bool(bad), "应当报错")


def test_unknown_kind_and_missing_params() -> None:
    print("非法断言：")
    bad = check_assertions(design(GOOD_NETS, [{"kind": "must_be_nice"}]))
    check("未知 kind 报错并列出可用类型", "不支持" in bad[0] and "series" in bad[0], bad[0])

    bad2 = check_assertions(design(GOOD_NETS, [{"kind": "series", "from": "U1.10"}]))
    check("缺参数报错", bool(bad2), str(bad2))


def test_no_assertions_is_fine() -> None:
    print("没写断言不报错：")
    check("空断言", not check_assertions({"nets": GOOD_NETS}), "")


def main() -> int:
    test_series_passes()
    test_series_catches_resistor_to_ground()
    test_series_catches_short()
    test_same_net()
    test_net_includes_and_not_in_net()
    test_unknown_kind_and_missing_params()
    test_no_assertions_is_fine()
    print("\n全部通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())