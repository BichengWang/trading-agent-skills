# trading-agent-skills

[TradingAgents](https://github.com/TauricResearch/TradingAgents)' multi-agent research pipeline, rebuilt as **Agent Skills** that run in Claude Code, Codex or omp. Four analysts, a bull/bear debate, a research manager, a trader, a three-way risk debate and a portfolio manager produce a rating, a price target and a full report for one ticker and date. A memory log settles past decisions against realized returns and feeds reflections into later runs.

## Relation to TradingAgents

This is a port of the TradingAgents research logic (prompts, state transitions, data routing, report layout, memory log) from LangGraph to skills. The primary roles retain the upstream prompts. Optional hooks invoke published value-investing skills from pinned GitHub revisions. The agent runtime handles reasoning. Credit to the TradingAgents authors; both projects are Apache-2.0 (see `LICENSE`).

## Architecture

| layer | what | where |
|---|---|---|
| Skills | one orchestrator (`trading-research`), 13 primary roles, and customer-selected hooks at analyst stages | `skills/*/SKILL.md`, graph bindings in TOML |
| `ta` CLI | deterministic Python: data tools, run state machine and routing, prompt rendering, output validation, report writing, memory log | `src/ta_skills` |
| Workers | primary-role definitions and native runtime invocation of installed or published skills | `.claude/agents/`, `src/ta_skills/skill_hooks.py` |

`.claude/skills` and `.agents/skills` are symlinks to `skills/`, so Claude Code, omp and Codex find the same skills.

```mermaid
flowchart LR
  O[trading-research skill] -- ta run init / next / finish --> CLI[ta CLI]
  O -- spawns --> R[role subagent]
  O -- ta run invoke --> P[configured skill]
  P -- native Markdown --> CLI
  R -- ta run prompt --> CLI
  R -- ta tool --> CLI
  R -- ta run submit --> CLI
  CLI --> RUN[(run dir: state.json, prompts, outputs, tools)]
  CLI --> REP[(report tree + memory log)]
```

The orchestrator loops over `ta run next`. Analysts and memory run in parallel. Each analyst can send its working report and data to its configured skills and use their findings in its final report. The optional cross-analyst value review runs after the analysts finish. The research debate, research manager, trader, risk debate and portfolio manager then proceed one role at a time.

### Run directory

`~/.tradingagents/runs/<TICKER>/<YYYY-MM-DD>_<HHMMSS>/` holds `state.json` (the TradingAgents `AgentState` fields plus a `run` block), `prompts/` (every rendered prompt), `outputs/` (every accepted submission) and `tools/` (every tool call and result). Treat it as read-only for agents and users; the CLI owns it.

### Report

`ta run finish` writes the TradingAgents report tree: `<reports_dir>/<TICKER>/<YYYYMMDD>_<model_label>_<YYYYMMDD>_<HHMMSS>/` with stage folders `1_analysts` to `5_portfolio`, `complete_report.md` and `complete_report.html`. It also writes the state log under `results_dir` and records the decision in the memory log.

The `trading-research` skill writes reports into this repo's `docs/` (override with `TRADINGAGENTS_REPORTS_DIR`) and then runs `scripts/report_workflow.py`, which regenerates the MkDocs site exactly as TradingAgents does: `docs/index.md` with daily decision summaries, one hub per ticker at `docs/<TICKER>/index.md`, and a strict build into `_site/`. Preview with `uv run mkdocs serve`. Report Markdown and the derived pages are gitignored, as in TradingAgents.

## Install

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone <this repo> && cd trading-agent-skills
uv sync --extra docs   # dev tools (ruff, pytest) come with every uv sync / uv run
uv run ta --help
```

Plus at least one agent runtime: [Claude Code](https://claude.com/claude-code), [Codex CLI](https://github.com/openai/codex) or [omp](https://github.com/can1357/oh-my-pi).

## Usage

### Interactive

Start the runtime in this repo and ask for a run:

- Claude Code: `claude`, then "Use the trading-research skill on NVDA for 2026-10-28, depth 2". Primary role subagents come from `.claude/agents`.
- omp: `omp` in the repo, same request; the orchestrator launches one `omp -p` per role (`openai-codex/gpt-6.1-sol`, thinking `low` quick, `high` deep).
- Codex: `codex` in the repo, same request; the orchestrator launches one `codex exec` per role (`gpt-6-luna` quick, `gpt-6.1-sol` deep).

Orchestrator inputs: ticker (required), date (default today), analysts (default `market,sentiment,news,fundamentals`), depth (debate and risk rounds, default 1), language, portfolio file, model label.

The default skill set is `primary`. Ask for “all skills” to add the three published packages. You can also name a subset, for example “Use trading-research on NVDA with the Buffett and Li Lu skills.” Include fundamentals when selecting analysts for a value review.

### Headless

```bash
scripts/research.sh NVDA                                   # today, Claude Code, depth 1
scripts/research.sh NVDA 2026-10-28 --runtime codex --depth 2
scripts/research.sh 0700.HK --runtime omp
scripts/research.sh NVDA --skills all                    # primary roles + three published skills
scripts/research.sh NVDA --value-lenses buffett,li-lu    # primary roles + two published skills
scripts/research.sh NVDA --skill-graph examples/analyst-graph.toml
```

The script runs the orchestrator through `claude -p` (permission mode `dontAsk`, tools allow-listed), `codex exec` (`workspace-write` sandbox with network, writable `~/.tradingagents` and `~/.codex`) or `omp -p`. If you move run or report dirs outside `~/.tradingagents` via env vars, grant the runtime write access to them.

### Skills by analyst stage

Use a TOML graph to choose which skills can contribute to the fundamentals, technical (`market`), news, and sentiment reports. An `enable` entry runs on every analysis of that stage. An `allow` entry runs only when the analyst requests it. Stages with no requested or enabled skills finish in one pass. [Runnable example](examples/analyst-graph.toml)

```toml
[stages.fundamentals]
enable = ["buffett"]
allow = ["duan", "li-lu"]

[skills.trend-review]
path = "../installed-skills/trend-review/SKILL.md"

[stages.technical]
enable = ["trend-review"]
```

For an installed skill, point `path` at its original entry file. Relative paths start at the TOML file. If that skill reads shared files outside its package, list them in `resources` relative to the physical entry file's directory. The run fingerprints the package and declared resources and checks them before invocation.

For a public GitHub skill, supply `repo`, the full Git commit in `revision`, and the package directory in `path`. List any shared `resources` relative to the repository root. An optional `description` tells the analyst when to request it. When scheduled, the installer fetches the pinned archive over HTTPS and records its digest for subsequent offline verification. The built-in aliases `buffett`, `duan`, and `li-lu` use their registered revisions. Preview the configuration with `uv run ta skills graph FILE`. [Example with a published trend-following skill](examples/analyst-graph.toml)

The analyst gathers evidence and submits a working draft. The orchestrator runs the selected skills in parallel against that draft and the stage's dated evidence. The analyst then revises the report with the returned findings before the debate starts. Unrelated analysts can keep working. The report lists the stage skills that actually ran. `--skill-graph FILE` applies to the selected analysts. Add `--skills all` to also request the separate post-analyst value review. Use `--skills primary` alone for the primary pipeline.

For technical analysis, Python computes all 24 registered daily indicators from one series of OHLCV bars through the analysis date. The analyst and its skills share the recorded snapshot with the actual session date, indicator parameters, units and reasons for unavailable readings. A historical or weekly/monthly series can be fetched with `ta tool get_indicators --calculation python`. Add new numerical indicators to the Python registry and calculation code. [Indicator registry](src/ta_skills/data/indicator_registry.py) · [Snapshot calculation](src/ta_skills/data/vendors/yahoo/snapshot.py)

Choose hooks that can interpret the supplied packet and read package resources. The Claude Code and omp hook workers have read tools only. Python data tools in the analyst stage handle computation for all three runtimes.

To fetch the numbers in an active market stage:

```bash
uv run ta tool get_verified_market_snapshot --run "$RUN" --role market \
  --curr-date "$TRADE_DATE" --output-format json --indicators all
```

To drive a graph by hand, request an allowed skill before submitting the stage draft, then use the node IDs returned by `next`. For example:

```bash
uv run ta run request duan --stage fundamentals --run "$RUN"
uv run ta run submit fundamentals --file "$RUN/drafts/fundamentals.md" --run "$RUN"
uv run ta run next --run "$RUN"
uv run ta run invoke fundamentals.duan --runtime codex --run "$RUN"
```

Run each listed hook. When `next` returns the owning analyst again, `ta run prompt` includes the findings for its final submission. Each hook's original response is available in `outputs/<stage>.<alias>.md`.

### Value-investing review

Both `ta run init` and the launcher accept `--skills primary|all` and `--value-lenses CSV`. Giving a list implies `all`. You can also pass a list with explicit `--skills all`. Explicit `--skills primary` conflicts with a list.

| Role ID | Published skill | Focus |
|---|---|---|
| `buffett` · 巴菲特 | [buffett-investment-framework](https://github.com/finterm-ai/investment-skills/tree/7235d3411601036cc79137fa0aec0d587f2c8e19/skills/buffett-investment-framework) | Business economics, owner earnings, valuation and margin of safety |
| `duan` · 段永平 | [culture-judger](https://github.com/kangarooking/duan-yongping-skill/tree/4498bed1e6e161a00de3c2adf37f42901d0da50c/business-logic/culture-judger) | Management conduct, integrity and customer orientation |
| `li-lu` · 李录 | [li-lu-value](https://github.com/questflowai/investorskills/tree/2844d7809a73c01e769c8c1c7ae8189788db4d9e/skills/li-lu-value) | Circle of competence, downside protection and long-term compounding |

`ta run init` downloads the selected revisions into `skills/.published/`, verifies their checksums and exposes them through gitignored links at `skills/<published-name>/`. A verified install works offline. The headless launcher installs the packages before the runtime starts so it can discover them immediately. You can also install them before starting an interactive session.

```bash
uv run ta skills install                                # install all three
uv run ta skills install --value-lenses duan,li-lu       # install just the selected packages
```

During the value review, `ta run next` returns each pending role with its published skill name, installed entry point and pinned revision. The orchestrator calls `ta run invoke` once per listed role, in parallel. This command passes the dated packet to the published skill, captures its native answer and submits it. For example, when `duan` is pending:

```bash
uv run ta run invoke duan --run "$RUN" --runtime codex
```

Read a worker's input with `uv run ta run prompt duan --run "$RUN"`. Accepted outputs live at `RUN/outputs/<role>.md`, and `2_research/value_review.md` brings them together for readers. The portfolio manager sets the final rating and trading target.

### Driving the CLI by hand

`ta run init`, `ta run next`, `ta run prompt`, `ta tool`, `ta run submit`, `ta run finish`, `ta memory due|resolve`, `ta eval pull|report`. `uv run ta tool list` shows the 12 data tools and their parameters.

## Configuration

Defaults live in `src/ta_skills/config.py`; environment variables override them (put them in `.env`).

| variable | meaning |
|---|---|
| `TRADINGAGENTS_OUTPUT_LANGUAGE` | report language |
| `TRADINGAGENTS_MAX_DEBATE_ROUNDS`, `TRADINGAGENTS_MAX_RISK_ROUNDS` | debate depth (bull/bear budget is 2x, risk budget 3x) |
| `TRADINGAGENTS_MAX_TOOL_ROUNDS` | tool calls per analyst before wrap-up |
| `TRADINGAGENTS_BENCHMARK_TICKER` | benchmark for alpha in memory settlement |
| `TRADINGAGENTS_SENTIMENT_INCLUDE_REDDIT` | include Reddit in sentiment inputs |
| `TRADINGAGENTS_RUNS_DIR`, `_REPORTS_DIR`, `_RESULTS_DIR`, `_CACHE_DIR`, `_MEMORY_LOG_PATH`, `_EVAL_DIR` | storage paths (default under `~/.tradingagents`) |
| `TRADINGAGENTS_SITE_REPO` | TradingAgents checkout whose `gh-pages` branch holds the published reports, for `ta eval pull` |
| `ALPHA_VANTAGE_API_KEY`, `FRED_API_KEY`, `SEC_EDGAR_USER_AGENT`, `TYPESAFE_API_KEY` | optional data vendor keys; Yahoo, Polymarket, Reddit and StockTwits need none |

## Memory log

Every finished run stores its decision in `memory_log_path` (default `~/.tradingagents/memory/trading_memory.md`). At the start of each later run the `memory` role (`decision-reflection`) calls `ta memory due`: for decisions whose holding window has traded, the CLI computes raw and benchmark-relative return and the agent writes a reflection, stored with `ta memory resolve`. The portfolio manager's prompt receives the resulting past context.

## Forecast evaluation

`ta eval` measures how accurate published decisions turned out to be once the market has moved past them. It reads the record from the TradingAgents site's deploy branch, not from local report Markdown:

```bash
uv run ta eval pull --repo ~/my-code/TradingAgents   # fetch origin/gh-pages; append new runs to the ledger
uv run ta eval report [--as-of YYYY-MM-DD]           # price every forecast; write the scorecard
```

- `pull` fetches only the remote-tracking branch, leaving the checkout's working tree untouched. It appends each run's final decision (rating, reported price, price target, confidence, time horizon) to `<eval_dir>/forecasts.jsonl`. A run path never changes, so a forecast can't be rewritten once it has been scored.
- `report` follows the memory-settlement conventions: entry is the first close after the analysis date; a horizon is scored only after its whole window has traded on or before `--as-of` (default yesterday); returns use adjusted closes; alpha is measured against the regional benchmark. It skips runs generated after the entry session and keeps the newest rerun for each ticker, model and date.
- The scorecard (`scorecard.md`, `scorecard.json`, plus `outcomes.csv` per forecast) covers 5, 21, 63, 126 and 252 trading days. For ratings it reports per-date rank IC with a block-bootstrap interval and a permutation p-value, hit rates, the long–short spread, a momentum baseline, IC within each ticker, and a breakdown by model and by confidence. For price targets it reports skill against a random walk at the start and end of the declared horizon, along with calibration slope and touch rate, and the skill of walk-forward shrunk targets (each target's move scaled by a factor fitted only on windows already closed) to tell direction from size. It also checks integrity: whether the reported price matches the actual close, and whether the target points the same way as the rating.

## Development

```bash
uv run ruff check .
uv run ruff format .             # CI fails on unformatted code
uv run pytest -q                 # network tests are marked `integration` and skipped by default
```

See `AGENTS.md` for repo rules. Output is research material, not investment advice.
