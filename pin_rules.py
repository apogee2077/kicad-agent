"""pin_rules.py — 与具体电路无关的引脚语义规则。

为什么单独成一层
----------------
`validate_design.py` 只能判「引脚号存不存在、有没有被接两次、有没有漏接」——
这些都是**语法**。它判不了「这个脚叫 GND，却被接到了 +3V3 上」，
因为要判这件事，必须同时知道**引脚名**。

而引脚名和电气类型本来就写在 KiCad 符号库里，只是之前被丢掉了
（见 `symbol_lib.symbol_pin_details`）。拿回这份事实之后，
可以按以下规则检查每个器件的引脚：

    R1  同一符号的同名接地脚，必须全部落在同一个网络
    R2  接地脚必须接在地网上（不能接电源网，也不该标 no_connect）
    R3  电源脚不能接在地网上
    R4  符号中电气类型为 no_connect 的脚不能进入网络

这些规则与「有几个器件、什么芯片、什么需求」无关，
所以不会像「电路积木」那样每来一个新需求就得多写一个。
R1 单独就能挡住「4 个 GND 脚里 3 个接 3V3、1 个悬空」这类错误。

边界（重要）
-----------
这些规则只覆盖**电气自洽性**，不覆盖**功能意图**。
例如「LED 的限流电阻接到了 GND 而不是 LED 阳极」，这些规则都不会报——
那份电路电气上是合法的，只是功能错。那类问题得靠积木、参考设计或仿真。

为什么用「引脚名」而不是 `electricalType` 判断
--------------------------------------------
实测 ESP32-WROOM-32：

    pin  1  name=GND   type=power_in     ← 主地脚
    pin 15  name=GND   type=passive      ← 散热/屏蔽地脚，类型是 passive

只按 `electricalType == "power_in"` 判断，会漏掉 15/38/39 这三个脚，
而它们恰恰就是出问题的那三个。所以以**引脚名**为准，类型仅作辅助。
"""
from __future__ import annotations

from typing import Optional

from symbol_lib import PinInfo

__all__ = [
    "check_pin_semantics",
    "is_ground_name",
    "is_ground_net",
    "is_power_name",
]

#: 地脚的常见引脚名（小写比较前会统一转大写）
_GROUND_NAMES = {
    "GND",
    "VSS",
    "VSSA",
    "VSSD",
    "VSSIO",
    "0V",
    "AGND",
    "DGND",
    "GNDA",
    "GNDD",
    "EARTH",
    "CHASSIS",
}

#: 电源脚的常见引脚名。注意这只是**通用名**，
#: 像 `VO`（LDO 输出）、`VI`（LDO 输入）这种器件专有名不在此列。
_POWER_NAMES = {
    "VDD",
    "VCC",
    "VDDA",
    "VDDIO",
    "VDDA_ADC",
    "VCCIO",
    "VBAT",
    "VIN",
    "V+",
}

#: 单条规则最多报告几处，避免回灌给模型的提示词爆炸
MAX_REPORTS_PER_RULE = 6


def _norm(value: object) -> str:
    return str(value or "").strip().upper()


def is_ground_name(name: str) -> bool:
    """引脚名像不像地脚（GND / VSS / AGND / DGND / 0V ...）。"""
    n = _norm(name)
    return n in _GROUND_NAMES or n.startswith("GND") or n.startswith("VSS")


def is_ground_net(net: str) -> bool:
    """网络名像不像地网（GND / AGND / DGND / 0V ...）。"""
    n = _norm(net)
    return n in _GROUND_NAMES or n.startswith("GND") or n.startswith("VSS")


def is_power_name(name: str) -> bool:
    """引脚名像不像电源脚（+3V3 / VDD / VCC / VBAT ...）。

    刻意**不**把 `VO` / `VI` / `-` 算进来：
    它们是某个器件的专有引脚名，语义要由器件自身决定，不能一概而论。
    """
    n = _norm(name)
    if not n:
        return False
    if n.startswith("+"):
        return True
    return n in _POWER_NAMES or n.startswith("VDD") or n.startswith("VCC")


def _join(nodes: list[str]) -> str:
    return "、".join(nodes)


def check_pin_semantics(
    pin_info: dict[str, dict[str, PinInfo]],
    placement: dict[tuple[str, str], Optional[str]],
) -> list[str]:
    """按实际符号的引脚属性检查网络归属。

    参数
    ----
    pin_info
        ``{位号: {引脚号: PinInfo}}``，来自 ``symbol_lib.symbol_pin_details``。
    placement
        ``{(位号, 引脚号): 网络名或 None}``。
        值为 ``None`` 表示该脚被显式标了 ``no_connect``；
        **键不存在**表示该脚既没接网络也没标 no_connect（漏接），
        这不是本模块的职责（由 ``validate_design`` 的漏接检查负责），此处跳过。

    返回
    ----
    人类可读的错误列表，直接回灌给模型。
    """
    errors: list[str] = []

    for rule in (_rule_same_ground_net, _rule_ground_pin_placement, _rule_power_pin_on_ground,
                 _rule_unconnectable_pins):
        found = rule(pin_info, placement)
        errors.extend(found[:MAX_REPORTS_PER_RULE])
        if len(found) > MAX_REPORTS_PER_RULE:
            errors.append(
                f"…… 同类问题还有 {len(found) - MAX_REPORTS_PER_RULE} 处，请整体检查。"
            )
    return errors


def _rule_unconnectable_pins(
    pin_info: dict[str, dict[str, PinInfo]],
    placement: dict[tuple[str, str], Optional[str]],
) -> list[str]:
    errors = []
    for (ref, number), net in placement.items():
        pin = pin_info.get(ref, {}).get(number)
        if net is not None and pin is not None and pin.type == "no_connect":
            errors.append(f"网络 {net}: {ref}.{number}（{pin.name}）是符号禁止连接的引脚，必须独立标记 no_connect。"
                          "其余未用脚也应分别标记，不能把它们合成公共悬空网络。")
    return errors


# ---------------------------------------------------------------- R1

def _rule_same_ground_net(
    pin_info: dict[str, dict[str, PinInfo]],
    placement: dict[tuple[str, str], Optional[str]],
) -> list[str]:
    """R1：同一符号的同名接地脚必须落在同一个网络。

    这条规则抓的是「地脚被分散」。ESP32 有 4 个 GND 脚，模型把其中 3 个
    接到 +3V3、剩下 1 个忘了接——引脚号各不相同，所以「引脚号重复」和
    「短路」两条检查都发现不了，只有把同名地脚放在一起看才看得出来。
    """
    errors: list[str] = []
    for ref, pins in pin_info.items():
        ground_pins = [
            (number, info)
            for number, info in pins.items()
            if is_ground_name(info.name) and (ref, number) in placement
        ]
        if len(ground_pins) < 2:
            continue

        groups: dict[Optional[str], list[str]] = {}
        for number, _info in ground_pins:
            groups.setdefault(placement[(ref, number)], []).append(f"{ref}.{number}")
        if len(groups) < 2:
            continue

        parts = []
        for net, nodes in sorted(groups.items(), key=lambda kv: (kv[0] is None, str(kv[0]))):
            where = "标成了 no_connect" if net is None else f"接在 {net} 上"
            parts.append(f"{_join(sorted(nodes))} {where}")
        errors.append(
            f"{ref} 共有 {len(ground_pins)} 个接地脚，却没有连在一起："
            + "；".join(parts)
            + "。同一个符号的接地脚必须全部属于同一个地网。"
        )
    return errors


# ---------------------------------------------------------------- R2

def _rule_ground_pin_placement(
    pin_info: dict[str, dict[str, PinInfo]],
    placement: dict[tuple[str, str], Optional[str]],
) -> list[str]:
    """R2：接地脚必须接在地网上。"""
    errors: list[str] = []
    for ref, pins in pin_info.items():
        for number, info in pins.items():
            key = (ref, number)
            if key not in placement or not is_ground_name(info.name):
                continue
            net = placement[key]
            if net is None:
                errors.append(
                    f"{ref}.{number}（引脚名 {info.name}）被标成 no_connect，"
                    f"但它是接地脚，应当接到地网（GND）上。"
                )
            elif not is_ground_net(net):
                errors.append(
                    f"{ref}.{number}（引脚名 {info.name}）接在 {net} 上，"
                    f"但接地脚必须接 GND 这类地网——接到电源网会造成短路。"
                )
    return errors


# ---------------------------------------------------------------- R3

def _rule_power_pin_on_ground(
    pin_info: dict[str, dict[str, PinInfo]],
    placement: dict[tuple[str, str], Optional[str]],
) -> list[str]:
    """R3：电源脚不能接在地网上。"""
    errors: list[str] = []
    for ref, pins in pin_info.items():
        for number, info in pins.items():
            key = (ref, number)
            if key not in placement:
                continue
            net = placement[key]
            if net is None or not is_power_name(info.name):
                continue
            if is_ground_net(net):
                errors.append(
                    f"{ref}.{number}（引脚名 {info.name}）接在 {net} 上，"
                    f"但电源脚不能接在地网上——会直接把电源短路到地。"
                )
    return errors
