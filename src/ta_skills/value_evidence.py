"""Run-local sources for value review, drawn from the analysts' existing tool calls."""

import json
from contextlib import suppress

from ta_skills.data.date_window import as_of, as_of_window

# One result per tool, with separate annual and quarterly statement slots.
_TOOLS = {
    "get_fundamentals",
    "get_income_statement",
    "get_balance_sheet",
    "get_cashflow",
    "get_insider_transactions",
    "get_news",
    "get_verified_market_snapshot",
}


def excerpt(text: str, limit: int = 4200) -> str:
    if len(text) <= limit:
        return text
    # Some vendors return their entire feed as a single line of JSON.
    if text.startswith(("{", "[")):
        with suppress(json.JSONDecodeError):
            text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    if len(text) <= limit:
        return text
    # Prefer complete rows. For long prose, stop before the last incomplete word.
    prefix = text[:limit]
    prefix = prefix.rpartition("\n" if "\n" in prefix else " ")[0]
    return prefix + "\n[Remaining source text omitted]" if prefix.strip() else ""


def record_evidence(
    state: dict, role: str, call: int, tool: str, params: dict, output: str
) -> None:
    """Keep the newest usable call per slot. Concurrent calls can finish out of order."""
    run = state["run"]
    if role in run["done_roles"] or role not in run["selected_analysts"] or tool not in _TOOLS:
        return
    text = output.strip()
    if (
        not text
        or text.startswith(("NO_DATA", "DATA_UNAVAILABLE", "Error:", "<", "No news found"))
        or "withheld for this date" in text.lower()
    ):
        return
    if text.startswith(("{", "[")):
        with suppress(json.JSONDecodeError):
            data = json.loads(text)
            if not data or (tool == "get_news" and isinstance(data, dict) and not data.get("feed")):
                return
    trade_date = state["trade_date"]
    effective = dict(params)
    if tool == "get_news":
        try:
            effective["start_date"], effective["end_date"] = as_of_window(
                params.get("start_date"), params.get("end_date"), trade_date
            )
        except ValueError:
            return
    else:
        effective["as_of"] = as_of(effective.pop("curr_date", None), trade_date)
    slot = tool
    if tool in {"get_income_statement", "get_balance_sheet", "get_cashflow"}:
        slot += "-" + (
            "annual" if (params.get("freq") or "quarterly").lower() == "annual" else "quarterly"
        )
    entries = run.setdefault("value_evidence", {})
    if slot in entries and entries[slot]["call"] >= call:
        return
    snippet = excerpt(text)
    if not snippet:
        return
    entries[slot] = {
        "id": f"{role}-{call}",
        "call": call,
        "tool": tool,
        "params": effective,
        "text": snippet,
    }


def source_label(entry: dict) -> str:
    arguments = json.dumps(entry["params"], ensure_ascii=False, sort_keys=True)
    return f"[{entry['id']}] {entry['tool']} {arguments}"


def review_sources(state: dict) -> dict[str, dict]:
    """Return exactly the sources the reviewer can cite, in stable display order."""
    slots = state["run"].get("value_evidence", {})
    return {slots[key]["id"]: slots[key] for key in sorted(slots)}
