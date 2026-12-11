"""symbol_search.py — 从真实符号库里检索候选器件。

为什么不再维护白名单
--------------------
旧方案是 `catalog.py` 里手写 16 个符号的清单，塞进提示词让模型只能从里面挑。
后果是需求一旦超出清单，模型就只能**强行替换**：要"Arduino 最小系统板"，
清单里没有 ATmega328P，它只好选了 ESP32——产出看起来合理，其实答非所问。
而这不是模型的错，是我们把路堵死了。

新方案：符号库有 223 个库、上万个符号，**库才是事实来源**。
程序按需求关键词从库里检索候选，渲染进提示词；模型也可以提出候选之外的
符号，只要它在库里真的存在（`parse_bom_checked` 改为向库求证，而不是对清单）。

中文需求怎么检索英文符号名
--------------------------
KiCad 的描述是英文的（"Arduino compatible..."），需求是中文的。
所以保留一张**语言对照表**（概念 -> 英文检索词），例如
`"单片机" -> mcu/atmega/stm32/esp32`。
它维护的是「词」，不是「器件」：新增一款芯片不需要改这里，
只要库里名字或描述含对应英文词就能被检索到。

缓存
----
首次扫描 223 个库约需数秒，结果缓存在 `out/symbol_index.json`，
按（文件名, 大小, mtime）判断是否失效。
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from catalog import CATALOG
from kicad_env import KiCadNotFound, kicad_symbols

__all__ = ["build_index", "candidates_markdown", "library_names", "search"]

#: 顶层符号 / 描述 / 派生 / 引脚 在 .kicad_sym 里的缩进层级（实测 KiCad 8/9/10 一致）
_SYMBOL_RE = re.compile(r'^\t\(symbol "([^"]+)"')
_DESC_RE = re.compile(r'^\t\t\(property "Description" "([^"]*)"')
_EXTENDS_RE = re.compile(r'^\t\t\(extends "([^"]+)"')
_PIN_RE = re.compile(r'^\t\t\t\(pin ')

#: 索引格式版本；改动扫描逻辑时递增，旧缓存自动失效
_INDEX_VERSION = 2

#: 中文概念 -> 英文检索词。维护的是「翻译」，不是「器件清单」。
CONCEPT_HINTS: dict[str, tuple[str, ...]] = {
    "单片机": ("mcu", "microcontroller", "atmega", "stm32", "esp32", "rp2040", "nrf52"),
    "主控": ("mcu", "microcontroller", "atmega", "stm32", "esp32"),
    "arduino": ("arduino", "atmega", "mcu"),
    "开发板": ("module", "mcu", "arduino"),
    "稳压": ("regulator", "ldo"),
    "降压": ("regulator", "buck", "ldo"),
    "升压": ("boost", "regulator"),
    "电源": ("regulator", "power", "ldo"),
    "充电": ("charger", "battery"),
    "电池": ("battery",),
    "电阻": ("resistor",),
    "电容": ("capacitor",),
    "电感": ("inductor",),
    "二极管": ("diode",),
    "发光二极管": ("led",),
    "led": ("led",),
    "灯": ("led",),
    "三极管": ("transistor", "bjt"),
    "场效应管": ("mosfet", "fet"),
    "mos": ("mosfet",),
    "按键": ("switch", "button", "push"),
    "按钮": ("button", "switch"),
    "开关": ("switch",),
    "排针": ("connector", "conn_01x"),
    "接口": ("connector", "conn_01x"),
    "连接器": ("connector",),
    "晶振": ("crystal", "oscillator"),
    "时钟": ("crystal", "rtc", "oscillator"),
    "实时时钟": ("rtc",),
    "蜂鸣器": ("buzzer",),
    "扬声器": ("speaker", "buzzer"),
    "传感器": ("sensor",),
    "显示屏": ("display", "oled", "lcd"),
    "屏幕": ("display", "oled", "lcd"),
    "串口": ("uart", "serial", "conn_01x"),
    "usb": ("usb",),
    "存储": ("flash", "eeprom"),
    "继电器": ("relay",),
    "保险丝": ("fuse", "polyfuse"),
    "电机": ("motor", "driver"),
    "驱动": ("driver",),
}

USB_SERIAL_HINTS = ("usb-ttl", "usb串口", "usb转串口", "usb 转串口", "usb下载", "usb 下载", "usb-serial", "usb serial")
USB_DATA_CONNECTOR_TERMS = ("usb_b", "usb_b_micro", "usb_c_receptacle_usb2.0_16p")

_IDENTIFIER = r"[a-z0-9_]+(?:[.-][a-z0-9_]+)*"
_SYMBOL_TERM_RE = re.compile(rf"{_IDENTIFIER}(?::{_IDENTIFIER})?")

#: 无论需求是什么都先给模型看的基础件（种子，不是白名单）
SEED_PAIRS: tuple[tuple[str, str], ...] = tuple((lib, sym) for lib, sym, _ in CATALOG)


# ---------------------------------------------------------------- 索引

def library_names() -> list[str]:
    """当前 KiCad 安装里的所有符号库名。"""
    try:
        directory = kicad_symbols()
    except KiCadNotFound:
        return []
    return sorted(p.stem for p in directory.glob("*.kicad_sym"))


def _signature(directory: Path) -> str:
    parts = []
    for path in sorted(directory.glob("*.kicad_sym")):
        stat = path.stat()
        parts.append(f"{path.name}:{stat.st_size}:{int(stat.st_mtime)}")
    return hashlib.sha1("\n".join(parts).encode("utf-8")).hexdigest()


def _scan_file(path: Path) -> list[dict]:
    """从单个 .kicad_sym 里抽出顶层符号的 name / desc / pins / extends。

    为什么要记引脚数：同一系列芯片（ATmega128 / ATmega328P …）在检索里
    得分完全一样，只按字母序排的话，最常用的那颗会被挤到几十名开外。
    按引脚数升序打破平局——"优先小规模、常见封装"是个与具体器件无关的
    通用偏好，而且正好符合"最小系统板"这类需求的直觉。

    派生符号（`(extends ...)`）自身没有引脚，引脚数记 0，由 build_index
    沿继承链补上父符号的引脚数。
    """
    out: list[dict] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out

    current: dict | None = None
    for line in text.splitlines():
        match = _SYMBOL_RE.match(line)
        if match:
            current = {"name": match.group(1), "desc": "", "pins": 0, "extends": ""}
            out.append(current)
            continue
        if current is None:
            continue
        if not current["desc"]:
            desc = _DESC_RE.match(line)
            if desc:
                current["desc"] = desc.group(1)
                continue
        if not current["extends"]:
            parent = _EXTENDS_RE.match(line)
            if parent:
                current["extends"] = parent.group(1)
                continue
        if _PIN_RE.match(line):
            current["pins"] += 1
    return out


def _resolve_pins(symbols: list[dict]) -> None:
    """派生符号沿 extends 链继承父符号的引脚数（同库内解析）。"""
    by_name = {s["name"]: s for s in symbols}
    for symbol in symbols:
        if symbol["pins"]:
            continue
        seen: set[str] = set()
        name = symbol["extends"]
        while name and name not in seen:
            seen.add(name)
            parent = by_name.get(name)
            if parent is None:
                break
            if parent["pins"]:
                symbol["pins"] = parent["pins"]
                break
            name = parent["extends"]


def build_index(cache_path: str | Path = "out/symbol_index.json") -> dict[str, list[tuple[str, str, int]]]:
    """{库名: [(符号名, 描述, 引脚数)]}，带磁盘缓存。"""
    try:
        directory = kicad_symbols()
    except KiCadNotFound:
        return {}

    cache = Path(cache_path)
    signature = _signature(directory)
    if cache.is_file():
        try:
            payload = json.loads(cache.read_text(encoding="utf-8"))
            if (payload.get("version") == _INDEX_VERSION
                    and payload.get("signature") == signature):
                return {
                    lib: [(n, d, int(p)) for n, d, p in rows]
                    for lib, rows in payload["libraries"].items()
                }
        except (OSError, ValueError, KeyError, TypeError):
            pass

    libraries: dict[str, list[tuple[str, str, int]]] = {}
    for path in sorted(directory.glob("*.kicad_sym")):
        symbols = _scan_file(path)
        if not symbols:
            continue
        _resolve_pins(symbols)
        libraries[path.stem] = [(s["name"], s["desc"], s["pins"]) for s in symbols]

    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(
            json.dumps(
                {
                    "version": _INDEX_VERSION,
                    "signature": signature,
                    "libraries": {
                        k: [[n, d, p] for n, d, p in v] for k, v in libraries.items()
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    except OSError:
        pass
    return libraries


# ---------------------------------------------------------------- 检索

def search(
    terms: tuple[str, ...] | list[str],
    *,
    index: dict[str, list[tuple[str, str, int]]] | None = None,
    limit: int = 40,
    per_library: int = 12,
) -> list[tuple[str, str, str, int]]:
    """按英文检索词打分，返回 [(库名, 符号名, 描述, 引脚数)]。

    精确符号名优先于模糊匹配。`per_library` 限制同库的模糊候选。
    """
    if not terms:
        return []
    index = index if index is not None else build_index()
    lowered = [t.lower() for t in terms if t]
    exact_terms = set(lowered)
    model_terms = {term for term in lowered if re.fullmatch(r"[a-z0-9]{4,}", term)
                   and any(char.isdigit() for char in term)}
    scored: list[tuple[int, int, int, str, str, str, int]] = []
    for lib, symbols in index.items():
        lib_lower = lib.lower()
        for name, desc, pins in symbols:
            name_lower = name.lower()
            desc_lower = (desc or "").lower()
            exact = 0
            if f"{lib_lower}:{name_lower}" in exact_terms:
                exact = 2
            elif name_lower in exact_terms:
                exact = 1
            score = 0
            for term in lowered:
                if term in model_terms and name_lower.startswith(term):
                    score += 60
                elif term in name_lower:
                    score += 20
                if term in desc_lower:
                    score += 6
                if term in lib_lower:
                    score += 3
            if exact or score:
                scored.append((exact, score, pins or 9999, lib, name, desc or "", pins))

    # 同分时优先引脚少的（更常见、更小规模的器件），再按库名/符号名稳定排序
    scored.sort(key=lambda item: (-item[0], -item[1], item[2], item[3], item[4]))
    picked: list[tuple[str, str, str, int]] = []
    used: dict[str, int] = {}
    for exact, _score, _pins_key, lib, name, desc, pins in scored:
        if not exact and used.get(lib, 0) >= per_library:
            continue
        used[lib] = used.get(lib, 0) + 1
        picked.append((lib, name, desc, pins))
        if len(picked) >= limit:
            break
    return picked


def _terms_for(requirement: str) -> list[str]:
    """把中文需求翻译成英文检索词。"""
    lowered = requirement.lower()
    terms: list[str] = []
    for concept, english in CONCEPT_HINTS.items():
        if concept in lowered:
            terms.extend(english)
    if any(hint in lowered for hint in USB_SERIAL_HINTS):
        terms.extend(USB_DATA_CONNECTOR_TERMS)
    # 完整型号参与精确匹配，拆开的词继续用于模糊检索。
    terms.extend(term for term in _SYMBOL_TERM_RE.findall(lowered) if len(term) >= 3)
    terms.extend(re.findall(r"[a-z][a-z0-9_]{2,}", lowered))
    seen: set[str] = set()
    ordered: list[str] = []
    for term in terms:
        if term not in seen:
            seen.add(term)
            ordered.append(term)
    return ordered


def candidates_markdown(requirement: str, *, limit: int = 40) -> str:
    """渲染成提示词里给模型看的候选清单（来自真实符号库）。"""
    index = build_index()
    if not index:
        # 没有 KiCad 时退回种子表，至少离线 fixture 模式还能跑
        lines = ["| 库名 | 符号名 | 说明 |", "| --- | --- | --- |"]
        for lib, sym, desc in CATALOG:
            lines.append(f"| `{lib}` | `{sym}` | {desc} |")
        return "\n".join(lines)

    seeds = "\n".join(f"`{lib}:{sym}`" for lib, sym in SEED_PAIRS)
    hits = search(_terms_for(requirement), index=index, limit=limit)
    rows = ["| 库名 | 符号名 | 脚数 | 描述 |", "| --- | --- | --- | --- |"]
    for lib, name, desc, pins in hits:
        safe = (desc or "").replace("|", "/")[:60]
        rows.append(f"| `{lib}` | `{name}` | {pins} | {safe} |")

    return (
        f"**基础件**（任何设计都可能用到）：{seeds}\n\n"
        f"**按需求从符号库检索到的候选**（共 {len(library_names())} 个库，"
        f"命中 {len(hits)} 个）：\n\n" + "\n".join(rows)
    )
