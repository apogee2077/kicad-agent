"""validate_design.py — 机械校验一份设计，别靠人眼看。

检查项
------
1. 结构：必需字段齐全、ref / 网络名不重复
2. 符号：BOM 里每个 lib:symbol 都能在 KiCad 库里加载出引脚
3. 引脚存在性：每个 `REF.PIN` 里的 PIN 必须真实存在于该符号
4. 短路：同一个引脚不能出现在两个不同网络里
5. 冲突：标了 no_connect 的引脚不能又接进网络
6. 漏接：每个器件引脚要么接入网络，要么显式标 no_connect
   —— **严格模式下这是错误，不是警告**（v2 变更）
7. 引脚语义：地脚必须同网、地脚不能接电源网、电源脚不能接地网
   —— 规则实现在 `pin_rules.py`，利用引脚名判断（v3 新增）

为什么漏接必须算错误
------------------------
早期版本把它当警告，结果模型产出的一份设计里四颗 LED 的阳极全悬空、
整板没有稳压器，却一路跑到生成原理图。**电气上根本不成立的设计，
不应该算"通过"。**

为什么还要加第 7 项（v3）
------------------------
1~6 全是**语法**检查：引脚号存不存在、有没有重复、有没有遗漏。
它们合起来仍然放过了一种设计——ESP32 的 4 个 GND 脚里，3 个接到 +3V3、
1 个漏接。原因是三个脚号互不相同：不重复、不遗漏（改完 no_connect 后），
于是"语法"上完全合法，但电路是短路的。

这不是模型的偶发失误。实测第 4 次重试时校验器报过「U1.15 同时接在 +3V3
和 GND」，模型据此**把它从 GND 里删掉**——一个能被抓到的错误，被重试
循环改造成了抓不到的错误。所以校验器必须能从引脚名看出"这个脚是地脚"，
否则做得越多，越容易把错误藏起来。

用法
----
    # 命令行：校验文件
    python validate_design.py designs/light_alarm.json

    # 代码：校验内存里的设计（供重试闭环使用）
    from validate_design import check_design
    errors, warnings, stats = check_design(data, strict=True)
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

from device_rules import check_device_topology, check_reference_design
from pin_rules import check_pin_semantics
from symbol_lib import PinInfo, load_symbol, symbol_pin_details, symbol_pins

#: 回灌给模型时最多列出的错误条数，避免提示词爆炸
MAX_FEEDBACK_ERRORS = 15


def split_node(node: str) -> tuple[str, str]:
    """'U2.33' -> ('U2', '33')；器件号里允许有下划线但不应有小数点。"""
    if "." not in node:
        raise ValueError(f"节点必须写成 REF.PIN 形式，收到 {node!r}")
    ref, pin = node.rsplit(".", 1)
    return ref, pin


def check_design(data: dict, *, strict: bool = True) -> tuple[list[str], list[str], dict]:
    """校验一份设计字典。

    返回 (errors, warnings, stats)。

    strict=True 时，「既未连接也未标 no_connect」的引脚算错误。
    """
    errors: list[str] = []
    warnings: list[str] = []

    if "bom" not in data or "nets" not in data:
        return ["缺少必需字段 bom / nets"], warnings, {}

    items = data["bom"]
    refs = [item.get("ref", "") for item in items]
    for ref, count in Counter(refs).items():
        if count > 1:
            errors.append(f"器件号重复: {ref} 出现 {count} 次")
    bom = {item["ref"]: item for item in items if item.get("ref")}

    # ---- 加载符号，拿到真实引脚表 ----
    pin_table: dict[str, dict[str, str]] = {}
    pin_info: dict[str, dict[str, PinInfo]] = {}
    for ref, item in bom.items():
        lib, sym_name = item.get("lib"), item.get("symbol")
        if not lib or not sym_name:
            errors.append(f"{ref}: 缺少 lib / symbol 字段")
            continue
        try:
            sym = load_symbol(lib, sym_name)
        except Exception as exc:  # noqa: BLE001 - 要把库错误汇总成报告
            errors.append(f"{ref}: 加载符号 {lib}:{sym_name} 失败 -> {exc}")
            continue
        pins = symbol_pins(sym)
        if not pins:
            errors.append(f"{ref}: 符号 {lib}:{sym_name} 展平后仍无引脚")
        pin_table[ref] = pins
        pin_info[ref] = symbol_pin_details(sym)

    # ---- 网络检查 ----
    pin_owner: dict[tuple[str, str], str] = {}
    nets = data["nets"]
    net_names = [net.get("name", "") for net in nets]
    for name, count in Counter(net_names).items():
        if count > 1:
            errors.append(f"网络名重复: {name} 出现 {count} 次")

    total_nodes = 0
    short_hint = False
    for net in nets:
        net_name = net.get("name", "<未命名>")
        nodes = net.get("nodes") or []
        if len(nodes) < 2:
            warnings.append(f"网络 {net_name} 只有 {len(nodes)} 个节点（单点网络）")
        for node in nodes:
            total_nodes += 1
            try:
                ref, pin = split_node(node)
            except ValueError as exc:
                errors.append(str(exc))
                continue
            if ref not in pin_table:
                errors.append(f"网络 {net_name}: 未知器件 {ref}")
                continue
            if pin not in pin_table[ref]:
                errors.append(
                    f"网络 {net_name}: {ref} 没有引脚 {pin}"
                    f"（该符号引脚: {sorted(pin_table[ref])[:12]}）"
                )
                continue
            key = (ref, pin)
            if key in pin_owner and pin_owner[key] != net_name:
                short_hint = True
                pin_name = pin_table[ref].get(pin, "")
                hint = f"（引脚名 {pin_name}）" if pin_name else ""
                errors.append(
                    f"短路: {ref}.{pin}{hint} 同时接在 {pin_owner[key]} 和 {net_name}，"
                    f"一个引脚只能属于一个网络"
                )
            pin_owner[key] = net_name

    # 给「同一引脚属于两个网络」补一句通用修法。
    # 实测模型的典型误区：想给 VCC 加去耦电容，就给电容单独建一个 *_BYPASS 网络，
    # 结果同一个 VCC 脚同时出现在 +5V 和 VCC_BYPASS 里。它其实只是需要
    # 把电容跨接在电源轨与 GND 之间——不需要独立网络。
    # 这句提示放在错误列表末尾（而不是每条短路后面），避免重复刷屏。
    if short_hint:
        errors.append(
            "修法提示：网络就是「连在一起的引脚集合」。要把某个引脚接到已有的线上，"
            "就把它加进那个网络的 nodes，**不要新建一个镜像网络**"
            "（实测常见写法：给排针建 ICSP_VCC / ICSP_SCK，或给电容建 VCC_BYPASS / POWER_FILTER，"
            "结果同一个芯片引脚同时出现在两个网络里）。"
            "去耦电容应直接跨接在电源网络与 GND 之间；"
            "要做磁珠/电阻滤波，必须用一个元件把两个网络连起来。"
        )

    # ---- no_connect 检查 ----
    nc_set: set[tuple[str, str]] = set()
    for node in data.get("no_connect", []):
        try:
            ref, pin = split_node(node)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if ref not in pin_table:
            errors.append(f"no_connect: 未知器件 {ref}")
            continue
        if pin not in pin_table[ref]:
            errors.append(f"no_connect: {ref} 没有引脚 {pin}")
            continue
        nc_set.add((ref, pin))
        if (ref, pin) in pin_owner:
            errors.append(f"冲突: {node} 既标 no_connect 又接入网络 {pin_owner[(ref, pin)]}")

    # ---- 引脚语义检查：三条与具体电路无关的规则（见 pin_rules.py）----
    # 放在漏接检查之前，是因为「地脚接到了电源网」比「某个脚忘了接」严重得多，
    # 而回灌给模型的错误条数有上限（MAX_FEEDBACK_ERRORS），不能被后者挤掉。
    placement: dict[tuple[str, str], str | None] = dict(pin_owner)
    for key in nc_set:
        placement.setdefault(key, None)
    semantic_errors = check_pin_semantics(pin_info, placement)
    errors.extend(semantic_errors)
    errors.extend(check_reference_design(data, pin_table))
    errors.extend(check_device_topology(data, pin_table))

    # 普通无源二端器件被旁路：即使模型没有主动声明 series，也应被检查。
    checked_symbols = {"R", "R_Small", "C", "C_Small", "C_Polarized", "C_Polarized_Small",
                       "L", "L_Small", "D", "D_Small", "D_Schottky", "D_Zener", "LED", "LED_Small"}
    for ref, item in bom.items():
        if item.get("lib") != "Device" or item.get("symbol") not in checked_symbols:
            continue
        pins = list(pin_table.get(ref, {}))
        if len(pins) != 2:
            continue
        first, second = (pin_owner.get((ref, pin)) for pin in pins)
        if first is None or second is None or first != second:
            continue
        message = (f"二端器件被短接: {ref}（{item.get('symbol')}）的 {pins[0]}/{pins[1]} "
                   f"脚都在网络 {first}，器件被同一条导线旁路，请检查拓扑")
        zero_ohm = item.get("symbol") in {"R", "R_Small"} and re.fullmatch(
            r"0(?:\.0+)?\s*(?:r|ohm|Ω)?", str(item.get("value", "")).strip(), re.IGNORECASE)
        (warnings if zero_ohm else errors).append(message)

    # ---- 漏接检查：严格模式下算错误 ----
    dangling: list[str] = []
    for ref, pins in pin_table.items():
        for pin, pin_name in pins.items():
            if (ref, pin) in pin_owner or (ref, pin) in nc_set:
                continue
            dangling.append(f"未处理: {ref}.{pin}（{pin_name}）既未连接也未标 no_connect")
    if strict:
        errors.extend(dangling)
    else:
        warnings.extend(dangling)

    stats = {
        "components": len(bom),
        "nets": len(nets),
        "nodes": total_nodes,
        "no_connect": len(nc_set),
        "blocks": data.get("blocks") or {},
        "dangling": len(dangling),
        "semantic": len(semantic_errors),
    }
    return errors, warnings, stats


def format_feedback(errors: list[str], limit: int = MAX_FEEDBACK_ERRORS) -> str:
    """把错误列表整理成适合回灌给模型的文本。"""
    shown = errors[:limit]
    text = "\n".join(f"- {e}" for e in shown)
    if len(errors) > limit:
        text += f"\n- …… 还有 {len(errors) - limit} 条同类问题，请整体修正。"
    return text


def validate(path: str, *, strict: bool = True) -> int:
    """命令行入口：读文件 -> 校验 -> 打印报告。返回 0 通过 / 1 有错误。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        print(f"文件不存在: {path}", file=sys.stderr)
        return 2
    except json.JSONDecodeError as exc:
        print(f"不是合法 JSON: {exc}", file=sys.stderr)
        return 2

    errors, warnings, stats = check_design(data, strict=strict)

    print(f"文件      : {path}")
    print(f"器件      : {stats.get('components', 0)}")
    print(f"网络      : {stats.get('nets', 0)}")
    print(f"网络节点  : {stats.get('nodes', 0)}")
    print(f"no_connect: {stats.get('no_connect', 0)}")
    blocks = stats.get("blocks") or {}
    if blocks:
        print("分块      : " + "  ".join(f"{k}={len(v)}" for k, v in blocks.items()))

    if warnings:
        print(f"\n警告 {len(warnings)} 条：")
        for w in warnings:
            print(f"  ! {w}")
    if errors:
        print(f"\n错误 {len(errors)} 条：", file=sys.stderr)
        for e in errors:
            print(f"  x {e}", file=sys.stderr)
        return 1
    print("\n校验通过：无错误")
    return 0


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "designs/light_alarm.json"
    allow_warn = "--lenient" in sys.argv
    sys.exit(validate(target, strict=not allow_warn))
