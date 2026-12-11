"""Read PCB annotation positions and supporting evidence from published KiCad artifacts."""
from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from sexpr import child, children, parse_file, value_of


@dataclass
class Annotation:
    ref: str
    category: str
    note: str
    value: str
    symbol: str
    footprint: str
    position: tuple[float, float]
    anchor: tuple[float, float]
    pins: list[tuple[str, str, str, str]]


def describe_part(part: dict, nets: set[str]) -> tuple[str, str]:
    library, symbol = part["lib"], part["symbol"]
    ground = {net for net in nets if net.upper().lstrip("/") in {"GND", "AGND", "DGND", "PGND"}}
    supply = {net for net in nets if re.fullmatch(
        r"(?:VCC|VDD|VBUS|VIN|VOUT)(?:[_0-9A-Z]*)|\+?\d+(?:V\d*|\.\d+V)", net.upper().lstrip("/"))}
    signals = nets - ground - supply
    has_power = bool(supply and ground)
    if library.startswith("Regulator_"):
        return "电源", "负责电源转换或稳压。可沿输入、输出与地引脚查看两侧电源网络和并联电容。"
    if symbol.startswith("USB_C_Receptacle"):
        return "接口", "USB‑C 插座。顺着供电脚看电源入口，顺着 CC 引脚看配置电阻。实际使用的引脚列在下方。"
    if library.startswith("Connector"):
        return "接口", "把板内网络引到外部设备。逐脚表给出了板上实际分配，可用来核对外接线序。"
    if library.startswith(("MCU_", "RF_Module")) or library == "MCU_Module":
        return "主控", "处理信号或执行控制逻辑。可从逐脚表追踪供电、控制脚和外部接口，确认各网络接到哪些器件。"
    if library.startswith("Switch") or symbol.startswith("SW_"):
        if symbol.startswith("SW_Push") and ground and len(signals) == 1 and len(nets) == 2:
            return "控制", f"闭合时把 {next(iter(signals))} 接地。可沿该网络查看受控输入及其偏置器件。"
        return "控制", "操作开关会改变相应触点间的连接。触点所属网络见下表。"
    if library == "Device" and re.match(r"^C(?:_|$)", symbol):
        if has_power:
            return "电源", f"该电容跨接 {', '.join(sorted(supply))} 与 {', '.join(sorted(ground))}，可用于滤波或去耦。"
        if ground and len(signals) == 1 and len(nets) == 2:
            return "控制", f"该电容接在 {next(iter(signals))} 与地之间。可在同网端点中查找偏置电阻和受控引脚。"
    if library == "Device" and re.match(r"^R(?:_|$)", symbol) and len(nets) == 2 and len(signals) == 1:
        signal = next(iter(signals))
        if supply:
            return "控制", f"该电阻将 {signal} 拉向 {next(iter(supply))}，可用来设置该信号的默认高电平。"
        if ground:
            return "控制", f"该电阻将 {signal} 拉向 {next(iter(ground))}，可用于设置输入默认状态或接口配置。"
    if library.startswith(("Timer", "Amplifier", "Driver", "Sensor", "Interface")):
        return "信号", "从下方的引脚名称和网络可以查看信号如何进入器件，以及输出连接到哪些位号。"
    return "器件", "按下方的实际引脚网络追踪器件在电路中的连接。"


def load_annotations(board_path: Path, preview_path: Path, netlist_path: Path, design: dict):
    board = parse_file(str(board_path))
    outline = next((item for item in children(board, "gr_rect") if value_of(item, "layer") == "Edge.Cuts"), None)
    if outline is None:
        raise ValueError("找不到与预览对应的矩形板框。")
    left, top = map(float, child(outline, "start")[1:3])
    right, bottom = map(float, child(outline, "end")[1:3])
    left, right = sorted((left, right))
    top, bottom = sorted((top, bottom))
    with preview_path.open(encoding="utf-8-sig") as preview:
        viewbox = re.search(r'\bviewBox="([^"]+)"', preview.read(4096))
    if viewbox is None:
        raise ValueError("PCB 预览缺少坐标范围。")
    offset_x, offset_y, width, height = map(float, viewbox[1].split())
    if (not all(map(math.isfinite, (left, top, right, bottom, offset_x, offset_y, width, height)))
            or min(width, height) <= 0
            or abs(width - (right - left)) > 0.5 or abs(height - (bottom - top)) > 0.5):
        raise ValueError("PCB 预览与板框的尺寸不一致。")

    netlist = parse_file(str(netlist_path))
    pin_labels = {}
    for net in children(child(netlist, "nets") or [], "net"):
        for node in children(net, "node"):
            endpoint = (value_of(node, "ref"), value_of(node, "pin"))
            pin_labels[endpoint] = value_of(node, "pinfunction") or ""
    by_ref = defaultdict(list)
    for net in design.get("nets", []):
        for node in net["nodes"]:
            ref, pin = node.split(".", 1)
            peers = "、".join(other for other in net["nodes"] if not other.startswith(f"{ref}."))
            by_ref[ref].append((pin, pin_labels.get((ref, pin), ""), net["name"], peers))
    for node in design.get("no_connect", []):
        ref, pin = node.split(".", 1)
        by_ref[ref].append((pin, pin_labels.get((ref, pin), ""), "标记未连接", ""))

    parts = {part["ref"]: part for part in design.get("bom", [])}
    annotations = []
    for footprint in children(board, "footprint"):
        reference = next((prop[2] for prop in children(footprint, "property") if prop[1] == "Reference"), None)
        if reference is None:  # Older KiCad footprints used fp_text for the reference.
            reference = next((item[2] for item in children(footprint, "fp_text") if item[1] == "reference"), None)
        if reference not in parts:
            continue
        x, y = map(float, child(footprint, "at")[1:3])
        anchor = ((x - left - offset_x) / width * 100, (y - top - offset_y) / height * 100)
        if not all(0 <= point <= 100 for point in anchor):
            continue
        part = parts[reference]
        pins = by_ref[reference]
        category, note = describe_part(part, {row[2] for row in pins if row[2] != "标记未连接"})
        pins.sort(key=lambda row: (not row[0].isdigit(), int(row[0]) if row[0].isdigit() else row[0]))
        annotations.append(Annotation(reference, category, note, part["value"], part["symbol"], footprint[1],
                                      (x - left, y - top), anchor, pins))
    order = {"电源": 0, "主控": 1, "接口": 2, "控制": 3, "信号": 4, "器件": 5}
    annotations.sort(key=lambda item: (order[item.category], re.sub(r"\d+$", "", item.ref),
                                       int(re.search(r"\d+$", item.ref)[0]) if re.search(r"\d+$", item.ref) else 0))
    return width / height, annotations
