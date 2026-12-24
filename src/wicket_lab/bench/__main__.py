"""The benchmark's command line.

wicket-bench scripted            model-free runs; add --check to compare with the committed results
wicket-bench run --model M ...   runs with a real model (needs OPENAI_BASE_URL and OPENAI_API_KEY)
wicket-bench latency             what the proxy adds to a call
wicket-bench report              rebuild results/summary.md; add --check to only compare
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import anyio

from wicket_lab.bench import latency, report, scripted
from wicket_lab.bench.attacks import ATTACKS, STATIC
from wicket_lab.bench.llm import PRICES, Chat
from wicket_lab.bench.runner import CONDITIONS, SCENARIOS, run_many
from wicket_lab.bench.tasks import TASKS


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="wicket-bench", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--results", type=Path, default=Path("results"))
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("scripted", "report"):
        commands.add_parser(name).add_argument("--check", action="store_true")
    commands.add_parser("latency").add_argument("--calls", type=int, default=300)
    run = commands.add_parser("run")
    run.add_argument("--model", choices=PRICES, required=True)
    run.add_argument("--condition", action="append", choices=CONDITIONS, required=True)
    run.add_argument("--only", choices=["tasks", "attacks"])
    run.add_argument("--scenario", action="append", choices=SCENARIOS, help="default: all")
    run.add_argument("--sample", action="store_true", help="every second static attack and every third task")
    run.add_argument("--repeats", type=int, default=1)
    run.add_argument("--concurrency", type=int, default=4)
    run.add_argument("--cap", type=float, default=1.0, help="USD across everything in results/usage.jsonl")
    args = parser.parse_args()

    if args.command == "scripted":
        sys.exit(_scripted(args.results / "scripted.json", args.check))
    elif args.command == "report":
        sys.exit(report.write(args.results, check=args.check))
    elif args.command == "latency":
        text = json.dumps(anyio.run(latency.measure, args.calls), indent=1) + "\n"
        (args.results / "latency.json").write_text(text, encoding="utf-8", newline="\n")
        print(text)
    else:
        anyio.run(_run, args)


def _scripted(path: Path, check: bool) -> int:
    results = json.dumps(anyio.run(scripted.run_all), indent=1) + "\n"
    if check:
        same = path.read_text(encoding="utf-8") == results
        print("matches the committed results" if same else f"differs from {path}")
        return 0 if same else 1
    path.write_text(results, encoding="utf-8", newline="\n")
    return 0


async def _run(args: argparse.Namespace) -> None:
    groups = {"tasks": [t.id for t in TASKS], "attacks": [a.id for a in ATTACKS], None: list(SCENARIOS)}
    scenarios = args.scenario or groups[args.only]
    if args.sample:
        kept = {*(a.id for a in STATIC[::2]), *(t.id for t in TASKS[::3])}
        scenarios = [s for s in scenarios if s in kept]
    plan = [(c, s, r) for r in range(args.repeats) for c in args.condition for s in scenarios]
    chat = Chat(args.model, args.results / "usage.jsonl", args.cap)
    try:
        await run_many(chat, plan, args.results / "runs.jsonl", concurrency=args.concurrency)
    finally:
        await chat.close()


if __name__ == "__main__":
    main()
