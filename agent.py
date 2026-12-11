"""agent.py — 五步闭环的命令行入口。

    python agent.py design "帮我设计一块光闹钟，到点控制LED灯组发光，亮度线性增长..."
    python agent.py revise designs/light_alarm.json "把 LED 限流电阻从 82Ω 换成 100Ω"
    python agent.py check  designs/light_alarm.json

对应作业基础任务的五个步骤：

    01 环境搭建         kicad_env.py / catalog.py  -- 自检
    02 自然语言 -> BOM   prompts/bom.md
    03 连接关系生成      prompts/connections.md（注入真实引脚表）
    04 JSON -> 原理图    generate.py
    05 交互修正          prompts/revise.md

反馈闭环体现在两层：
  - 模型输出不合规（JSON 坏了 / 违反 schema / 用了白名单外的符号）
    -> 把具体错误回灌给模型，重新请求，最多 MAX_RETRIES 次
  - 原理图生成后 -> 导出网表 -> 连通性分区比对，不一致就是硬失败
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import erc as erc_check
import design_team
from assertions import check_assertions
from blocks import expand_circuit_blocks
from coverage import complete_pins
from correction_context import CorrectionContext
from device_rules import PROFILES, check_component_selection, normalize_srd_bom_item
from generate import NetlistExecutionError, NetlistMismatch, generate_schematic
from pipeline import (ConnectionTopologyError, apply_revision, build_bom_request, build_connection_request,
                      build_revise_request, load_model_json, parse_bom,
                      parse_connections, revision_payload)
from providers import make_provider
from run_log import RunLog
from schema import BomStage, ConnectionStage, Design, merge_stages
from symbol_lib import load_symbol
from validate_design import check_design, format_feedback

# 最多重试 4 次（共 5 次请求）。
# 注意：重试只对「格式/结构类」错误有效——这类错误每轮都在收敛。
# 概念性错误（例如把去耦电容单独建网）靠重试本身收敛不了，
# 真正起作用的是 v3 加的六道关卡 + 有具体修法的报错措辞。
MAX_RETRIES = 4
STEP_LABELS = {
    "bom": "生成 BOM", "bom-replan": "复核器件清单", "connections": "生成连接并校验",
    "revise": "修改设计并校验", "team-analysis": "需求分析 Agent",
    "team-review-1": "审查 Agent · 首次审查", "team-repair": "设计 Agent · 修订",
    "team-review-2": "审查 Agent · 复审",
}


class GenerationFailure(RuntimeError):
    """保留本步骤所有失败证据，界面不能只显示最后一个 JSON 错误。"""
    def __init__(self, step: str, attempts: int, history: list[dict]):
        self.details = {"step": step, "attempts": attempts, "issues": history,
                        "category": "model_output_rejected"}
        last = history[-1]["issues"][0] if history else "未知错误"
        label = STEP_LABELS.get(step, step)
        super().__init__(f"{label}经过 {attempts} 次尝试仍未通过校验。最后一次原因：{last}")


# ---------------------------------------------------------------- 反馈闭环

def call_with_retry(provider, step: str, system: str, user: str, parser, *, run: RunLog | None = None,
                    progress=None, max_retries: int = MAX_RETRIES, replan_bom=None):
    """调一次模型，解析失败就把错误回灌重试。"""
    original_user = user
    context = CorrectionContext()
    history = []
    topology_failures = []
    total = max_retries + 1
    for attempt in range(total):
        if progress:
            progress(f"{STEP_LABELS.get(step, step)} · 第 {attempt + 1}/{total} 次尝试")
        started = time.monotonic()
        if run:
            run.start_attempt(step, attempt + 1, system, user)
        try:
            raw = provider.complete(system, user, step=step)
            if run:
                run.response(raw)
        except Exception as exc:
            if run:
                run.end_attempt("provider_failed", time.monotonic() - started, str(exc))
            raise
        try:
            result = parser(raw)
        except erc_check.ErcExecutionError as exc:
            if run:
                run.check("erc", "execution_failed", error=str(exc))
                run.end_attempt("tool_failed", time.monotonic() - started, str(exc))
            raise
        except NetlistExecutionError as exc:
            if run:
                run.check("connectivity", "execution_failed", error=str(exc))
                run.end_attempt("tool_failed", time.monotonic() - started, str(exc))
            raise
        except ValueError as exc:
            context.add_validation_attempt([str(exc)])
            history.append({"attempt": attempt + 1, "issues": [str(exc)]})
            if run:
                run.end_attempt("rejected", time.monotonic() - started, str(exc))
                run.write_json(run.path / f"{step}-history.json", history)
            message = (f"  [第 {attempt + 1}/{total} 次尝试] {step} 输出不合规："
                       f"{type(exc).__name__}: {str(exc)[:300]}")
            print(run.redact(message) if run else message, file=sys.stderr)
            if isinstance(exc, ConnectionTopologyError):
                topology_failures.append(str(exc))
            if replan_bom is not None and attempt >= 2 and len(topology_failures) >= 2 and attempt + 1 < total:
                revised = replan_bom(tuple(topology_failures))
                replan_bom = None
                if revised is not None:
                    system, original_user, parser = revised
                    user = original_user
                    context = CorrectionContext()
                    continue
            previous_output = f"上一次输出：\n{raw}\n\n"
            if step == "connections":
                try:
                    candidate = parse_connections(raw)
                except ValueError:
                    previous_output = "上次回答缺少可用的接线对象。直接按本阶段的格式返回接线。\n\n"
                else:
                    previous_output = ("上一次接线候选（按网络列出，包含待修的接线）：\n"
                                       + candidate.model_dump_json(exclude_defaults=True) + "\n\n")
            if step in {"revise", "team-repair"}:
                previous_output = '请从原始候选生成补丁，使用 {"components":{...},"pin_nets":{...}} 格式。\n\n'
            if context.repeated_failure():
                previous_output = "同一错误连续出现。请从原始约束重新生成，不要沿用此前的输出结构。\n\n"
            user = (
                f"{original_user}\n\n# 上一次输出无效\n\n"
                f"{previous_output}"
                f"错误信息：\n{context.feedback()}\n\n"
                "请修正上述问题，重新只输出合法 JSON。"
            )
        except Exception as exc:
            if run:
                run.end_attempt("parser_failed", time.monotonic() - started, str(exc))
            raise
        else:
            if run:
                run.end_attempt("accepted", time.monotonic() - started)
            return result
    raise GenerationFailure(step, total, history)


def parse_bom_checked(text: str) -> BomStage:
    """解析 BOM，并向符号库求证每个符号真实存在。

    旧版拿 catalog.py 的 16 项白名单当门禁。那等于把"世界有多大"写死在代码里：
    需求一旦超出清单，模型就只能**强行替换**（要 Arduino 却给 ESP32），
    而且从错误信息里看不出这是被清单逼的。

    现在改为向库求证：只要 KiCad 符号库里真有这个符号就接受，任意器件都行。
    查不到时，`symbol_lib._find_raw` 的报错会列出该库里的真实符号名，
    模型下一轮就能改对——这才是可收敛的反馈。
    """
    bom = parse_bom(text)
    for item in bom.bom:
        # Match the symbol to the selected stock relay before any nets use its pin numbers.
        normalize_srd_bom_item(item)
    bad: list[str] = check_component_selection([item.model_dump() for item in bom.bom])
    for item in bom.bom:
        try:
            load_symbol(item.lib, item.symbol)
        except Exception as exc:  # noqa: BLE001 - 库不存在/符号不存在都要报
            bad.append(f"{item.ref}（{item.lib}:{item.symbol}）-> {exc}")
    if bad:
        raise ValueError(
            "以下元件存在符号/型号问题（库名、符号名及固定/可调版本必须对应）：\n"
            + "\n".join(f"- {b}" for b in bad[:8])
            + "\n请改用库里真实存在的符号；候选符号见「可用符号」一节。"
        )
    return bom


def make_connection_parser(bom: BomStage, *, use_erc: bool = True, verbose: bool = False, run: RunLog | None = None):
    """构造步骤 03 的解析器：解析 -> 积木 -> 补全 -> 校验 -> 断言 -> ERC。

    这是「把校验提前」的关键。以前 validate_design 跑在生成原理图之后，
    模型永远看不到自己的电气错误（例如四颗 LED 阳极全部悬空），
    于是一份根本不能工作的设计也能一路跑到出图。

    现在的顺序是有讲究的：
      1. 积木展开 —— 先把"程序负责的拓扑"摊开
      2. 覆盖率补全 —— 把"枚举"从模型手里收走（见 coverage.py）
      3. 语法+语义校验 —— 引脚存在性/重复/漏接/地脚归属（validate_design + pin_rules）
      4. 断言验证 —— 模型自己声明的功能不变量（assertions.py）
      5. ERC —— KiCad 自带的电气裁判，覆盖所有器件（erc.py）
    每一层都只判一类事，失败就带证据回灌重试。
    """

    def parse_and_check(text: str):
        conn = parse_connections(text)
        # 先把积木展开成真实元件与网络，再校验 —— 校验的是「最终电路」
        bom_expanded, conn_expanded = expand_circuit_blocks(bom, conn)

        # 覆盖率：模型没提到的引脚由程序按规则补齐（电源脚例外，见 coverage.py）
        conn_expanded, coverage = complete_pins(bom_expanded, conn_expanded)
        from power_flags import derive_erc_power_flags
        requested_flags = list(conn_expanded.erc_power_flags)
        conn_expanded.erc_power_flags = derive_erc_power_flags(bom_expanded, conn_expanded)
        if run:
            run.check("power_flags", "derived", model_requested=requested_flags,
                      applied=conn_expanded.erc_power_flags)
            if bom_expanded.meta.get("circuit_block_bindings"):
                run.check("block_expansion", "completed", bindings=bom_expanded.meta["circuit_block_bindings"],
                          assertion_resolution=bom_expanded.meta.get("block_assertion_resolution", []))
        if run:
            run.check("coverage", "failed" if coverage.blocking else "completed",
                      auto_no_connect=coverage.auto_no_connect, auto_grounded=coverage.auto_grounded,
                      blocking=coverage.blocking)

        design = merge_stages(bom_expanded, conn_expanded)
        data = design.model_dump(exclude_none=True)
        report_dir = (run.attempt_path or run.path) if run else None
        if run:
            run.write_json(report_dir / "candidate.json", data)

        errors, _warnings, _stats = check_design(data, strict=True)
        if coverage.blocking:
            errors = [*coverage.blocking, *errors]
        broken = check_assertions(data)

        # 一次回灌「所有层」的错误，而不是一层一层卡。
        # 实测：只报第一层会导致打地鼠——第 2 轮修 schema、第 3 轮修断言、
        # 第 4 轮又冒出电气问题，5 次重试全耗在来回切换上。
        if errors or broken:
            message = ""
            if errors:
                message += "电气校验未通过：\n" + format_feedback(errors) + "\n\n"
            if broken:
                message += "断言未满足：\n" + format_feedback(broken) + "\n\n"
            message += "请把上面所有问题一次性改完再输出（接线错了改接线，断言写错了改断言）。"
            if errors:
                raise ConnectionTopologyError(message)
            raise ValueError(message)

        if use_erc:
            check_candidate_schematic(data, run)

        if verbose:
            print(f"  [覆盖率] {coverage.summary()}")
        return bom_expanded, conn_expanded

    return parse_and_check


def check_candidate_schematic(data: dict, run: RunLog | None) -> None:
    report_dir = (run.attempt_path or run.path) if run else None
    try:
        violations = erc_check.erc_for_design(data, report_path=report_dir / "erc.json" if report_dir else None,
                                              verify_connectivity=True)
    except NetlistMismatch as exc:
        if run:
            run.check("erc", "candidate_passed", errors=[])
            run.check("connectivity", "candidate_mismatch", error=str(exc))
        raise ConnectionTopologyError(str(exc)) from exc
    if run:
        run.check("erc", "violations" if violations else "candidate_passed", errors=violations)
        if not violations:
            run.check("connectivity", "candidate_passed")
    if violations:
        raise ConnectionTopologyError("KiCad ERC 报出电气违规，请修正后重新输出：\n" + format_feedback(violations))


def parse_design(text: str, *, use_erc: bool = True, run: RunLog | None = None, required_profile: str | None = None) -> Design:
    """步骤 05 用：解析完整设计，并做同样的校验。"""
    design = Design.model_validate(load_model_json(text))
    if required_profile and design.meta.get("validation_profile") != required_profile:
        raise ValueError(f"修正必须保留 meta.validation_profile={required_profile!r}，不能删除或更换验收契约")
    from power_flags import derive_erc_power_flags
    requested_flags = list(design.erc_power_flags)
    design.erc_power_flags = derive_erc_power_flags(design, design)
    if run:
        run.check("power_flags", "derived", model_requested=requested_flags, applied=design.erc_power_flags)
    data = design.model_dump(exclude_none=True)

    errors, _warnings, _stats = check_design(data, strict=True)
    if errors:
        raise ValueError(
            "电气校验未通过，请修正后重新输出：\n" + format_feedback(errors)
        )

    broken = check_assertions(data)
    if broken:
        raise ValueError(
            "断言未满足，请修正接线或修正断言后重新输出：\n" + format_feedback(broken)
        )

    if use_erc:
        check_candidate_schematic(data, run)
    return design


# ---------------------------------------------------------------- 各步骤

def _finish(design: Design, save_path: Path, sch_path: Path | None, *, run: RunLog, use_erc: bool) -> int:
    """在运行目录验证产物，通过后才写入调用者指定的输出路径。"""
    data = design.model_dump(exclude_none=True)
    staged_design = run.path / "design.json"
    staged_schematic = run.path / "design.kicad_sch"
    run.write_json(staged_design, data)

    print("\n===== 04 结构校验 =====")
    from validate_design import validate as validate_design
    rc = validate_design(str(staged_design))
    if rc != 0:
        run.check("structure", "failed")
        print("结构校验未通过，停止。", file=sys.stderr)
        return rc
    run.check("structure", "passed")

    print("\n===== 04 生成原理图 + 网表比对 =====")
    try:
        generate_schematic(data, staged_schematic)
    except (NetlistMismatch, NetlistExecutionError) as exc:
        run.check("connectivity", "failed" if isinstance(exc, NetlistMismatch) else "execution_failed", error=str(exc))
        raise
    run.check("connectivity", "passed")
    if use_erc:
        violations = erc_check.run_erc(staged_schematic, report_path=run.path / "design-erc.json")
        run.check("erc", "violations" if violations else "passed", errors=violations)
        if violations:
            print(format_feedback(violations), file=sys.stderr)
            return 1
        print("ERC: PASS（0 error，warning 详见运行目录的 design-erc.json）")
    sch_path = sch_path or save_path.with_suffix(".kicad_sch")
    for source, target in ((staged_design, save_path), (staged_schematic, sch_path),
                           (staged_schematic.with_suffix(".net"), sch_path.with_suffix(".net"))):
        if source.resolve() != target.resolve():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    print(f"\n设计已保存: {save_path}")
    return 0


def _start_run(args, provider, request: str) -> tuple[RunLog, bool]:
    run = RunLog(args.command, request, provider)
    args.run_log = run
    print(f"实验记录: {run.path}")
    if getattr(args, "no_erc", False):
        run.check("erc", "skipped_explicitly")
        print("（已显式跳过 ERC，本次结果不代表 ERC 通过）")
        return run, False
    if not erc_check.available():
        run.check("erc", "unavailable")
        raise erc_check.ErcExecutionError("找不到 KiCad ERC；请修复环境，或显式 --no-erc 仅调试")
    return run, True


def cmd_design(args: argparse.Namespace) -> int:
    reference = getattr(args, "reference_board", None)
    team = getattr(args, "team", False)
    if team and reference is not None:
        raise ValueError("多 Agent 模式仅用于通用模型生成；固定参考板应使用现有验收流程。")
    if team and getattr(args, "no_erc", False):
        raise ValueError("多 Agent 协作要求运行 KiCad ERC。")
    if reference is not None:
        from reference_board import ReferenceBoard, make_board

        requirement = " ".join(args.requirement)
        run, use_erc = _start_run(args, SimpleNamespace(name="reference_board"), requirement)
        plan = ReferenceBoard.model_validate(reference)
        run.write_json(run.path / "board-plan.json", plan.model_dump())
        bom, conn = make_board(plan)
        run.write_json(run.path / "bom.json", bom.model_dump())
        bom, conn = make_connection_parser(bom, use_erc=use_erc, run=run)(conn.model_dump_json())
        save = Path(args.save) if args.save else run.path / "design.json"
        return _finish(merge_stages(bom, conn), save, Path(args.sch) if args.sch else None,
                       run=run, use_erc=use_erc)

    requirement = " ".join(args.requirement)
    if team and args.provider == "fixture":
        fixture_root = Path(__file__).parent / "fixtures/team"
        if requirement.strip() != (fixture_root / "requirement.txt").read_text(encoding="utf-8").strip():
            raise ValueError("多 Agent 离线演示只接受 fixtures/team/requirement.txt 内的样例需求。")
        provider = make_provider("fixture", root=fixture_root)
    else:
        provider = make_provider("openai" if team else args.provider)
    run, use_erc = _start_run(args, provider, requirement)
    if getattr(args, "context", None):
        run.write_json(run.path / "conversation-context.json", args.context)
    print(f"提供方: {provider.name}")
    print(f"需求  : {requirement}\n")

    progress = getattr(args, "progress", None)
    ask = partial(call_with_retry, provider, run=run, progress=progress)
    brief = ""
    if team:
        run.data["design_team"] = True
        run.flush()
        team_ask = partial(ask, max_retries=1)
        analysis = design_team.analyze(requirement, team_ask, run)
        if analysis.questions:
            raise ValueError("需求仍需澄清：\n" + "\n".join(f"- {question}" for question in analysis.questions))
        brief = design_team.design_brief(analysis)

    print("===== 02 自然语言 -> BOM =====")
    sys_p, usr_p = build_bom_request(requirement + brief)
    bom = ask("bom", sys_p, usr_p, parse_bom_checked)
    if getattr(args, "profile", None):
        bom.meta["validation_profile"] = args.profile
        run.data["validation_profile"] = args.profile
        run.flush()
    run.write_json(run.path / "bom.json", bom.model_dump())
    print(f"得到 {len(bom.bom)} 个器件：")
    for item in bom.bom:
        print(f"  {item.ref:5s} {item.lib}:{item.symbol:22s} {item.value}")
    if bom.unmatched:
        print(f"\n⚠ 模型自述做不到 {len(bom.unmatched)} 项（不影响继续，但结论要用）：")
        for line in bom.unmatched:
            print(f"  - {line}")

    print("\n===== 03 BOM + 真实引脚表 -> 连接关系 =====")
    sys_c, usr_c = build_connection_request(requirement + brief, bom)
    print(f"（提示词长度 {len(usr_c)} 字符，含 {len(bom.bom)} 个器件的真实引脚表）")

    def replan_bom(failures):
        run.check("bom_replan", "triggered", connection_failures=failures)
        repair_prompt = (usr_p + "\n\n## 接线阶段的复核反馈\n"
                         + "根据原始需求和下方电气问题复核现有 BOM。"
                         "检查是否缺少配套器件、器件数量是否足够，或是否选错了器件。"
                         "只改有证据支持的问题，保留其余器件的位号和参数。"
                         "如果问题在接线且清单足够，返回完整原清单。\n"
                         + bom.model_dump_json() + "\n\n"
                         + "\n\n".join(dict.fromkeys(failures)))
        try:
            updated = ask("bom-replan", sys_p, repair_prompt, parse_bom_checked, max_retries=0)
        except GenerationFailure as exc:
            run.check("bom_replan", "rejected", error=str(exc))
            return None
        if getattr(args, "profile", None):
            updated.meta["validation_profile"] = args.profile
        run.write_json(run.path / "bom-replan.json", updated.model_dump())
        run.check("bom_replan", "completed", changed=updated.bom != bom.bom)
        if updated == bom:
            return None
        system, user = build_connection_request(requirement + brief, updated)
        user += ("\n\n## 重新接线前须解决的问题\n"
                 + "\n\n".join(dict.fromkeys(failures))
                 + "\n上面问题引用旧清单。以当前器件和引脚表为准，避免再次出现相同的电气问题。")
        return system, user, make_connection_parser(updated, use_erc=use_erc, verbose=True, run=run)

    bom_final, conn = ask(
        "connections", sys_c, usr_c,
        make_connection_parser(bom, use_erc=use_erc, verbose=True, run=run),
        replan_bom=replan_bom,
    )
    print(f"得到 {len(conn.nets)} 个网络、{len(conn.no_connect)} 个悬空引脚、"
          f"{len(conn.erc_power_flags)} 个电源标志网络")
    if conn.circuit_blocks:
        kinds = ", ".join(str(b.get("type")) for b in conn.circuit_blocks)
        print(f"使用了 {len(conn.circuit_blocks)} 个电路积木：{kinds}")

    design = merge_stages(bom_final, conn)
    if team:
        rounds = 1
        blockers = design_team.review_candidate(requirement, analysis, design, team_ask, run, rounds, use_erc=use_erc)
        design_team.save_report(analysis, run, rounds)
        if blockers:
            data = design.model_dump()
            system, user = design_team.repair_request(requirement, design, blockers)

            def parse_team_repair(raw):
                edits = revision_payload(data, raw)
                unmatched = edits.pop("unmatched", data["unmatched"])
                repaired = apply_revision(data, json.dumps(edits, ensure_ascii=False))
                candidate = Design.model_validate({**repaired.model_dump(), "unmatched": unmatched})
                baseline = Design.model_validate(data).model_dump()
                normalized_candidate = candidate.model_dump()
                baseline["no_connect"] = sorted(baseline["no_connect"])
                if normalized_candidate == baseline:
                    raise ValueError("修订补丁没有改变设计。请针对审查问题提交实际器件或引脚修改，无法修复时说明原因。")
                design_team.check_header_repair(design, candidate)
                return parse_design(candidate.model_dump_json(), use_erc=use_erc, run=run,
                                    required_profile=data["meta"].get("validation_profile"))

            design = team_ask("team-repair", system, user, parse_team_repair)
            rounds = 2
            blockers = design_team.review_candidate(requirement, analysis, design, team_ask, run, rounds,
                                                    use_erc=use_erc)
            design_team.save_report(analysis, run, rounds)
        if blockers:
            raise ValueError("复审仍有未解决问题：\n" + "\n".join(f"- {blocker}" for blocker in blockers))

    save = Path(args.save) if args.save else run.path / "design.json"
    return _finish(design, save, Path(args.sch) if args.sch else None, run=run, use_erc=use_erc)


def cmd_revise(args: argparse.Namespace) -> int:
    current_path = Path(args.design)
    current = current_path.read_text(encoding="utf-8")
    current_data = load_model_json(current)
    change = getattr(args, "value_change", None)
    if change is not None:
        from reference_board import VALUE

        run, use_erc = _start_run(args, SimpleNamespace(name="value_change"), args.instruction)
        run.write_json(run.path / "input-design.json", current_data)
        ref, value = change["ref"], change["value"]
        if not re.fullmatch(VALUE, value) or len(value) > 24:
            raise ValueError("元件值格式无效")
        design = Design.model_validate(current_data)
        target = next((item for item in design.bom if item.ref == ref), None)
        if target is None:
            raise ValueError(f"当前 BOM 中不存在 {ref}")
        run.write_json(run.path / "value-change.json", {"ref": ref, "before": target.value, "after": value})
        target.value = value
        # The operation changes a value only. Keep the saved connectivity and flags.
        data = design.model_dump(exclude_none=True)
        errors, _, _ = check_design(data)
        if problems := errors + check_assertions(data):
            raise ValueError("修改后的设计未通过校验：\n" + format_feedback(problems))
        save = Path(args.save) if args.save else run.path / "design.json"
        return _finish(design, save, Path(args.sch) if args.sch else None, run=run, use_erc=use_erc)

    provider = make_provider(args.provider)
    run, use_erc = _start_run(args, provider, args.instruction)
    run.write_json(run.path / "input-design.json", load_model_json(current))
    print(f"提供方: {provider.name}")
    print(f"原设计: {current_path}")
    print(f"修改  : {args.instruction}\n")

    print("===== 05 交互修正 =====")
    context = getattr(args, "context", None)
    if context:
        run.write_json(run.path / "conversation-context.json", context)
    sys_r, usr_r = build_revise_request(current, args.instruction, context)

    def parse_edit(text):
        if provider.name != "fixture":
            changed = apply_revision(current_data, text)
            completed, coverage = complete_pins(changed, changed)
            if coverage.blocking:
                raise ValueError(format_feedback(coverage.blocking))
            text = changed.model_copy(update={"nets": completed.nets,
                                              "no_connect": completed.no_connect}).model_dump_json()
        return parse_design(text, use_erc=use_erc, run=run,
                            required_profile=current_data.get("meta", {}).get("validation_profile"))

    design = call_with_retry(
        provider, "revise", sys_r, usr_r, parse_edit, run=run, progress=getattr(args, "progress", None),
    )

    save = Path(args.save) if args.save else run.path / "design.json"
    return _finish(design, save, Path(args.sch) if args.sch else None, run=run, use_erc=use_erc)


def cmd_check(args: argparse.Namespace) -> int:
    from validate_design import validate as validate_design
    return validate_design(args.design)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agent.py",
        description="AI Agent 电路板设计 —— 五步闭环命令行",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_design = sub.add_parser("design", help="自然语言 -> BOM -> 连接 -> 原理图")
    p_design.add_argument("requirement", nargs="+", help="自然语言需求（可带空格，用引号括起来）")
    p_design.add_argument("--provider", default="auto", choices=["auto", "fixture", "openai"])
    p_design.add_argument("--save", help="设计 JSON 输出路径")
    p_design.add_argument("--sch", help="原理图输出路径")
    p_design.add_argument("--profile", choices=PROFILES, help="显式启用参考电路功能契约（会保存在设计中）")
    p_design.add_argument("--team", action="store_true", help="启用需求分析、设计和审查 Agent 协作")
    p_design.add_argument("--no-erc", action="store_true",
                          help="跳过 KiCad ERC（调试用，正常应保持开启）")
    p_design.set_defaults(func=cmd_design)

    p_revise = sub.add_parser("revise", help="按要求修改已有设计")
    p_revise.add_argument("design", help="现有设计 JSON 路径")
    p_revise.add_argument("instruction", help="修改要求，如「把电容换成 100nF」")
    p_revise.add_argument("--provider", default="auto", choices=["auto", "fixture", "openai"])
    p_revise.add_argument("--save", help="输出路径")
    p_revise.add_argument("--sch", help="原理图输出路径")
    p_revise.add_argument("--no-erc", action="store_true",
                          help="跳过 KiCad ERC（调试用）")
    p_revise.set_defaults(func=cmd_revise)

    p_check = sub.add_parser("check", help="只做结构校验")
    p_check.add_argument("design")
    p_check.set_defaults(func=cmd_check)

    args = parser.parse_args(argv)
    error = None
    rc = 2
    try:
        rc = args.func(args)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        run = getattr(args, "run_log", None)
        print(run.redact(error) if run else error, file=sys.stderr)
        if isinstance(exc, erc_check.ErcExecutionError) and run and run.data["erc"] != "unavailable":
            run.check("erc", "execution_failed", error=error)
    finally:
        run = getattr(args, "run_log", None)
        if run:
            run.finish(rc, error)
            print(f"\n本次运行: {run.data['status']}；实验记录: {run.path}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
