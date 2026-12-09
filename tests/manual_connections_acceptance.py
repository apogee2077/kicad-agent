"""重放失败连接，或对同一课程任务重新调用真实模型；保留原始响应与处理记录。

默认不联网。--live 显式使用现有模型，固定使用来源运行的 BOM 和原始设计要求。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
from chat_store import ROOT
from schema import BomStage, merge_stages
from run_log import RunLog
from providers import make_provider
from pipeline import build_connection_request
import agent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-run", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--full", action="store_true", help="重新运行 BOM + 连接 + 原理图完整真实流程")
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")
    source = args.source_run.resolve()
    bom = BomStage.model_validate_json((source / "bom.json").read_text(encoding="utf-8"))
    requirement = json.loads((source / "run.json").read_text(encoding="utf-8"))["request"]
    if args.full:
        if not args.live:
            parser.error("--full 需要 --live")
        # 明确原模型扩写中位号/封装的笔误，不改变电路功能要求。
        requirement += ("\n实现澄清：复位上拉电阻和 LED 电阻必须分配不同位号，不复用 R1；"
                        "AMS1117-5.0 使用固定5V符号与 SOT-223 封装，不能使用可调符号或 QFN；"
                        "RESET 是低有效。静态断言不声称实测时钟频率或完成起振仿真。")
        return agent.main(["design", requirement, "--provider", "openai"])
    provider = make_provider("openai" if args.live else "fixture")
    run = RunLog("connections-live" if args.live else "connections-replay", requirement, provider)
    run.data["source_run"] = str(source)
    run.data["scope"] = "fixed existing BOM; regenerate connections only" if args.live else "replay response; no new model call"
    run.flush()
    run.write_json(run.path / "bom.json", bom.model_dump())
    rc, error = 2, None
    try:
        parse = agent.make_connection_parser(bom, use_erc=True, run=run)
        if args.live:
            system, user = build_connection_request(requirement, bom)
            bb, cc = agent.call_with_retry(provider, "connections", system, user, parse, run=run)
        else:
            response = (source / "connections-01/response.txt").read_text(encoding="utf-8")
            run.start_attempt("connections", 1, "original source run", requirement)
            run.response(response)
            bb, cc = parse(response)
            run.end_attempt("accepted_replay", 0)
        design = merge_stages(bb, cc)
        rc = agent._finish(design, run.path / "design.json", None, run=run, use_erc=True)
        print("OUTPUT", run.path, flush=True)
    except Exception as exc:
        error = run.redact(str(exc))
        print(error, file=sys.stderr)
    finally:
        run.finish(rc, error)
    return rc


if __name__ == "__main__":
    sys.exit(main())
