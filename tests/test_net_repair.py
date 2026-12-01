"""tests/test_net_repair.py — 网络别名归一化的单元测试

三种写法都来自真实模型的输出（Arduino 最小系统板，三轮实测）：

    ["R1.2", "+5V"]                 把网络名当引脚
    {"ICSP_VCC", ["J2.2", "+5V"]}   给连接器建镜像网络
    两个同名 "XTAL" 网络             同一条线写了两遍

它们的含义都是唯一确定的，所以由代码归一化，而不是让模型重试。

    .venv\\Scripts\\python.exe tests/test_net_repair.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from net_repair import normalize_raw_connections  # noqa: E402


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}  {detail}")
        raise SystemExit(1)


def nets(payload: dict) -> dict[str, list[str]]:
    return {n["name"]: n["nodes"] for n in payload["nets"]}


def test_net_name_as_node() -> None:
    print("网络名当成引脚：")
    payload = {
        "nets": [
            {"name": "+5V", "nodes": ["J1.1"]},
            {"name": "RESET_PULLUP", "nodes": ["R1.2", "+5V"]},
        ]
    }
    out = normalize_raw_connections(payload)
    result = nets(out)
    check("别名网络被合并进 +5V", set(result) == {"+5V"}, str(result))
    check("+5V 含 R1.2 与 J1.1", sorted(result["+5V"]) == ["J1.1", "R1.2"], str(result["+5V"]))


def test_mirror_net() -> None:
    print("连接器镜像网络（ICSP_VCC）：")
    payload = {
        "nets": [
            {"name": "+5V", "nodes": ["U1.7", "J1.1"]},
            {"name": "ICSP_VCC", "nodes": ["J2.2", "+5V"]},
            {"name": "ICSP_SCK", "nodes": ["J2.3", "U1.19"]},
        ]
    }
    out = normalize_raw_connections(payload)
    result = nets(out)
    check("ICSP_VCC 消失", "ICSP_VCC" not in result, str(result))
    check("J2.2 并入 +5V", "J2.2" in result["+5V"], str(result["+5V"]))
    check("ICSP_SCK 保留（没有引用别名）", "ICSP_SCK" in result, str(result))


def test_duplicate_net_names() -> None:
    print("同名网络合并：")
    payload = {
        "nets": [
            {"name": "XTAL", "nodes": ["U1.9", "Y1.1"]},
            {"name": "XTAL", "nodes": ["C4.1"]},
        ]
    }
    out = normalize_raw_connections(payload)
    result = nets(out)
    check("只剩一个 XTAL", len(out["nets"]) == 1, str(out["nets"]))
    check("节点合并", sorted(result["XTAL"]) == ["C4.1", "U1.9", "Y1.1"], str(result["XTAL"]))


def test_self_reference_dropped() -> None:
    print("自我引用：")
    payload = {"nets": [
        {"name": "+5V", "nodes": ["U1.7", "+5V"]},
        {"name": "GND", "nodes": ["U1.8", "C1.2"]},
    ]}
    out = normalize_raw_connections(payload)
    result = nets(out)
    check("+5V 不含自己", result["+5V"] == ["U1.7"], str(result["+5V"]))


def test_unknown_name_left_alone() -> None:
    print("未知网络名原样保留（交给 schema 报错）：")
    payload = {"nets": [{"name": "A", "nodes": ["U1.1", "NOT_A_NET"]}]}
    out = normalize_raw_connections(payload)
    check("未被吞掉", out["nets"][0]["nodes"] == ["U1.1", "NOT_A_NET"], str(out["nets"]))


def test_conflict_raises() -> None:
    print("一个网络引用两条不同网络 -> 报错：")
    payload = {"nets": [
        {"name": "+5V", "nodes": ["J1.1", "U1.7"]},
        {"name": "GND", "nodes": ["J1.2", "U1.8"]},
        {"name": "WEIRD", "nodes": ["R1.1", "+5V", "GND"]},
    ]}
    try:
        normalize_raw_connections(payload)
        check("应当报错", False, "没有抛异常")
    except ValueError as exc:
        check("报错提到两条网络", "+5V" in str(exc) and "GND" in str(exc), str(exc))


def test_dedup_nodes() -> None:
    print("重复节点去重：")
    payload = {"nets": [
        {"name": "+5V", "nodes": ["U1.7", "J1.1"]},
        {"name": "PULLUP", "nodes": ["R1.2", "+5V"]},
        {"name": "PULLUP2", "nodes": ["R1.2", "+5V"]},
    ]}
    out = normalize_raw_connections(payload)
    result = nets(out)
    check("R1.2 只出现一次", result["+5V"].count("R1.2") == 1, str(result["+5V"]))


def main() -> int:
    test_net_name_as_node()
    test_mirror_net()
    test_duplicate_net_names()
    test_self_reference_dropped()
    test_unknown_name_left_alone()
    test_conflict_raises()
    test_dedup_nodes()
    print("\n全部通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())