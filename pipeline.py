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
from device_rules import port_functions, symbol_pin_functions
from net_repair import normalize_raw_connections
from schema import BomItem, BomStage, ConnectionStage, Design, Net
from symbol_lib import load_symbol, symbol_pin_details, symbol_pins
from symbol_search import candidates_markdown

PROMPT_DIR = Path(__file__).parent / "prompts"


class ConnectionTopologyError(ValueError):
    """A parseable connection candidate cannot pass electrical validation."""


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
            details = symbol_pin_details(load_symbol(item.lib, item.symbol))
        except Exception as exc:  # noqa: BLE001 - 白名单外的符号要显式报出来
            blocks.append(
                f"### {item.ref}  ({item.lib}:{item.symbol})\n"
                f"**错误：无法从符号库加载该符号（{exc}）**"
            )
            continue
        pins = {number: pin.name for number, pin in details.items()}
        rows = "，".join(
            f"`{number}`={pin.name or '~'} ({pin.type})" if pin.type else f"`{number}`={pin.name or '~'}"
            for number, pin in sorted(details.items(), key=lambda entry: _pin_sort_key(entry[0]))
        )
        functions = port_functions(item.lib, item.symbol, pins)
        if functions:
            rows += "\n数据手册补充的复用功能（按端口名匹配当前封装）：" + "，".join(
                f"`{number}`={pins[number]}/{function}" for number, function in functions.items())
        symbol_functions = symbol_pin_functions(item.lib, item.symbol, pins)
        if symbol_functions:
            rows += "\nKiCad 符号图形标示的引脚功能：" + "，".join(
                f"`{number}`={function}" for number, function in symbol_functions.items())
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
    system = ('你是电路设计修订工具。只返回一个 JSON 对象。'
              '修改用 {"components":{"位号":{"字段":"值"}},"pin_nets":{"位号.脚号":"网络"}} 表示。'
              '禁止操作数组和完整设计。仅提交本轮必需的字段。')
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
                if cleaned[i + 1:].lstrip().startswith(("{", "[")):
                    raise ValueError("回复中包含多个 JSON 值，只能提交一个完整结果")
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


def decode_model_reply(text: str):
    """Decode one reply and unwrap recognized gateway envelopes as inert JSON."""
    cleaned = re.sub(r"\A```(?:json)?\s*(.*?)\s*```\Z", r"\1",
                     text.strip().removeprefix("\ufeff"), flags=re.IGNORECASE | re.DOTALL)
    payload = decode_unique_json(cleaned)
    envelope = payload[0] if isinstance(payload, list) and len(payload) == 1 else payload
    if not isinstance(envelope, dict):
        return payload

    serialized = None
    if envelope.keys() == {"role", "content"} and envelope["role"] == "assistant":
        serialized = envelope["content"]
    elif envelope.keys() == {"text"}:
        serialized = envelope["text"]
    elif (envelope.keys() == {"id", "function", "type"} and envelope["type"] == "function"
          and isinstance(envelope["id"], str)):
        function = envelope["function"]
        if isinstance(function, dict) and function.keys() == {"name", "arguments"} and isinstance(function["name"], str):
            serialized = function["arguments"]
    if not isinstance(serialized, str):
        return payload
    inner = decode_unique_json(serialized)
    if not isinstance(inner, dict):
        raise ValueError("包装内必须包含一个完整的 JSON 对象")
    return inner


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
    cleaned = _FENCE_RE.sub("", text).strip().removeprefix("\ufeff")
    try:
        payload = decode_model_reply(cleaned)
    except json.JSONDecodeError:
        payload = load_model_json(cleaned)
    if isinstance(payload, list):
        rows = payload
        if len(rows) == 1 and isinstance(rows[0], dict) and "bom" in rows[0]:
            payload = rows[0]
        elif rows and all(isinstance(row, dict) and {"ref", "lib", "symbol", "value", "footprint"} <= row.keys()
                          and row.keys() <= BomItem.model_fields.keys() for row in rows):
            payload = {"bom": rows}
        else:
            raise ValueError('BOM 需要 {"bom":[...]}，或一组包含位号、符号库、符号、值和封装的器件。')
    if not isinstance(payload, dict) or "bom" not in payload:
        raise ValueError('BOM 缺少 bom 字段，请返回 {"bom":[...]}。')
    bom_fields = BomStage.model_fields.keys()
    # 有些网关回复同时给出选型和接线。BOM 阶段只采纳选型，后续仍按真实引脚重新生成接线。
    if unknown := payload.keys() - bom_fields - ConnectionStage.model_fields.keys() - {"pin_nets"}:
        raise ValueError(f"BOM 包含未定义字段：{', '.join(sorted(unknown))}。仅输出器件清单。")
    return BomStage.model_validate({key: value for key, value in payload.items() if key in bom_fields})


def parse_connections(text: str) -> ConnectionStage:
    """解析步骤 03 的输出。

    注意这里比 `parse_bom` 多一步：先在**原始 dict** 上做网络别名归一化
    （见 net_repair.py）。因为 `Net` 校验器看到 nodes 里有网络名会直接抛格式错误，
    必须在 pydantic 之前把这些机械性歧义消化掉。
    """
    cleaned = _FENCE_RE.sub("", text).strip().removeprefix("\ufeff")
    try:
        payload = decode_model_reply(cleaned)
    except json.JSONDecodeError:
        payload = load_model_json(cleaned)
    if isinstance(payload, list):
        if len(payload) != 1 or not isinstance(payload[0], dict):
            raise ValueError('接线阶段需要一个完整接线对象。请用 {"pin_nets":{"J1.1":"+5V","R1.1":"+5V"}}。')
        payload = payload[0]
        if isinstance(payload.get("nets"), dict):
            raise ValueError('JSON 顶层必须是一个对象。数组里的 nets 不能是映射，请用 {"pin_nets":{"J1.1":"+5V","R1.1":"+5V"}}。')
    if not isinstance(payload, dict) or not (payload.keys() & {"pin_nets", "nets"}):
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
    nets = payload.get("nets")
    isolated = [f"{net.get('name', '')}（{net['nodes'][0]}）" for net in (nets if isinstance(nets, list) else [])
                if isinstance(net, dict) and isinstance(net.get("nodes"), list) and len(net["nodes"]) == 1]
    if isolated:
        raise ConnectionTopologyError(
            "只有一个引脚的网络：" + "、".join(isolated)
            + "。核对这些引脚应连接的器件或端子。只有明确不用的引脚才可列为 no_connect。"
        )
    assertions = payload.get("assertions")
    for assertion in assertions if isinstance(assertions, list) else []:
        if (isinstance(assertion, dict) and assertion.get("kind") == "not_in_net"
                and "pin" not in assertion and isinstance(assertion.get("pins"), list)
                and len(assertion["pins"]) == 1 and isinstance(assertion["pins"][0], str)):
            assertion["pin"] = assertion.pop("pins")[0]
    return ConnectionStage.model_validate(payload)


def _normalize_revision_operations(original: dict, rows: list[dict]) -> dict:
    """Translate supported model operations into the same patch as the documented format."""
    parts = {part["ref"]: part for part in original["bom"]}
    blocks = original.get("blocks", {})
    patch: dict[str, dict] = {}

    def assign(section, key, value, target=None):
        fields = patch.setdefault(section, {})
        if target is not None:
            fields = fields.setdefault(target, {})
        if key in fields:
            raise ValueError(f"重复修改 {section}/{key}")
        fields[key] = value

    def add_component(ref, fields):
        if not isinstance(ref, str) or ref in parts:
            raise ValueError("新增器件必须使用当前 BOM 中未占用的位号")
        assign("components", ref, fields)

    def append_block(name, ref):
        changed = patch.get("blocks", {}).get(name, blocks.get(name, []))
        if not isinstance(changed, list) or not isinstance(ref, str) or ref in changed:
            raise ValueError("功能分组追加需要一个未重复的器件位号")
        patch.setdefault("blocks", {})[name] = [*changed, ref]

    for row in rows:
        op = row.get("op")
        if op == "set" and row.keys() == {"op", "ref", "field", "value"}:
            ref, field = row["ref"], row["field"]
            if ref not in parts:
                raise ValueError("只能修改当前 BOM 中已有器件")
            if field not in BomItem.model_fields.keys() - {"ref"}:
                raise ValueError(f"{ref}: 不支持修改器件字段 {field!r}")
            assign("components", field, row["value"], target=ref)
            continue
        if op == "add_component" and "ref" in row:
            fields = {key: value for key, value in row.items() if key not in {"op", "ref", "block", "lib_id"}}
            if "lib_id" in row:
                lib_id = row["lib_id"]
                if (not isinstance(lib_id, str) or lib_id.count(":") != 1
                        or fields.keys() & {"lib", "symbol"}):
                    raise ValueError("lib_id 必须是唯一的 库名:符号名")
                fields["lib"], fields["symbol"] = lib_id.split(":")
            add_component(row["ref"], fields)
            if "block" in row:
                if not isinstance(row["block"], str) or not row["block"].strip():
                    raise ValueError("block 必须是非空的功能分组名")
                append_block(row["block"], row["ref"])
            continue
        if op in ("connect", "connect_pin", "set_pin_net"):
            pin = row.get("pin")
            if not isinstance(pin, str) or row.keys() not in ({"op", "pin", "net"}, {"op", "ref", "pin", "net"}):
                raise ValueError("引脚接线操作需要 pin 和 net，可将器件位号单独放在 ref")
            if "ref" in row:
                if not isinstance(row["ref"], str) or "." in pin:
                    raise ValueError("同时提供 ref 时，pin 只能填写脚号")
                pin = f"{row['ref']}.{pin}"
            assign("pin_nets", pin, row["net"])
            continue
        path = row.get("path")
        if row.keys() == {"op", "path", "value"} and isinstance(path, str) and op in ("add", "replace"):
            value = row["value"]
            if match := re.fullmatch(r"/bom/(0|[1-9][0-9]*)/(value|footprint)", path):
                if op != "replace" or int(match[1]) >= len(parts):
                    raise ValueError("只能替换 BOM 中现有器件的 value 或 footprint")
                ref = original["bom"][int(match[1])]["ref"]
                assign("components", match[2], value, target=ref)
                continue
            if match := re.fullmatch(r"/components/([^/~]+)", path):
                if op != "add":
                    raise ValueError("现有器件的修改请使用 components 对象")
                add_component(match[1], value)
                continue
            if match := re.fullmatch(r"/pin_nets/([^/~]+)", path):
                assign("pin_nets", match[1], value)
                continue
            if match := re.fullmatch(r"/blocks/([^/~]+)(/-)?", path):
                if match[2] and op == "add":
                    append_block(match[1], value)
                    continue
                if not match[2]:
                    assign("blocks", match[1], value)
                    continue
        raise ValueError("无法识别修改操作。请返回含 components 或 pin_nets 的 JSON 对象")
    return patch


def revision_payload(original: dict, response: str) -> dict:
    cleaned = _FENCE_RE.sub("", response).strip().removeprefix("\ufeff")
    try:
        payload = decode_model_reply(cleaned)
    except json.JSONDecodeError:
        return load_model_json(cleaned)
    if isinstance(payload, dict):
        return payload
    rows = payload if isinstance(payload, list) else []
    if not rows or any(not isinstance(row, dict) for row in rows):
        raise ValueError("修改需要一个包含 components 或 pin_nets 的 JSON 对象")
    if len(rows) == 1 and "ref" not in rows[0] and "op" not in rows[0]:
        return rows[0]

    snapshot_fields = {"ref", "value", "footprint", "rotation", "pins"}
    has_library_id = all("lib_id" in row for row in rows)
    has_library_fields = all({"lib", "symbol"} <= row.keys() for row in rows)
    if (all(snapshot_fields <= row.keys() for row in rows)
            and (has_library_id or has_library_fields)):
        parts = {part["ref"]: part for part in original["bom"]}
        components = {}
        pin_nets = {}
        seen = set()
        for row in rows:
            ref = row["ref"]
            if not isinstance(ref, str) or ref in seen:
                raise ValueError("完整器件清单必须包含有效且互不重复的位号")
            seen.add(ref)
            if has_library_id:
                if row.keys() - (snapshot_fields | {"lib_id"}):
                    raise ValueError(f"{ref}: 完整器件清单包含未知字段")
                lib_id = row["lib_id"]
                if not isinstance(lib_id, str) or lib_id.count(":") != 1:
                    raise ValueError(f"{ref}: lib_id 必须是 库名:符号名")
                lib, symbol = lib_id.split(":")
            else:
                if row.keys() - (snapshot_fields | {"lib", "symbol"}):
                    raise ValueError(f"{ref}: 完整器件清单包含未知字段")
                lib, symbol = row["lib"], row["symbol"]
            fields = {"lib": lib, "symbol": symbol, "value": row["value"],
                      "footprint": row["footprint"], "rotation": row["rotation"]}
            previous = parts.get(ref)
            changes = fields if previous is None else {
                key: value for key, value in fields.items() if value != previous.get(key)
            }
            if changes:
                components[ref] = changes
            if not isinstance(row["pins"], dict) or not row["pins"]:
                raise ValueError(f"{ref}: 完整器件清单必须包含引脚连接")
            for pin, connection in row["pins"].items():
                if not isinstance(pin, str):
                    raise ValueError(f"{ref}: 引脚编号必须是文本")
                if isinstance(connection, dict) and connection.keys() == {"net"}:
                    net = connection["net"]
                elif connection == {"no_connect": True}:
                    net = None
                else:
                    raise ValueError(f"{ref}.{pin}: 引脚必须指定网络或标记 no_connect")
                pin_nets[f"{ref}.{pin}"] = net
        return {"components": components, "pin_nets": pin_nets}

    if all("ref" in row and "value" in row and row.keys() <= BomItem.model_fields.keys() | {"pins"}
           for row in rows):
        components: dict[str, dict] = {}
        pin_nets = {}
        parts = {part["ref"]: part for part in original["bom"]}
        for row in rows:
            ref = row["ref"]
            if not isinstance(ref, str) or ref in components:
                raise ValueError("器件修改列表必须使用有效且互不重复的位号")
            fields = {key: value for key, value in row.items() if key not in {"ref", "pins"}}
            pins = row.get("pins", {})
            if not isinstance(pins, dict):
                raise ValueError(f"{ref}: pins 必须按脚号列出明确的网络或 null")
            if ref in parts:
                if any(value != parts[ref].get(field) for field, value in fields.items() if field != "value"):
                    raise ValueError("用 components 对象声明器件值以外的字段修改")
                fields = {"value": row["value"]}
            elif not pins:
                raise ValueError(f"新增器件 {ref} 缺少接线。请用 components 声明器件，并用 pin_nets "
                                 "填写每个引脚及需要改接的原器件引脚")
            components[ref] = fields
            for pin, connection in pins.items():
                net = connection
                if isinstance(connection, dict) and connection.keys() == {"net"}:
                    net = connection["net"]
                if net is not None and (not isinstance(net, str) or not net.strip()):
                    raise ValueError(f"{ref}.{pin}: 请指定非空网络名或 null")
                pin_nets[f"{ref}.{pin}"] = net
        return {"components": components, **({"pin_nets": pin_nets} if pin_nets else {})}
    if all("op" in row for row in rows):
        return _normalize_revision_operations(original, rows)
    raise ValueError("修改需要一个包含 components 或 pin_nets 的 JSON 对象")


def apply_revision(original: dict, response: str) -> Design:
    """Apply explicitly named edits to a fresh copy of the current design."""
    edit = revision_payload(original, response)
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
