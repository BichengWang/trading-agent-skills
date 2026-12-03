"""The ``ta`` command: data tools, run state, prompt rendering, submissions, memory and reports.

Every command prints machine-readable output on stdout; errors go to stderr with
a non-zero exit status (2 = a submission was rejected and may be corrected).
"""

from __future__ import annotations

import argparse
import json
import sys

from ta_skills import __version__, published_skills, run


def _print_json(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


# --- ta run -----------------------------------------------------------------------------------


def _cmd_init(args) -> None:
    run_dir = run.init_run(
        ticker=args.ticker,
        trade_date=args.date,
        analysts=args.analysts,
        depth=args.depth,
        debate_rounds=args.debate_rounds,
        risk_rounds=args.risk_rounds,
        language=args.language,
        portfolio=args.portfolio,
        asset_type=args.asset_type,
        model_label=args.model_label,
        provider=args.provider,
        deep_model=args.deep_model,
        quick_model=args.quick_model,
        skills=args.skills,
        value_lenses=args.value_lenses,
        skill_graph=args.skill_graph,
    )
    print(run_dir)


def _cmd_next(args) -> None:
    from ta_skills.skill_graph import SkillGraphError

    state = run.load_state(args.run)
    phase, roles = run.next_phase(state)
    result = {"phase": phase, "roles": roles}
    hooks = {}
    for role in roles:
        if phase == "value_review" or run.stage_skill(state, role):
            try:
                hooks[role] = run.skill_hook_for_state(state, role)
            except (SkillGraphError, published_skills.SkillInstallError) as exc:
                # Other stages can still run while this package is unavailable.
                hooks[role] = {"error": str(exc)}
    if hooks:
        result["hooks"] = hooks
    _print_json(result)


def _installed_hooks(roles: list[str]) -> dict[str, dict]:
    published_skills.ensure_skills(roles)
    hooks = {}
    for role in roles:
        spec = published_skills.PUBLISHED_SKILLS[role]
        hooks[role] = {
            "skill": spec.name,
            "path": str(published_skills.skill_path(role)),
            "repository": spec.repo,
            "revision": spec.revision,
            "source_path": spec.path,
        }
    return hooks


def _cmd_install(args) -> None:
    _print_json(_installed_hooks(run.select_value_lenses("all", args.value_lenses)))


def _cmd_graph(args) -> None:
    from ta_skills.skill_graph import load_graph

    _print_json(load_graph(args.file))


def _cmd_invoke(args) -> None:
    from ta_skills.skill_hooks import invoke

    _print_json(invoke(args.run, args.role, args.runtime))


def _cmd_request(args) -> None:
    role = run.request_stage_skill(args.run, args.stage, args.skill)
    _print_json({"role": role})


def _cmd_prompt(args) -> None:
    if args.role == "memory":
        # The memory role has no single prompt: one per settled decision, rendered by `memory due`.
        _print_json(run.memory_due(args.run))
        return
    sys.stdout.write(run.prompt_for(args.run, args.role) + "\n")


def _cmd_submit(args) -> None:
    _print_json(run.submit_role(args.run, args.role, args.file))


def _cmd_finish(args) -> None:
    _print_json(run.finish_run(args.run, reports_dir=args.reports_dir, html=not args.no_html))


# --- ta memory --------------------------------------------------------------------------------


def _cmd_memory_due(args) -> None:
    _print_json(run.memory_due(args.run))


def _cmd_memory_resolve(args) -> None:
    resolved = run.memory_resolve(args.run, args.ticker, args.date, args.file)
    _print_json({"ticker": args.ticker, "date": args.date, "resolved": resolved})


# --- ta eval ----------------------------------------------------------------------------------


def _cmd_eval_pull(args) -> None:
    from pathlib import Path

    from ta_skills.config import get_config
    from ta_skills.evaluation.ledger import pull

    config = get_config()
    repo = args.repo or config.get("eval_site_repo")
    if not repo:
        raise run.RunError(
            "ta eval pull needs --repo (or TRADINGAGENTS_SITE_REPO): a TradingAgents "
            "checkout whose remote has the published site branch"
        )
    ledger = Path(config["eval_dir"]).expanduser() / "forecasts.jsonl"
    _print_json(
        pull(ledger, Path(repo), remote=args.remote, branch=args.branch, fetch=not args.no_fetch)
    )


def _cmd_eval_report(args) -> None:
    from datetime import date, timedelta
    from pathlib import Path

    from ta_skills.config import get_config
    from ta_skills.evaluation.ledger import load_ledger
    from ta_skills.evaluation.metrics import build_scorecard, render_markdown
    from ta_skills.evaluation.outcomes import score_ledger

    config = get_config()
    out = Path(config["eval_dir"]).expanduser()
    ledger = out / "forecasts.jsonl"
    forecasts = load_ledger(ledger)
    if not forecasts:
        raise run.RunError(f"no forecasts in {ledger}; run `ta eval pull` first")
    # Yesterday by default: today's bar may still be trading.
    as_of = args.as_of or (date.today() - timedelta(days=1)).isoformat()
    outcomes, failed = score_ledger(forecasts, config, as_of)
    outcomes.to_csv(out / "outcomes.csv", index=False)
    card = build_scorecard(
        outcomes, as_of, {"ledger": str(ledger), "commit": forecasts[-1]["source_commit"]}
    )
    card["coverage"]["price_failures"] = failed
    (out / "scorecard.json").write_text(json.dumps(card, indent=2, default=str), encoding="utf-8")
    (out / "scorecard.md").write_text(render_markdown(card), encoding="utf-8")
    _print_json(
        {
            "as_of": as_of,
            "decisions": card["coverage"]["decisions"],
            "price_failures": failed,
            "scorecard": str(out / "scorecard.md"),
            "outcomes": str(out / "outcomes.csv"),
        }
    )


# --- ta tool ----------------------------------------------------------------------------------


def _tool_signature(spec, required) -> str:
    parts = []
    for p in spec.params:
        default = "" if p.default is required else f" = {p.default!r}"
        parts.append(f"--{p.name} <{p.type.__name__}>{default}")
    return " ".join(parts)


def _list_tools(role: str | None) -> None:
    from ta_skills.tools import REQUIRED, TOOLS

    if role is not None and role not in run.ANALYSTS:
        raise run.RunError(f"unknown analyst role {role!r}; analysts: {', '.join(run.ANALYSTS)}")
    names = list(TOOLS) if role is None else list(run.ANALYST_TOOLS[role])
    if not names:
        print(f"The {role} analyst has no tools: its data is pre-fetched into its prompt.")
        return
    blocks = []
    for name in names:
        spec = TOOLS[name]
        lines = [f"{name} {_tool_signature(spec, REQUIRED)}".rstrip()]
        for p in spec.params:
            need = "required" if p.default is REQUIRED else f"default {p.default!r}"
            lines.append(f"  --{p.name} ({p.type.__name__}, {need}): {p.help}")
        lines.append("")
        lines.extend(f"  {line}" if line else "" for line in spec.description.splitlines())
        blocks.append("\n".join(lines))
    print("\n\n".join(blocks))


def _tool_params(spec, extras: list[str]) -> dict[str, str]:
    """``--name value`` pairs of a tool call, checked against the tool's own parameters."""
    allowed = {p.name for p in spec.params}
    params: dict[str, str] = {}
    i = 0
    while i < len(extras):
        arg = extras[i]
        if not arg.startswith("--"):
            raise run.RunError(
                f"unexpected argument {arg!r}; tool parameters are --name value pairs"
            )
        name, eq, value = arg[2:].partition("=")
        if not eq:
            i += 1
            if i >= len(extras):
                raise run.RunError(f"--{name} needs a value")
            value = extras[i]
        if name.replace("-", "_") not in allowed:
            raise run.RunError(
                f"{spec.name} has no parameter --{name}; it takes: "
                f"{', '.join('--' + n for n in sorted(allowed)) or 'none'}"
            )
        params[name.replace("-", "_")] = value
        i += 1
    return params


def _cmd_tool(args, extras: list[str]) -> None:
    if args.name == "list":
        if extras:
            raise run.RunError(f"unexpected arguments: {' '.join(extras)}")
        _list_tools(args.role)
        return
    if not args.run or not args.role:
        raise run.RunError("ta tool NAME needs --run DIR and --role ROLE")
    from ta_skills.tools import TOOLS

    spec = TOOLS.get(args.name)
    if spec is None:
        raise run.RunError(f"unknown tool {args.name!r}; see `ta tool list`")
    sys.stdout.write(
        run.run_tool(args.run, args.name, args.role, _tool_params(spec, extras)) + "\n"
    )


# --- parser -----------------------------------------------------------------------------------


def _role_arg(value: str) -> str:
    stage, _, alias = value.partition(".")
    if value in run.ROLES or (stage in run.ANALYSTS and alias):
        return value
    raise argparse.ArgumentTypeError(f"unknown role {value!r}; use a role listed by 'run next'")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ta",
        allow_abbrev=False,
        description="trading-agent-skills: deterministic data tools, run state, prompts and reports "
        "for the TradingAgents role skills.",
    )
    parser.add_argument("--version", action="version", version=f"ta {__version__}")
    top = parser.add_subparsers(
        dest="group", required=True, metavar="{run,tool,memory,eval,skills}"
    )

    skills = top.add_parser("skills", help="inspect a stage graph or install published skills")
    skills_sub = skills.add_subparsers(dest="command", required=True)
    p = skills_sub.add_parser(
        "install", help="install the pinned upstream packages for this checkout"
    )
    p.add_argument(
        "--value-lenses", metavar="NAMES", help="comma-separated selection (default: all three)"
    )
    p.set_defaults(func=_cmd_install)

    p = skills_sub.add_parser(
        "graph", help="validate a TOML stage graph and show its skill bindings"
    )
    p.add_argument("file", metavar="FILE")
    p.set_defaults(func=_cmd_graph)

    # ta run ...
    run_p = top.add_parser("run", help="create and drive a research run")
    run_sub = run_p.add_subparsers(dest="command", required=True)

    p = run_sub.add_parser("init", help="create a run directory; prints its path")
    p.add_argument("--ticker", required=True)
    p.add_argument("--date", required=True, help="analysis date, YYYY-MM-DD, not in the future")
    p.add_argument(
        "--skill-graph", metavar="FILE", help="TOML file configuring skills by analyst stage"
    )
    p.add_argument(
        "--skills",
        choices=("primary", "all"),
        help="run the primary pipeline (default), or also invoke the published investment skills",
    )
    p.add_argument(
        "--value-lenses",
        metavar="NAMES",
        help=f"select published skills ({', '.join(published_skills.PUBLISHED_SKILLS)}); implies --skills all",
    )
    p.add_argument(
        "--analysts",
        default="market,sentiment,news,fundamentals",
        help="comma-separated: market, sentiment, news, fundamentals (technical = market, social = sentiment)",
    )
    p.add_argument(
        "--depth",
        type=int,
        help="rounds for both debates; an exported "
        f"{run.DEBATE_ROUNDS_ENV} / {run.RISK_ROUNDS_ENV} wins over it",
    )
    p.add_argument(
        "--debate-rounds", type=int, help="bull/bear rounds (explicit; beats the environment)"
    )
    p.add_argument(
        "--risk-rounds", type=int, help="risk-analyst rounds (explicit; beats the environment)"
    )
    p.add_argument(
        "--language", help="output language (default: config / TRADINGAGENTS_OUTPUT_LANGUAGE)"
    )
    p.add_argument("--portfolio", metavar="FILE", help="portfolio JSON: cash, currency, positions")
    p.add_argument("--asset-type", choices=("auto", "stock", "crypto"), default="auto")
    p.add_argument("--model-label", help="label for the report folder (default: the deep model)")
    p.add_argument("--provider", default="unspecified")
    p.add_argument("--deep-model", default="unspecified")
    p.add_argument("--quick-model", default="unspecified")
    p.set_defaults(func=_cmd_init)

    p = run_sub.add_parser("next", help="print the phase and the roles to run now, as JSON")
    p.add_argument("--run", required=True, metavar="DIR")
    p.set_defaults(func=_cmd_next)

    p = run_sub.add_parser("prompt", help="print a role's fully rendered prompt")
    p.add_argument(
        "role", type=_role_arg, help="primary role or a scheduled skill node from 'run next'"
    )
    p.add_argument("--run", required=True, metavar="DIR")
    p.set_defaults(func=_cmd_prompt)

    p = run_sub.add_parser("submit", help="validate and apply a role's output")
    p.add_argument(
        "role", type=_role_arg, help="primary role or a scheduled skill node from 'run next'"
    )
    p.add_argument("--run", required=True, metavar="DIR")
    p.add_argument(
        "--file",
        metavar="PATH",
        help="markdown (free-text roles) or JSON (structured roles); omitted for the memory role",
    )
    p.set_defaults(func=_cmd_submit)

    p = run_sub.add_parser("request", help="request an optional skill allowed for an analyst stage")
    p.add_argument("skill", help="skill alias in the stage's allow list")
    p.add_argument("--stage", required=True, help="analyst stage requesting this skill")
    p.add_argument("--run", required=True, metavar="DIR")
    p.set_defaults(func=_cmd_request)

    p = run_sub.add_parser("invoke", help="invoke a scheduled skill and submit its native response")
    p.add_argument(
        "role", type=_role_arg, help="skill node listed in the hooks returned by 'run next'"
    )
    p.add_argument("--run", required=True, metavar="DIR")
    p.add_argument("--runtime", required=True, choices=("claude", "codex", "omp"))
    p.set_defaults(func=_cmd_invoke)

    p = run_sub.add_parser("finish", help="write the report tree and record the decision")
    p.add_argument("--run", required=True, metavar="DIR")
    p.add_argument("--reports-dir", metavar="D")
    p.add_argument("--no-html", action="store_true", help="skip complete_report.html")
    p.set_defaults(func=_cmd_finish)

    # ta tool ...
    p = top.add_parser(
        "tool",
        help="run an analyst's data tool (`ta tool list` shows them)",
        description="ta tool NAME --run DIR --role ROLE [--<param> value ...]   run a tool\n"
        "ta tool list [--role ROLE]                                 list tools",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("name", metavar="NAME|list")
    p.add_argument("--run", metavar="DIR")
    p.add_argument("--role", metavar="ROLE")
    p.set_defaults(func=_cmd_tool, takes_extras=True)

    # ta memory ...
    mem = top.add_parser("memory", help="settle and reflect on past decisions")
    mem_sub = mem.add_subparsers(dest="command", required=True)
    p = mem_sub.add_parser(
        "due", help="price outcomes of settled decisions, with reflection prompts"
    )
    p.add_argument("--run", required=True, metavar="DIR")
    p.set_defaults(func=_cmd_memory_due)
    p = mem_sub.add_parser("resolve", help="write a reflection into the memory log")
    p.add_argument("--run", required=True, metavar="DIR")
    p.add_argument("--ticker", required=True)
    p.add_argument("--date", required=True)
    p.add_argument("--file", required=True, metavar="PATH")
    p.set_defaults(func=_cmd_memory_resolve)

    # ta eval ...
    ev = top.add_parser("eval", help="score published forecasts against realized prices")
    ev_sub = ev.add_subparsers(dest="command", required=True)
    p = ev_sub.add_parser("pull", help="append newly published decisions to the forecast ledger")
    p.add_argument(
        "--repo", metavar="DIR", help="TradingAgents checkout (default: TRADINGAGENTS_SITE_REPO)"
    )
    p.add_argument("--remote", default="origin")
    p.add_argument("--branch", default="gh-pages", help="published site branch")
    p.add_argument("--no-fetch", action="store_true", help="read the ref as already fetched")
    p.set_defaults(func=_cmd_eval_pull)
    p = ev_sub.add_parser("report", help="price the ledger's forecasts and write the scorecard")
    p.add_argument(
        "--as-of", metavar="YYYY-MM-DD", help="last price bar to use (default: yesterday)"
    )
    p.set_defaults(func=_cmd_eval_report)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args, extras = parser.parse_known_args(argv)
    if extras and not getattr(args, "takes_extras", False):
        parser.error(f"unrecognized arguments: {' '.join(extras)}")
    try:
        if getattr(args, "takes_extras", False):
            args.func(args, extras)
        else:
            args.func(args)
    except run.RunError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.code
    except Exception as exc:  # noqa: BLE001 — a command failure is a message and a status, not a traceback
        from ta_skills.prompts import PromptError

        print(f"error: {exc}", file=sys.stderr)
        return 3 if isinstance(exc, PromptError) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
