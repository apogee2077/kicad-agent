"""Role handoffs for the opt-in design workflow."""
from __future__ import annotations

import json
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from pipeline import build_revise_request, decode_model_reply, decode_unique_json, load_prompt, pin_tables
from schema import Design
from symbol_lib import load_symbol, symbol_pins


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
EvidenceText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
RequirementId = Annotated[str, StringConstraints(pattern=r"^REQ-[1-9][0-9]*$")]


class Handoff(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Requirement(Handoff):
    id: RequirementId
    requirement: ShortText
    acceptance: ShortText


class Analysis(Handoff):
    requirements: list[Requirement] = Field(min_length=1)
    assumptions: list[ShortText] = Field(default_factory=list)
    questions: list[ShortText] = Field(default_factory=list)


class Finding(Handoff):
    id: RequirementId
    status: Literal["met", "unmet", "uncertain"]
    evidence: EvidenceText

    @field_validator("evidence")
    @classmethod
    def evidence_contains_facts_only(cls, value: str) -> str:
        verdict = re.compile(
            r"满足|符合|不满足|不符合|(?i:\b(?:met|unmet|uncertain|satisfied|unsatisfied)\b)"
        )
        if verdict.search(value):
            raise ValueError("evidence 只写器件、参数和连接事实，审查结论只写在 status")
        return value


class Review(Handoff):
    findings: list[Finding]
    blocking_issues: list[ShortText] = Field(default_factory=list)
    advisories: list[ShortText] = Field(default_factory=list)


def parse_handoff(payload, schema):
    if isinstance(payload, list) and len(payload) == 1 and isinstance(payload[0], dict):
        required = {name for name, field in schema.model_fields.items() if field.is_required()}
        if required <= payload[0].keys():
            payload = payload[0]
    if not isinstance(payload, dict):
        raise ValueError(f"需要一个包含 {', '.join(schema.model_fields)} 的完整 JSON 对象。")
    return schema.model_validate(payload)


def analyze(requirement: str, ask, run) -> Analysis:
    def parse(text):
        payload = decode_model_reply(text)
        # A compact list represents an actionable specification with no unresolved questions.
        if isinstance(payload, list) and all(isinstance(item, dict) and "id" in item for item in payload):
            payload = {"requirements": payload, "assumptions": [], "questions": []}
        analysis = parse_handoff(payload, Analysis)
        ids = [item.id for item in analysis.requirements]
        if len(set(ids)) != len(ids):
            raise ValueError("需求编号不能重复。")
        return analysis

    user = (json.dumps({"requirement": requirement}, ensure_ascii=False)
            + "\n\n请输出一个 JSON 对象，根字段必须同时包含 requirements、assumptions、questions。"
            "从 { 开始，列表放在对应字段下，空列表也要保留。")
    result = ask("team-analysis", load_prompt("team-analysis"), user, parse)
    run.write_json(run.path / "requirements.json", result.model_dump())
    return result


def design_brief(analysis: Analysis) -> str:
    criteria = [f"- {item.id} {item.requirement} 验收依据：{item.acceptance}"
                for item in analysis.requirements]
    assumptions = [f"- 默认方案（用户明确要求优先）：{item}" for item in analysis.assumptions]
    return "\n\n# 需求分析 Agent 的交接\n" + "\n".join(criteria + assumptions)


def header_gpio_map(design: Design) -> dict[str, dict[str, str]]:
    """Map generic pin-header positions to their source GPIO pin, independent of net names."""
    headers = {item.ref for item in design.bom
               if item.lib in {"Connector", "Connector_Generic"}
               and re.fullmatch(r"Conn_\d+x\d+.*", item.symbol)}
    if not headers:
        return {}
    gpio = set()
    for item in design.bom:
        if item.ref in headers:
            continue
        try:
            pins = symbol_pins(load_symbol(item.lib, item.symbol))
        except (FileNotFoundError, KeyError, ValueError) as exc:
            raise ValueError(f"{item.ref} 无法从符号库读取 {item.lib}:{item.symbol}：{exc}") from exc
        gpio.update(f"{item.ref}.{number}" for number, name in pins.items()
                    if re.match(r"^(?:GPIO|IO)\d+(?!\d)(?:$|[ /_])", name or "", re.IGNORECASE))
    result: dict[str, dict[str, str]] = {}
    for net in design.nets:
        sources = gpio.intersection(net.nodes)
        if len(sources) != 1:
            continue
        source = next(iter(sources))
        for node in net.nodes:
            ref, _, pin = node.partition(".")
            if ref in headers:
                result.setdefault(ref, {})[pin] = source
    return result


def check_header_repair(original: Design, candidate: Design) -> None:
    """Catch a repair that only fills more positions and adds no new GPIO on a header."""
    before = header_gpio_map(original)
    after = header_gpio_map(candidate)
    for ref, old_mapping in before.items():
        mapping = after.get(ref, {})
        if set(mapping.values()) - set(old_mapping.values()):
            continue
        repeated = [f"{ref}.{pin} → {source}" for pin, source in mapping.items()
                    if old_mapping.get(pin) != source and list(mapping.values()).count(source) > 1]
        if repeated:
            raise ValueError("排针修订把已有 GPIO 重复接到更多位置，未新增独立信号："
                             + "、".join(repeated)
                             + "。请回到用户原始要求，按真实可用信号安排位置；"
                               "其余位置可按已说明的方案保留电源、地或标记 NC。")


def repair_request(requirement: str, design: Design, blockers: list[str]) -> tuple[str, str]:
    instruction = ("## 用户要求\n" + requirement + "\n\n## 需要解决的审查问题\n"
                   + "\n".join(f"- {blocker}" for blocker in blockers)
                   + "\n\n## 当前排针位置到 GPIO 源脚的映射\n"
                   + json.dumps(header_gpio_map(design), ensure_ascii=False))
    _, user = build_revise_request(design.model_dump_json(), instruction)
    system = (
        '你是设计 Agent，当前任务是修订候选电路。针对审查问题返回一个根级 JSON 补丁对象。'
        '保留其余已满足的要求。组件用 components，接线用 pin_nets。'
        '审查意见须回到用户原文核对。排针位数不等于独立 GPIO 数。'
        '不要复制已有 GPIO 凑位数，也不要为凑位数占用专用信号；真实需求不可实现时如实报告。'
        '选错符号时可在 components 中同时修正 lib 与 symbol。若脚号有变化，在 pin_nets 中明确重新接线。'
        '增加子电路时，在同一个补丁里提交全部新器件、各自的全部引脚，以及原电路需要改接的端点。'
        '用候选清单核对符号，不能把新器件的 BOM 清单当作修复接线。'
        '格式示例：{"components":{"R1":{"value":"4.7k"}},"pin_nets":{"R1.1":"+5V"}}。'
        '仅输出必要字段；如需更新未满足清单可带上 unmatched。输出必须从 { 开始、以 } 结束。'
        '不要复述验收项，也不要输出 id、requirement、acceptance 字段或数组。'
    )
    return system, user


def review_candidate(requirement: str, analysis: Analysis, design: Design,
                     ask, run, round_number: int, *, use_erc: bool) -> list[str]:
    expected = {item.id for item in analysis.requirements}

    def parse(text):
        payload = decode_model_reply(text)
        if isinstance(payload, list) and all(isinstance(item, dict) and "id" in item for item in payload):
            payload = {"findings": payload}
        review = parse_handoff(payload, Review)
        ids = [item.id for item in review.findings]
        if set(ids) != expected or len(ids) != len(expected):
            raise ValueError("必须用 findings 将每个需求编号恰好审查一次。")
        return review

    evidence = design.model_dump(include={"bom", "nets", "no_connect", "unmatched"})
    run.write_json(run.path / f"team-candidate-{round_number}.json", evidence)
    header_sources = header_gpio_map(design)
    request = {
        "original_requirement": requirement,
        "analysis": analysis.model_dump(),
        "candidate": evidence,
        "symbol_pins": pin_tables(design),
        "header_gpio_sources": header_sources,
        "header_distinct_gpio_counts": {ref: len(set(pins.values())) for ref, pins in header_sources.items()},
        "candidate_checks": {"structure": "passed", "assertions": "passed",
                             "erc": "passed" if use_erc else "skipped",
                             "candidate_netlist": "passed" if use_erc else "skipped",
                             "final_schematic_and_netlist": "pending_finalization"},
    }
    step = f"team-review-{round_number}"
    user = (json.dumps(request, ensure_ascii=False)
            + "\n\n请输出一个 JSON 对象，根字段为 findings、blocking_issues、advisories。"
            "将可选建议放入 advisories；保留真实缺陷及其证据。")
    review = ask(step, load_prompt("team-review"), user, parse)
    blockers = [f"{item.id} ({item.status}): {item.evidence}"
                for item in review.findings if item.status != "met"]
    blockers.extend(review.blocking_issues)
    blockers.extend(f"设计 Agent 报告未满足：{item}" for item in design.unmatched)
    report = {"round": round_number, "status": "revise" if blockers else "accepted",
              **review.model_dump(), "blockers": blockers}
    run.write_json(run.path / f"{step}.json", report)
    return blockers


def save_report(analysis: Analysis, run, rounds: int) -> None:
    reviews = [decode_unique_json((run.path / f"team-review-{number}.json").read_text(encoding="utf-8"))
               for number in range(1, rounds + 1)]
    run.write_json(run.path / "team-review.json",
                   {"analysis": analysis.model_dump(), "reviews": reviews, "status": reviews[-1]["status"]})
