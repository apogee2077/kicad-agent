"""assertions.py — 让模型自己声明不变量，代码负责验证。

为什么需要这一层
----------------
电气校验（pin_rules + ERC）只能保证"电路合法"，保证不了"电路是我想要的那个"。
典型例子：`GPIO — 电阻 — GND` 把 LED 的限流电阻接到了地，电路完全合法，
ERC 一句话都不会说，但它点不亮。这类错误没有任何通用规则能抓——
除非有人把"我想要什么"说出来。

于是把"标准答案"从代码搬到模型的输出里：

    {"kind": "series", "from": "U1.10", "through": "R1", "to": "D1.2"}

模型声明"U1.10 要经过 R1 串到 D1 的阳极"，代码去图里验。
验证权始终在代码手里：模型可以声明错，但声明了就得被验；声明不出来，
说明它自己也没想清楚——这本身就是有价值的信号。

这是"积木"的通用版：积木预先写好某些拓扑（每来一种新电路就得补一个），
断言不预设任何拓扑，只要求模型把意图写清楚。

支持的断言
----------
`same_net`      pins 里的引脚必须全部落在同一个网络
`net_includes`  net 这个网络必须包含 pins 里的所有引脚
`not_in_net`    pin 不能出现在 net 网络里
`series`        from —(through 的一端)— ... —(through 的另一端)— to
                且 through 的两端必须在**不同**网络（否则是短路，不是串联）
"""
from __future__ import annotations

from typing import Any

__all__ = ["SUPPORTED_KINDS", "check_assertions"]

SUPPORTED_KINDS = ("same_net", "net_includes", "not_in_net", "series")


def _net_map(nets: list[dict]) -> dict[str, str]:
    """{引脚: 网络名}。"""
    mapping: dict[str, str] = {}
    for net in nets:
        for node in net.get("nodes") or []:
            mapping[node] = net.get("name", "")
    return mapping


def _pins_of(ref: str, nets: list[dict], pin_info: dict | None) -> list[str]:
    """列出某个器件在图上出现过的引脚号（用于识别二端元件）。"""
    if pin_info and ref in pin_info:
        return sorted(pin_info[ref])
    found: set[str] = set()
    for net in nets:
        for node in net.get("nodes") or []:
            head, _, pin = node.rpartition(".")
            if head == ref and pin:
                found.add(pin)
    return sorted(found)


def _check_series(call: dict, nets: list[dict], pin_info: dict | None) -> str | None:
    src, through, dst = call.get("from"), call.get("through"), call.get("to")
    if not src or not through or not dst:
        return "series 断言缺少 from / through / to"
    pins = _pins_of(str(through), nets, pin_info)
    if len(pins) != 2:
        return f"series 断言要求 {through} 是二端元件，但它在图上出现了 {len(pins)} 个引脚"
    mapping = _net_map(nets)
    first, second = f"{through}.{pins[0]}", f"{through}.{pins[1]}"
    missing = [n for n in (src, dst, first, second) if n not in mapping]
    if missing:
        return f"series 断言涉及未接线的引脚: {'、'.join(map(str, missing))}"
    net_src, net_dst = mapping[str(src)], mapping[str(dst)]
    net_a, net_b = mapping[first], mapping[second]
    if net_a == net_b:
        return (
            f"series 断言未满足：{through} 的两端（{first} 与 {second}）都在网络 "
            f"{net_a} 上，等于被短接，起不到串联作用"
        )
    if not ((net_src == net_a and net_dst == net_b) or (net_src == net_b and net_dst == net_a)):
        return (
            f"series 断言未满足：期望 {src} → {through} → {dst}，"
            f"实际 {src} 在 {net_src}、{dst} 在 {net_dst}，"
            f"而 {through} 两端在 {net_a} / {net_b}"
        )
    return None


def check_assertions(design: dict, pin_info: dict | None = None) -> list[str]:
    """验证设计里声明的断言，返回未满足项的说明（空 = 全部满足）。"""
    calls = design.get("assertions") or []
    if not calls:
        return []

    nets = design.get("nets") or []
    mapping = _net_map(nets)
    errors: list[str] = []

    for index, call in enumerate(calls, start=1):
        if not isinstance(call, dict):
            errors.append(f"assertions[{index}] 必须是对象")
            continue
        kind = str(call.get("kind") or "")

        if kind not in SUPPORTED_KINDS:
            errors.append(
                f"assertions[{index}] 的 kind={kind!r} 不支持，"
                f"可用：{'、'.join(SUPPORTED_KINDS)}"
            )
            continue

        if kind == "same_net":
            pins = [str(p) for p in (call.get("pins") or [])]
            if len(pins) < 2:
                errors.append(f"assertions[{index}] same_net 至少需要 2 个引脚")
                continue
            missing = [p for p in pins if p not in mapping]
            if missing:
                errors.append(f"same_net 断言涉及未接线的引脚: {'、'.join(missing)}")
                continue
            groups = {mapping[p] for p in pins}
            if len(groups) > 1:
                detail = "；".join(f"{p} 在 {mapping[p]}" for p in pins)
                errors.append(f"same_net 断言未满足：{'、'.join(pins)} 应同网，实际 {detail}")
            continue

        if kind == "net_includes":
            net_name = str(call.get("net") or "")
            pins = [str(p) for p in (call.get("pins") or [])]
            if not net_name or not pins:
                errors.append(f"assertions[{index}] net_includes 需要 net 与 pins")
                continue
            wrong = [p for p in pins if mapping.get(p) != net_name]
            if wrong:
                detail = "；".join(f"{p} 在 {mapping.get(p, '未接线')}" for p in wrong)
                errors.append(
                    f"net_includes 断言未满足：{net_name} 应包含 {len(pins)} 个引脚，"
                    f"实际 {detail}"
                )
            continue

        if kind == "not_in_net":
            pin = str(call.get("pin") or "")
            net_name = str(call.get("net") or "")
            if not pin or not net_name:
                errors.append(f"assertions[{index}] not_in_net 需要 pin 与 net")
                continue
            if mapping.get(pin) == net_name:
                errors.append(f"not_in_net 断言未满足：{pin} 不应该在 {net_name} 上")
            continue

        if kind == "series":
            problem = _check_series(call, nets, pin_info)
            if problem:
                errors.append(problem)

    return errors