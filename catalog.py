"""catalog.py — 基础件种子表（**不是**白名单）。

角色变了
--------
早期这里是唯一的可选符号集合：模型只能在这 16 项里挑。代价是需求一旦超出
清单就只能强行替换——要「Arduino 最小系统板」，清单里没有 ATmega328P，
模型只好选了 ESP32，产出看着合理其实答非所问。

现在可选符号由 `symbol_search.py` 从真实符号库（223 个库、上万个符号）里
按需求检索，**库才是事实来源**。这张表退化成「种子」：

  - 检索不到东西时（比如没装 KiCad）的兜底清单
  - 无论什么需求都先给模型看的基础件（R / C / LED / 排针 / 按键）

它不再是一道门禁。`agent.parse_bom_checked` 已经改为向符号库求证，
任何库里真实存在的符号都能通过。

新增器件时，先确认库里有、再用 `python catalog.py` 验一遍。
"""
from __future__ import annotations

#: (库名, 符号名, 用途说明) —— 种子，不是白名单
CATALOG: list[tuple[str, str, str]] = [
    # ---- 无源器件 ----
    ("Device", "R", "电阻"),
    ("Device", "C", "电容"),
    ("Device", "Polyfuse", "自恢复保险丝"),
    # ---- 分立半导体 ----
    ("Device", "LED", "发光二极管（引脚 1=K 阴极，2=A 阳极）"),
    ("Device", "D_Schottky", "肖特基二极管（引脚 1=K 阴极，2=A 阳极）"),
    ("Transistor_FET", "AO3400A", "N 沟道 MOSFET，3A（引脚 1=G 2=S 3=D）"),
    # ---- 电源 ----
    ("Regulator_Linear", "AMS1117-3.3", "3.3V/1A LDO（引脚 1=GND 2=VO 3=VI）"),
    ("Device", "Battery_Cell", "单节电池（引脚 1=+ 2=-）"),
    # ---- 主控与时钟 ----
    ("RF_Module", "ESP32-WROOM-32", "ESP32 无线模组，39 脚"),
    ("Timer_RTC", "DS3231M", "高精度 I2C 实时时钟，带硬件闹钟，SO-16"),
    # ---- 人机交互 ----
    ("Switch", "SW_Push", "轻触按键"),
    ("Connector_Generic", "Conn_01x02", "2 针排针"),
    ("Connector_Generic", "Conn_01x04", "4 针排针"),
    ("Connector_Generic", "Conn_01x06", "6 针排针"),
    # ---- 声光 ----
    ("Device", "Buzzer", "有源蜂鸣器（引脚 1=+ 2=-）"),
]


def catalog_text() -> str:
    """渲染成提示词里给模型看的清单。"""
    lines = ["| 库名 | 符号名 | 说明 |", "| --- | --- | --- |"]
    for lib, sym, desc in CATALOG:
        lines.append(f"| `{lib}` | `{sym}` | {desc} |")
    return "\n".join(lines)


def allowed_pairs() -> set[tuple[str, str]]:
    return {(lib, sym) for lib, sym, _ in CATALOG}


def validate_catalog() -> int:
    """自检：清单里每个符号都能在 KiCad 库里加载出来（防止白名单本身是错的）。"""
    from symbol_lib import load_symbol, symbol_pins

    bad = 0
    for lib, sym, _ in CATALOG:
        try:
            pins = symbol_pins(load_symbol(lib, sym))
        except Exception as exc:  # noqa: BLE001
            print(f"x {lib}:{sym} -> {exc}")
            bad += 1
            continue
        print(f"ok {lib}:{sym}  ({len(pins)} 脚)")
    print(f"\n共 {len(CATALOG)} 个符号，失败 {bad} 个")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(validate_catalog())
