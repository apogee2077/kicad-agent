"""generate.py — 设计 JSON → 原理图 → 网表 → 连通性比对。

为什么要比对
------------
生成器最容易犯的错是「画出来了但没连上」：旋转角度算错一点，引脚坐标就偏
半个网格，导线接不到引脚，KiCad 不会报错，只是那个引脚变成悬空。肉眼很难
发现，网表里却清清楚楚。

所以这里不看图，只看**连通性分区**：把设计里的网络和网表里的网络都表示成
「引脚集合的集合」，两者必须完全相等。

    设计： { {BT1.1, R1.1}, {BT1.2, D1.1}, ... }
    网表： { {BT1.1, R1.1}, {BT1.2, D1.1}, ... }

这样比对与网络**名字**无关，只关心「哪些脚连在一起」——正是我们要验证的东西。

用法
----
    python generate.py designs/light_alarm.json
    python generate.py designs/light_alarm.json out/custom.kicad_sch
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from kicad_env import KiCadNotFound, kicad_cli
from sch_writer import build_schematic
from sexpr import child, children, parse_file, value_of


class NetlistMismatch(ValueError):
    """KiCad exported a netlist whose connections differ from the intended design."""


class NetlistExecutionError(RuntimeError):
    """Netlist export could not produce readable evidence."""


def design_partition(design: dict) -> set[frozenset[str]]:
    """设计里的连通性：每个网络的引脚集合。"""
    part: set[frozenset[str]] = set()
    for net in design["nets"]:
        nodes = frozenset(net["nodes"])
        if len(nodes) >= 2:
            part.add(nodes)
    return part


def netlist_partition(net_path: Path) -> tuple[set[frozenset[str]], dict[frozenset[str], str]]:
    """从 kicad-cli 导出的网表重建连通性，并记下网络名（便于报错）。"""
    return _read_partition(parse_file(str(net_path)))


def _read_partition(tree: list) -> tuple[set[frozenset[str]], dict[frozenset[str], str]]:
    nets_node = child(tree, "nets")
    part: set[frozenset[str]] = set()
    names: dict[frozenset[str], str] = {}
    if nets_node is None:
        raise ValueError("缺少 nets 段")
    for net in children(nets_node, "net"):
        # 以 # 开头的虚器件（如 #FLG01 PWR_FLAG）不属于电路连接，排除掉
        nodes = frozenset(
            f"{value_of(n, 'ref')}.{value_of(n, 'pin')}"
            for n in children(net, "node")
            if not (value_of(n, "ref") or "").startswith("#")
        )
        if len(nodes) >= 2:
            part.add(nodes)
            names[nodes] = value_of(net, "name") or "<unnamed>"
    return part, names


def verify_schematic_connectivity(design: dict, schematic: Path, net_path: Path) -> int:
    """Export a fresh netlist and validate its connections before retaining it."""
    with tempfile.TemporaryDirectory(prefix="netlist-", dir=net_path.parent) as directory:
        exported = Path(directory) / net_path.name
        try:
            result = subprocess.run(
                [str(kicad_cli()), "sch", "export", "netlist", "--format", "kicadsexpr",
                 "-o", str(exported), str(schematic)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired, KiCadNotFound) as exc:
            raise NetlistExecutionError(f"KiCad 网表导出无法执行：{exc}") from exc
        if result.returncode != 0 or not exported.is_file():
            detail = (result.stderr or result.stdout or "未产生网表")[-1000:].strip()
            raise NetlistExecutionError(f"KiCad 网表导出失败（{result.returncode}）：{detail}")
        try:
            tree = parse_file(str(exported))
            actual, names = _read_partition(tree)
        except (OSError, ValueError, IndexError) as exc:
            raise NetlistExecutionError(f"KiCad 网表无法读取：{exc}") from exc
        exported.replace(net_path)

    expected = design_partition(design)
    details = []
    if "bom" in design:
        components = child(tree, "components")
        if components is None:
            raise NetlistExecutionError("KiCad 网表缺少 components 段")
        exported = {ref: item for item in children(components, "comp")
                    if (ref := value_of(item, "ref")) and not ref.startswith("#")}
        expected_parts = {item["ref"]: item for item in design["bom"]}
        if missing := expected_parts.keys() - exported.keys():
            details.append(f"网表缺少器件：{', '.join(sorted(missing))}")
        if extra := exported.keys() - expected_parts.keys():
            details.append(f"网表多出器件：{', '.join(sorted(extra))}")
        fields = (("value", "器件值"), ("footprint", "封装"))
        for ref in sorted(exported.keys() & expected_parts.keys()):
            for key, label in fields:
                wanted = expected_parts[ref].get(key)
                found = value_of(exported[ref], key)
                if wanted and wanted != found:
                    details.append(f"{ref} {label}：设计为 {wanted!r}，网表为 {found!r}")
    if expected != actual:
        for nodes in sorted(expected - actual, key=sorted)[:8]:
            details.append(f"设计预期的连接：{', '.join(sorted(nodes))}")
        for nodes in sorted(actual - expected, key=sorted)[:8]:
            details.append(f"网表实际的连接 {names[nodes]}：{', '.join(sorted(nodes))}")
    if details:
        summary = "\n".join(details[:16])
        if len(details) > 16:
            summary += f"\n另有 {len(details) - 16} 项差异"
        raise NetlistMismatch("原理图网表与设计不一致。\n" + summary)
    return len(actual)


def generate_schematic(design: dict, out_path: Path) -> None:
    """Write and verify a schematic, preserving details for the calling workflow."""
    sch, warnings = build_schematic(design)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # 必须显式 UTF-8：kiutils 的 to_file() 用系统 locale，中文 Windows 是 GBK，
    # 符号属性里含 µ 之类的字符会直接写崩。
    out_path.write_text(sch.to_sexpr(), encoding="utf-8")

    print(f"原理图    : {out_path}  ({out_path.stat().st_size} 字节)")
    print(f"图纸      : {sch.paper.paperSize}")
    print(f"器件      : {len(sch.schematicSymbols)}")
    print(f"内嵌符号  : {len(sch.libSymbols)}")
    print(f"导线 stub : {len(sch.graphicalItems)}")
    print(f"网络标签  : {len(sch.labels)}")
    print(f"no_connect: {len(sch.noConnects)}")

    if warnings:
        print(f"\n生成期问题 {len(warnings)} 条：")
        for w in warnings[:20]:
            print(f"  ! {w}")
        if len(warnings) > 20:
            print(f"  ... 还有 {len(warnings) - 20} 条")

    count = verify_schematic_connectivity(design, out_path, out_path.with_suffix(".net"))
    print(f"\n连通性比对: PASS（{count} 个多引脚网络）")


def main(argv: list[str]) -> int:
    design_path = Path(argv[1] if len(argv) > 1 else "designs/light_alarm.json")
    design = json.loads(design_path.read_text(encoding="utf-8"))
    out_path = Path(argv[2]) if len(argv) > 2 else Path("out") / f"{design_path.stem}.kicad_sch"
    try:
        generate_schematic(design, out_path)
    except (NetlistMismatch, NetlistExecutionError) as exc:
        print(f"\n连通性比对: FAIL\n{exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
