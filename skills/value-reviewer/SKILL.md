---
name: value-reviewer
description: "Use when trading-research assigns the value_reviewer role for a run. Review the supplied evidence using the selected investing methods and submit one structured finding per method."
---

# Value reviewer

Run from the repository root with the absolute run directory supplied by the orchestrator.

1. Render the assignment with `uv run ta run prompt value_reviewer --run "$RUN"`. Read the full prompt, including the evidence IDs and JSON submission format.
2. Write one JSON object to `"$RUN/drafts/value_reviewer.json"`, creating the drafts directory if needed. Use the methods and evidence in the rendered prompt. Each method receives one finding.
3. Submit with `uv run ta run submit value_reviewer --run "$RUN" --file "$RUN/drafts/value_reviewer.json"`. If the command exits with code 2, use the validation error to correct the draft and resubmit once.
4. Reply with `value_reviewer: submitted` on success or `value_reviewer: FAILED - <reason>` on failure.

The only permitted inputs are in the rendered prompt. The only file you may edit is your draft.
