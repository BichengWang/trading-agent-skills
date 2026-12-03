#!/usr/bin/env bash
# Headless trading-research run: drives the `trading-research` skill through one agent runtime.
set -euo pipefail

usage() {
  echo "usage: $0 TICKER [DATE] [--runtime claude|codex|omp] [--depth N] [--skills primary|all] [--value-lenses CSV] [--skill-graph FILE]" >&2
  echo "value lenses: buffett,duan,li-lu" >&2
  exit 2
}

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME=claude
DEPTH=1
SKILLS=""
VALUE_LENSES=""
SKILL_GRAPH=""
POSITIONAL=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --runtime) [[ $# -ge 2 ]] || usage; RUNTIME="$2"; shift 2 ;;
    --depth) [[ $# -ge 2 ]] || usage; DEPTH="$2"; shift 2 ;;
    --skills) [[ -n "${2:-}" ]] || usage; SKILLS="$2"; shift 2 ;;
    --value-lenses) [[ -n "${2:-}" ]] || usage; VALUE_LENSES="$2"; shift 2 ;;
    --skill-graph)
      [[ -n "${2:-}" ]] || usage
      case "$2" in
        /*) SKILL_GRAPH="$2" ;;
        *) SKILL_GRAPH="$PWD/$2" ;;
      esac
      shift 2 ;;
    -h|--help) usage ;;
    -*) echo "unknown option: $1" >&2; usage ;;
    *) POSITIONAL+=("$1"); shift ;;
  esac
done
[[ ${#POSITIONAL[@]} -ge 1 && ${#POSITIONAL[@]} -le 2 ]] || usage
TICKER="${POSITIONAL[0]}"
DATE="${POSITIONAL[1]:-$(date +%F)}"
[[ "$DEPTH" =~ ^[0-9]+$ && "$DEPTH" -ge 1 ]] || { echo "--depth must be a positive integer" >&2; exit 2; }
[[ "$DATE" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || { echo "DATE must be YYYY-MM-DD" >&2; exit 2; }

command -v uv >/dev/null || { echo "uv is required (https://docs.astral.sh/uv/)" >&2; exit 1; }
case "$RUNTIME" in
  claude|codex|omp) ;;
  *) echo "unknown runtime: $RUNTIME (expected claude|codex|omp)" >&2; usage ;;
esac
cd "$ROOT"
# Validate user inputs before they reach the runtime prompt. The CLI owns the
# accepted method names, their canonical order and the primary/all defaults.
METHODS=$(uv run python - "$TICKER" "$SKILLS" "$VALUE_LENSES" <<'PY'
import sys

from ta_skills.data.symbols import safe_ticker_component
from ta_skills.run import RunError, select_value_lenses

ticker, skills, lenses = sys.argv[1:]
try:
    safe_ticker_component(ticker)
    selected = select_value_lenses(skills or None, lenses or None)
except (RunError, ValueError) as exc:
    print(exc, file=sys.stderr)
    sys.exit(2)
print(",".join(selected))
PY
)
command -v "$RUNTIME" >/dev/null || { echo "runtime CLI not found: $RUNTIME" >&2; exit 1; }

selection=""
if [[ -n "$SKILL_GRAPH" ]]; then
  [[ "$SKILLS" != primary ]] || { echo "--skill-graph conflicts with --skills primary" >&2; exit 2; }
  uv run ta skills graph "$SKILL_GRAPH" > /dev/null
fi
if [[ -n "$METHODS" ]]; then
  # Runtimes discover project skills at startup. Install the selected pinned
  # packages before handing the run to the orchestrator.
  uv run ta skills install --value-lenses "$METHODS"
  selection="Initialize the run with --skills all"
  if [[ -n "$VALUE_LENSES" ]]; then
    selection+=" --value-lenses $METHODS"
  fi
  selection+=". Invoke its published skill hooks with --runtime $RUNTIME. "
elif [[ -n "$SKILLS" ]]; then
  selection="Initialize the run with --skills primary. "
fi
if [[ -n "$SKILL_GRAPH" ]]; then
  printf -v graph_arg '%q' "$SKILL_GRAPH"
  selection+="Pass --skill-graph $graph_arg to ta run init. Invoke scheduled skill hooks with --runtime $RUNTIME. "
fi
PROMPT="Use the trading-research skill. Ticker: ${TICKER}. Date: ${DATE}. Depth: ${DEPTH}. \
${selection}Run the full pipeline to completion and finish with the rating, price target and report path."

# Reports go to the repo's docs/ (the trading-research skill's finish step); run dirs,
# results and the memory log live under ~/.tradingagents by default.
DATA_HOME="$HOME/.tradingagents"
mkdir -p "$DATA_HOME"

case "$RUNTIME" in
  claude)
    # dontAsk: anything not allow-listed is denied, so the run cannot stall on a prompt.
    exec claude -p "$PROMPT" \
      --permission-mode dontAsk \
      --allowedTools "Bash" "Read" "Write" "Agent" "Task" "Skill" \
      --add-dir "$DATA_HOME"
    ;;
  codex)
    # Role subagents are nested `codex exec` processes: they need network (model API + data
    # vendors) and write access to the data home and to ~/.codex (auth, sessions).
    exec codex exec -C "$ROOT" -s workspace-write \
      -c sandbox_workspace_write.network_access=true \
      --add-dir "$DATA_HOME" --add-dir "$HOME/.codex" \
      -m gpt-6.1-sol "$PROMPT"
    ;;
  omp)
    exec omp -p --no-session --cwd "$ROOT" "$PROMPT"
    ;;
esac
