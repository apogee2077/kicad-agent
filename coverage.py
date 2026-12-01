"""coverage.py — 引脚覆盖率契约：把「枚举」从模型手里收回代码。

为什么需要它
------------
模型不擅长穷举。实测一次真实的 ESP32 连接输出：39 个引脚里它给 30 个
写了 `no_connect`，却漏了第 31 个（U1.1，GND）。这类错误跟模型水平无关，
纯粹是"一次性列完 N 个项目"的失败模式——而穷举恰恰是代码 100% 可靠的。

所以把分工改掉：

    模型负责判断：哪些引脚要接入信号、接到哪个网络
    代码负责枚举：剩下没被提到的一律按规则处理

处理规则（越确定越自动，不确定就显式报错）
------------------------------------------
1. **地脚**（名字像 GND/VSS）→ 自动并入唯一的地网。若存在多个地网
   （AGND/DGND 并存）就不猜，报错让模型明说。
2. **电源脚**（名字像 VDD/VCC/+3V3）→ **不自动处理**。代码无法推断它该接
   哪条电源轨，猜错就是把芯片接到错误电压上，必须让模型明确指定。
3. **其余引脚** → 自动标 `no_connect`。

为什么不能连电源脚也自动接
--------------------------
"VDD 该接 +3V3 还是 +5V"取决于板子，不取决于引脚名。自动挑一条轨，
等于代码替模型做了它没做的设计决策，而且错了很难发现。宁可让重试循环
多跑一次，也不能默默接错电压。

代价（必须说清楚）
------------------
自动 `no_connect` 会把"模型漏接"变成"模型声明未使用"。例如 EN 脚本该接
上拉电阻，模型没提，代码就把它标成未使用——电路仍是电气自洽的，但功能
缺了一块。这个缺口由 `assertions.py`（模型自己声明不变量）和 ERC 来补，
而不是靠覆盖率兜。覆盖率只保证**完备**，不保证**正确**。
"""
from __future__ import annotations

from typing import NamedTuple

from pin_rules import is_ground_name, is_ground_net, is_power_name
from schema import BomStage, ConnectionStage
from symbol_lib import load_symbol, symbol_pin_details

__all__ = ["Coverage", "complete_pins", "pick_ground_net"]


class Coverage(NamedTuple):
    """一次补全的结果，用于打印与回灌。"""

    total_pins: int
    assigned_pins: int
    auto_no_connect: list[str]
    auto_grounded: list[str]
    blocking: list[str]

    @property
    def filled(self) -> int:
        return len(self.auto_no_connect) + len(self.auto_grounded)

    def summary(self) -> str:
        parts = [f"{self.assigned_pins}/{self.total_pins} 引脚已由模型指定"]
        if self.auto_grounded:
            parts.append(f"{len(self.auto_grounded)} 个地脚自动并入地网")
        if self.auto_no_connect:
            parts.append(f"{len(self.auto_no_connect)} 个未提及引脚自动标 no_connect")
        return "；".join(parts)


def pick_ground_net(names: list[str]) -> tuple[str | None, str]:
    """在若干网络名里挑出唯一的地网。

    返回 (网络名, 说明)。挑不出来时返回 (None, 原因)，由调用方转成错误。
    """
    candidates = [n for n in names if is_ground_net(n)]
    if not candidates:
        return None, "设计里没有任何地网（GND），无法自动归位地脚"
    if len(candidates) == 1:
        return candidates[0], ""
    # 多个地网：只接受名字恰好是 GND 的那一个，其余交给模型判断
    exact = [n for n in candidates if n.strip().upper() == "GND"]
    if len(exact) == 1:
        return exact[0], ""
    return None, f"存在多个地网（{'、'.join(candidates)}），无法判断地脚该归哪个"


def _pin_details_for(bom: BomStage) -> dict[str, dict]:
    """{位号: {引脚号: PinInfo}}；同一个符号只加载一次。"""
    cache: dict[tuple[str, str], dict] = {}
    out: dict[str, dict] = {}
    for item in bom.bom:
        key = (item.lib, item.symbol)
        if key not in cache:
            try:
                cache[key] = symbol_pin_details(load_symbol(item.lib, item.symbol))
            except Exception:  # noqa: BLE001 - 符号加载失败由 check_design 报告
                cache[key] = {}
        out[item.ref] = cache[key]
    return out


def complete_pins(
    bom: BomStage,
    conn: ConnectionStage,
    *,
    details: dict[str, dict] | None = None,
) -> tuple[ConnectionStage, Coverage]:
    """按上面三条规则补齐未分配的引脚，返回新的连接对象与补全报告。

    不修改传入的 `conn`。`details` 可注入（单测用，避免依赖 KiCad 安装）。
    """
    details = details if details is not None else _pin_details_for(bom)
    total = sum(len(p) for p in details.values())

    assigned: set[tuple[str, str]] = set()
    for net in conn.nets:
        for node in net.nodes:
            ref, pin = node.rsplit(".", 1)
            assigned.add((ref, pin))
    for node in conn.no_connect:
        ref, pin = node.rsplit(".", 1)
        assigned.add((ref, pin))

    unassigned: list[tuple[str, str, str]] = []  # (ref, pin, name)
    for ref, pins in details.items():
        for number, info in pins.items():
            if (ref, number) not in assigned:
                unassigned.append((ref, number, info.name))

    grounded: list[str] = []
    no_connect: list[str] = []
    blocking: list[str] = []
    ground_nets = [n.name for n in conn.nets]
    ground_net, why = pick_ground_net(ground_nets)

    for ref, number, name in unassigned:
        node = f"{ref}.{number}"
        if is_ground_name(name):
            if ground_net:
                grounded.append(node)
            else:
                blocking.append(f"{node}（{name}）是接地脚，但{why}")
        elif is_power_name(name):
            blocking.append(
                f"{node}（{name}）是电源脚，但没指定接到哪条电源轨——"
                "程序无法推断，请明确指定（例如 +5V 或 +3V3）"
            )
        else:
            no_connect.append(node)

    new_conn = conn.model_copy(deep=True)
    if grounded and ground_net:
        for net in new_conn.nets:
            if net.name == ground_net:
                net.nodes.extend(g for g in grounded if g not in net.nodes)
                break
    if no_connect:
        new_conn.no_connect = [*new_conn.no_connect, *no_connect]

    return new_conn, Coverage(
        total_pins=total,
        assigned_pins=len(assigned),
        auto_no_connect=no_connect,
        auto_grounded=grounded,
        blocking=blocking,
    )