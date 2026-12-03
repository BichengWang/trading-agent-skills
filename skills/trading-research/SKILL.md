---
name: trading-research
description: "Use when the user wants a full multi-agent trading research run on a ticker (analysts, bull/bear debate, research manager, trader, risk debate, portfolio manager): produces a rating, price target and a complete report. Orchestrates one subagent per role through the deterministic `ta` CLI. Not for quick quotes or single-indicator questions."
---

# Trading Research (orchestrator)

Runs the TradingAgents pipeline as a team of role subagents. You only sequence the run; every role's reasoning happens in its own subagent, and every state change goes through `uv run ta ...`. Run all commands from the repository root.

## Inputs

| input | default | maps to |
|---|---|---|
| ticker | required | `--ticker` |
| date | today (`YYYY-MM-DD`, not in the future) | `--date` |
| analysts | `market,sentiment,news,fundamentals` | `--analysts` |
| stage graph | none | `--skill-graph FILE` enables and allows installed skills per analyst stage |
| skills | `primary` (existing research roles) | `--skills all` also invokes the published Buffett, Duan Yongping and Li Lu skills |
| value skills | all three when `--skills all` is used | `--value-lenses buffett,li-lu` selects a subset and implies `all`. Explicit `primary` conflicts. |
| depth | 1 | `--depth` (debate rounds and risk rounds) |
| language | English | `--language` |
| portfolio file | none | `--portfolio FILE` |
| model label | full name of the model you run on (e.g. `claude-fable-5-2`) | `--model-label` (also `--provider`, `--deep-model`, `--quick-model` if known) |

Ask only for the ticker if it is missing; use defaults for the rest.

The value review requires the fundamentals analyst. Preserve explicit analyst selections and surface a conflicting request. Pass a requested subset to init with `--value-lenses`.

## Pipeline

```mermaid
flowchart TD
  I[ta run init] --> A
  subgraph A[analysts phase: parallel]
    M[market] & S[sentiment] & N[news] & F[fundamentals] & R[memory]
  end
  A -->|primary| D1
  A -->|all or selected subset| V
  subgraph V[value review: parallel]
    B[buffett] & DY[duan] & LL[li-lu]
  end
  V --> D1
  subgraph D1[research debate: sequential]
    BU[bull] --> BE[bear] --> BU2[bull ...]
  end
  D1 --> RM[research_manager]
  RM --> T[trader]
  T --> D2
  subgraph D2[risk debate: sequential]
    AG[aggressive] --> CO[conservative] --> NE[neutral] --> AG2[aggressive ...]
  end
  D2 --> PM[portfolio_manager]
  PM --> FIN[ta run finish]
```

## Procedure

1. `uv run ta run init --ticker T --date D [--analysts ...] [--skill-graph FILE] [--skills primary|all] [--value-lenses CSV] [--depth N] [--language L] [--portfolio FILE] [--model-label L]`. Use the supplied graph file and omit explicit `--skills primary` with a graph. Init prints the absolute run directory, called `RUN` below.
2. Loop: `uv run ta run next --run RUN` prints `{"phase": ..., "roles": [...]}`.
   - `done`: leave the loop.
   - Track the task handle or process ID of each running role. For each listed role with no active worker, use “Installed skills” below if it appears in `hooks`, or spawn its primary worker otherwise. Both kinds of work can appear in the same response. A hook with an installation error can retry through `invoke`; dispatch other ready workers independently.
   - When any worker finishes, collect its status, remove its handle and call `next` again. An analyst can hand its working draft to its skills while another analyst is collecting data. When its skills finish, the same analyst role returns for its final report. Give it the usual role and run directory so it reads the revised prompt.
3. `uv run ta run finish --run RUN --reports-dir "${TRADINGAGENTS_REPORTS_DIR:-docs}"` prints JSON `{"report_dir", "complete_report", "rating"}`. The report lands in the repo's `docs/<TICKER>/<run>/` site tree unless `TRADINGAGENTS_REPORTS_DIR` is set.
4. If the report landed under `docs/`: `uv run python scripts/report_workflow.py --analysis-date YYYYMMDD --allow-incomplete` (the run's date) to regenerate `docs/index.md` and the ticker hub and compile `_site/`. A validation failure means the report is missing a decision field: report the error.
5. Final answer: the rating, the price target (read it from `complete_report`, portfolio manager section), the one-line thesis from the decision summary, and the report path. Do not paste the report.

## Spawning

Primary role to skill: market=`market-analyst`, sentiment=`sentiment-analyst`, news=`news-analyst`, fundamentals=`fundamentals-analyst`, bull=`bull-researcher`, bear=`bear-researcher`, research_manager=`research-manager`, trader=`trader`, aggressive=`aggressive-risk-analyst`, conservative=`conservative-risk-analyst`, neutral=`neutral-risk-analyst`, portfolio_manager=`portfolio-manager`, memory=`decision-reflection`.

Tier: `research_manager` and `portfolio_manager` are deep; every other role is quick.

Give each primary subagent the role id, skill name and `RUN`. Instruction text: `Use the <skill> skill. Run dir: <RUN>. Role: <role>.` The rendered prompt carries the other roles' outputs that it needs.

### Installed skills

For each node listed in `hooks`, start this command from the repo root. Use the active runtime (`claude`, `codex` or `omp`) and launch the listed roles in parallel.

```bash
uv run ta run invoke "$role" --run "$RUN" --runtime "$runtime"
```

The CLI passes the dated packet to the verified skill entry point and submits its native response. Stage nodes use `<stage>.<alias>`, such as `fundamentals.buffett`. The post-analyst review uses `buffett`, `duan` and `li-lu`. Check each process's exit status. Use `next` to see what remains.

In an interactive environment that can delegate to workers but lacks the corresponding runtime executable, give one worker the role, run and hook entry. Have it:

1. Read the complete dated task input from `uv run ta run prompt <role> --run "<RUN>"`.
2. Invoke the installed skill identified by `hooks[role].path` with that packet. If your runtime invokes skills by name, verify that `hooks[role].skill` resolves to that path. Follow the upstream entry point and its relative resources.
3. Save the full native response in `<RUN>/drafts/<role>.md` and submit it with `uv run ta run submit <role> --run "<RUN>" --file "<RUN>/drafts/<role>.md"`. Preserve its text, tables, headings and conclusions.

### Claude Code

For primary roles use the Agent (Task) tool with `subagent_type` = the skill name (the `.claude/agents/<skill>.md` definitions pin `sonnet` for quick roles and `opus` for deep roles). Launch ready analysts and hook commands as background tasks and check the run again on each completion.

### omp

omp's `task` tool cannot set a subagent's model, so run one `omp -p` per role from the repo root, quick roles with `--thinking low`, deep roles with `--thinking high`, both on `openai-codex/gpt-6.1-sol` (Artificial Analysis Finance & Accounting index on par with Claude Code's `sonnet`/`opus` tiers at a fraction of the cost):

```bash
omp -p --no-session --cwd "$PWD" --model openai-codex/gpt-6.1-sol --thinking low \
  "Use the market-analyst skill. Run dir: $RUN. Role: market." > "$RUN/drafts/market.omp.log" 2>&1 &
```

Background jobs and `drafts/` work as in the Codex section below.

### Codex

Run one `codex exec` per role from the repo root, quick roles with `-m gpt-6-luna`, deep roles with `-m gpt-6.1-sol`:

```bash
codex exec -m gpt-6-luna -s workspace-write \
  -c sandbox_workspace_write.network_access=true --add-dir "$HOME/.tradingagents" --add-dir "$HOME/.codex" \
  "Use the market-analyst skill. Run dir: $RUN. Role: market." > "$RUN/drafts/market.codex.log" 2>&1 &
```

Start ready workers of the `analysts` and `value_review` phases as background jobs. Keep their handles and poll the run as jobs complete. Run single-role debate and decision phases in the foreground.

## Parallelism rules

- `analysts` phase: all listed roles in parallel, including `memory`.
- `value_review` phase: all listed published skills in parallel, each writing its own draft.
- Every other phase lists exactly one role: run it alone and wait for it. Debates are strictly sequential: each speaker's prompt depends on the previous speech.
- One role per spawn; never batch two roles into one subagent.

## Failure handling

- If a worker exited without an accepted submission, retry it once. If it still fails, report the role and error. An analyst returning after its hooks succeeded is a scheduled revision pass.
- Never write a role's output yourself, never call `ta run submit` for a role, never edit anything under `RUN` (especially `state.json`). Roles are the only writers.
- `ta run init` or `finish` failures (bad date, unknown ticker, vendor error): report the error text and stop.

## Rules

- Never change the ticker or date after init. One run directory per run; never reuse a run directory for a different ticker.
- Use the run's primary roles and the hooks returned by `next`. The owning analyst chooses whether to request an allowed skill.
