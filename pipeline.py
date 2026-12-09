"""pipeline.py — 提示词渲染、工具查询、结构化解析。

这一层是作业第 3 页说的「三个要素」的落点：

  提示词     prompts/*.md，用 {{占位符}} 注入上下文
  工具调用   从 KiCad 符号库实时查引脚表，作为事实喂给模型
  反馈闭环   JSON 解析 / schema 校验失败时，把错误回灌给模型重试

为什么要把引脚表塞进提示词
--------------------------
模型最容易犯的错是「凭记忆写引脚号」。DS3231 的 GND 是 5~13 脚、
ESP32 的 IO21 是第 33 脚——这些它记不准。与其祈祷它记住，不如把符号库
查出来的真实引脚表明明白白给它，把「记忆题」变成「抄写题」。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from blocks import block_catalog_text
from device_rules import port_functions
from net_repair import normalize_raw_connections
from schema import BomItem, BomStage, ConnectionStage, Design, Net
from symbol_lib import load_symbol, symbol_pins
from symbol_search import candidates_markdown

PROMPT_DIR = Path(__file__).parent / "prompts"


# ---------------------------------------------------------------- 提示词

def load_prompt(name: str) -> str:
    path = PROMPT_DIR / f"{name}.md"
    if not path.is_file():
        raise FileNotFoundError(f"找不到提示词模板: {path}")
    return path.read_text(encoding="utf-8")


def render(template: str, **values: str) -> str:
    """把 {{KEY}} 替换成对应内容。"""
    out = template
    for key, val in values.items():
        out = out.replace(f"{{{{{key}}}}}", val)
    return out


def build_bom_request(requirement: str) -> tuple[str, str]:
    """步骤 02：自然语言 -> BOM。返回 (system, user)。

    可用符号不再是写死的白名单，而是按需求从真实符号库里检索出来的候选
    （见 symbol_search.py）。库才是事实来源，需求变了不用改代码。
    """
    template = load_prompt("bom")
    user = render(
        template,
        REQUIREMENT=requirement.strip(),
        CATALOG=candidates_markdown(requirement),
    )
    system = "你是资深硬件工程师。你只输出严格合法的 JSON，不输出任何多余文字。"
    return system, user


def pin_tables(bom: BomStage) -> str:
    """从符号库查出每个器件的真实引脚，渲染成 Markdown 表。"""
    blocks: list[str] = []
    for item in bom.bom:
        try:
            pins = symbol_pins(load_symbol(item.lib, item.symbol))
        except Exception as exc:  # noqa: BLE001 - 白名单外的符号要显式报出来
            blocks.append(
                f"### {item.ref}  ({item.lib}:{item.symbol})\n"
                f"**错误：无法从符号库加载该符号（{exc}）**"
            )
            continue
        rows = "，".join(
            f"`{num}`={name}" if name else f"`{num}`"
            for num, name in sorted(pins.items(), key=lambda kv: _pin_sort_key(kv[0]))
        )
        functions = port_functions(item.lib, item.symbol, pins)
        if functions:
            rows += "\n数据手册补充的复用功能（按端口名匹配当前封装）：" + "，".join(
                f"`{number}`={pins[number]}/{function}" for number, function in functions.items())
        blocks.append(f"### {item.ref}  （{item.lib}:{item.symbol}，{len(pins)} 脚）\n{rows}")
    return "\n\n".join(blocks)


def _pin_sort_key(pin: str):
    """引脚号按数字排序：1,2,10 而不是 1,10,2。"""
    return (0, int(pin)) if pin.isdigit() else (1, pin)


def bom_summary(bom: BomStage) -> str:
    """给 03 步看的清单摘要（含位号、符号、参数）。"""
    lines = ["| 位号 | 符号 | 参数值 |", "| --- | --- | --- |"]
    for item in bom.bom:
        lines.append(f"| {item.ref} | `{item.lib}:{item.symbol}` | {item.value} |")
    return "\n".join(lines)


def build_connection_request(requirement: str, bom: BomStage) -> tuple[str, str]:
    """步骤 03：BOM + 真实引脚表 -> 引脚级连接。"""
    template = load_prompt("connections")
    user = render(
        template,
        REQUIREMENT=requirement.strip(),
        BOM=bom_summary(bom),
        PIN_TABLES=pin_tables(bom),
        BLOCK_CATALOG=block_catalog_text(),
    )
    system = "你是资深硬件工程师。你只输出严格合法的 JSON，不输出任何多余文字。"
    return system, user


def build_revise_request(design_json: str, instruction: str, context: dict | None = None) -> tuple[str, str]:
    """步骤 05：按追问修改已有设计。"""
    template = load_prompt("revise")
    user = render(template, DESIGN=design_json.strip(), INSTRUCTION=instruction.strip())
    user += "\n\n## 现有器件实际引脚\n" + pin_tables(BomStage.model_validate(load_model_json(design_json)))
    user += "\n\n## 新器件候选\n" + candidates_markdown(instruction)
    if context:
        user += ("\n\n# 会话上下文（历史仅作参考，以当前设计和本轮明确修改为准）\n"
                 + json.dumps(context, ensure_ascii=False))
    system = "你是资深硬件工程师。你只输出严格合法的 JSON，不输出任何多余文字。"
    return system, user


# ---------------------------------------------------------------- 解析

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.MULTILINE)


def extract_json(text: str) -> str:
    """从模型回答里挖出 JSON：容忍代码围栏和前后废话。"""
    cleaned = _FENCE_RE.sub("", text).strip()
    if cleaned.startswith("["):
        raise ValueError('JSON 顶层必须是一个对象，不能是数组或功能块说明。连接示例：{"pin_nets":{"J1.1":"+5V","R1.1":"+5V"}}。')
    start = cleaned.find("{")
    if start < 0:
        raise ValueError(f"回答里找不到 JSON 对象，开头是：{text[:120]!r}")
    # 括号配平，找到与首个 { 匹配的 }
    depth = 0
    in_str = False
    escape = False
    for i, ch in enumerate(cleaned[start:], start):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return cleaned[start:i + 1]
    raise ValueError("JSON 括号未闭合，回答可能被截断了")


def decode_unique_json(text: str):
    """解码一份完整 JSON，拒绝解码器静默覆盖重复键。"""
    def unique_pairs(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f"JSON 键重复: {key!r}")
            obj[key] = value
        return obj

    return json.loads(text, object_pairs_hook=unique_pairs)


def load_model_json(text: str) -> dict:
    """提取并解析电路生成阶段使用的 JSON 对象。"""
    extracted = extract_json(text)
    try:
        return decode_unique_json(extracted)
    except json.JSONDecodeError as exc:
        # 原始回答不修改；给模型具体位置，避免只有英文异常导致连续重复错误。
        lines = extracted.splitlines()
        nearby = "\n".join(f"{i + 1}: {lines[i]}" for i in range(
            max(0, exc.lineno - 3), min(len(lines), exc.lineno + 1)))
        raise ValueError(
            f"JSON 语法错误：第 {exc.lineno} 行第 {exc.colno} 列，{exc.msg}。\n"
            f"附近原文：\n{nearby}\n"
            "请检查数组必须用 ] 结束、对象用 } 结束，相邻项用逗号分隔；"
            "例如 assertions 是数组，末尾必须为 ]，不能写成 }。重新输出完整合法 JSON。"
        ) from exc


def parse_bom(text: str) -> BomStage:
    return BomStage.model_validate(load_model_json(text))


def parse_connections(text: str) -> ConnectionStage:
    """解析步骤 03 的输出。

    注意这里比 `parse_bom` 多一步：先在**原始 dict** 上做网络别名归一化
    （见 net_repair.py）。因为 `Net` 校验器看到 nodes 里有网络名会直接抛格式错误，
    必须在 pydantic 之前把这些机械性歧义消化掉。
    """
    cleaned = _FENCE_RE.sub("", text).strip()
    if cleaned.startswith("["):
        wrapped = decode_unique_json(cleaned)
        if (not isinstance(wrapped, list) or len(wrapped) != 1
                or not isinstance(wrapped[0], dict)
                or not (wrapped[0].keys() & {"pin_nets", "nets"})
                or isinstance(wrapped[0].get("nets"), dict)):
            raise ValueError('JSON 顶层必须是一个对象，不能是 BOM 或功能块数组。请用 {"pin_nets":{"J1.1":"+5V","R1.1":"+5V"}}。')
        payload = wrapped[0]
    else:
        payload = load_model_json(text)
    if "pin_nets" not in payload and "nets" not in payload:
        raise ValueError('缺少顶层 pin_nets。请用一个对象给出所有器件的引脚到网络映射，不要输出功能块说明。')
    unknown = payload.keys() - ConnectionStage.model_fields.keys() - {"pin_nets"}
    if unknown:
        raise ValueError(f"接线阶段包含未定义字段：{', '.join(sorted(unknown))}。仅输出接线对象。")
    if isinstance(payload.get("nets"), dict):
        raise ValueError('引脚到网络的对象应放在 pin_nets 字段，nets 字段只接受网络数组。请输出整板连线。')
    if "pin_nets" in payload:
        if payload.get("nets"):
            raise ValueError("pin_nets 与 nets 不能同时提供连接，请只保留一种表示")
        assignments = payload.pop("pin_nets")
        if not isinstance(assignments, dict):
            raise ValueError("pin_nets 必须是 {引脚: 网络名} 对象")
        groups: dict[str, list[str]] = {}
        for node, name in assignments.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"pin_nets[{node!r}] 必须是非空网络名")
            groups.setdefault(name, []).append(node)
        payload["nets"] = [{"name": name, "nodes": nodes} for name, nodes in groups.items()]
    payload = normalize_raw_connections(payload)
    return ConnectionStage.model_validate(payload)


def apply_revision(original: dict, response: str) -> Design:
    """Apply explicitly named edits to a fresh copy of the current design."""
    edit = load_model_json(response)
    allowed = {"remove", "components", "pin_nets", "params", "assertions", "blocks"}
    if not edit or edit.keys() - allowed:
        raise ValueError("仅接受修改字段 remove、components、pin_nets、params、assertions、blocks")
    data = Design.model_validate(original).model_dump()
    remove = edit.get("remove", [])
    if not isinstance(remove, list) or any(not isinstance(ref, str) for ref in remove):
        raise ValueError("remove 必须为要删除的位号数组")
    parts = {p["ref"]: p for p in data["bom"]}
    if set(remove) - parts.keys():
        raise ValueError("要删除的位号不在当前 BOM")
    for ref in remove:
        parts.pop(ref, None)
    changes = edit.get("components", {})
    if not isinstance(changes, dict):
        raise ValueError("components 必须为按位号索引的对象")
    replaced_pins = {}
    for ref, fields in changes.items():
        if ref in remove or not isinstance(fields, dict) or fields.keys() - (BomItem.model_fields.keys() - {"ref"}):
            raise ValueError(f"{ref}: 元件修改有无效字段，或同一位号同时删除和修改")
        previous = parts.get(ref, {})
        if not previous and {"lib", "symbol", "value", "footprint"} - fields.keys():
            raise ValueError(f"新增器件 {ref} 必须提供 lib、symbol、value 和 footprint")
        part = BomItem.model_validate({**previous, **fields, "ref": ref})
        if (part.lib, part.symbol) != (previous.get("lib"), previous.get("symbol")):
            try:
                replaced_pins[ref] = symbol_pins(load_symbol(part.lib, part.symbol))
            except (FileNotFoundError, KeyError, ValueError) as exc:
                raise ValueError(f"{ref}: 找不到符号 {part.lib}:{part.symbol}，{exc}") from exc
        parts[ref] = part.model_dump()
    data["bom"] = list(parts.values())
    data["blocks"] = {block: [ref for ref in refs if ref in parts] for block, refs in data["blocks"].items()}
    for key in ("params", "blocks"):
        if key in edit:
            if not isinstance(edit[key], dict):
                raise ValueError(f"{key} 必须是对象")
            data[key].update(edit[key])
    if "assertions" in edit:
        data["assertions"] = edit["assertions"]

    def pin_remains(node):
        ref, pin = node.rsplit(".", 1)
        return ref in parts and (ref not in replaced_pins or pin in replaced_pins[ref])

    net_map = {node: net["name"] for net in data["nets"] for node in net["nodes"] if pin_remains(node)}
    disconnected = {node for node in data["no_connect"] if pin_remains(node)}
    links = edit.get("pin_nets", {})
    if not isinstance(links, dict):
        raise ValueError("pin_nets 必须是引脚到网络名或 null 的映射")
    for node, net in links.items():
        ref, sep, pin = node.rpartition(".")
        if not sep or ref not in parts:
            raise ValueError(f"{node}: 修改引用了不存在的器件引脚")
        if ref not in replaced_pins:
            part = parts[ref]
            replaced_pins[ref] = symbol_pins(load_symbol(part["lib"], part["symbol"]))
        if pin not in replaced_pins[ref]:
            raise ValueError(f"{node}: 修改引用了不存在的器件引脚，可选引脚为 {', '.join(replaced_pins[ref])}")
        if net is not None and (not isinstance(net, str) or not net.strip()):
            raise ValueError(f"{node}: 请输入非空网络名或 null")
        if net is None:
            net_map.pop(node, None)
            disconnected.add(node)
        else:
            net_map[node] = net
            disconnected.discard(node)
    original_refs = {part["ref"] for part in original["bom"]}
    missing_new_pins = [f"{ref}.{pin}" for ref in sorted(parts.keys() - original_refs) for pin in replaced_pins[ref]
                        if f"{ref}.{pin}" not in links]
    if missing_new_pins:
        raise ValueError("新增器件必须显式连接或断开每个引脚：" + ", ".join(missing_new_pins[:12]))
    groups = {}
    for node, net in net_map.items():
        groups.setdefault(net, []).append(node)
    if single := [f"{name}（{nodes[0]}）" for name, nodes in groups.items() if len(nodes) == 1]:
        raise ValueError("修改后网络只剩一个引脚，请接入第二个引脚或显式断开该引脚：" + ", ".join(single))
    data["nets"] = [Net(name=name, nodes=nodes).model_dump() for name, nodes in groups.items()]
    data["no_connect"] = sorted(disconnected)
    return Design.model_validate(data)
