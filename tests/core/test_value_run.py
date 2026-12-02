"""Exercise value review through the same CLI and locked submissions that the role skills use."""

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from ta_skills import cli, run

from .helpers import TRADE_DATE, drive, submit


def invoke(capsys, *args, expected_code=0):
    code = cli.main([str(arg) for arg in args])
    output = capsys.readouterr()
    assert code == expected_code, output.err
    return output.out if code == 0 else output.err


def init(capsys, *args):
    return Path(
        invoke(
            capsys,
            "run",
            "init",
            "--ticker",
            "NVDA",
            "--date",
            TRADE_DATE,
            "--analysts",
            "fundamentals",
            *args,
        ).strip()
    )


@pytest.mark.parametrize("flags", [[], ["--skills", "primary"]])
def test_primary_and_older_runs_reach_the_same_unmodified_debate(capsys, flags):
    directory = init(capsys, *flags)
    submit(directory, "fundamentals")
    submit(directory, "memory")
    state = run.load_state(directory)
    legacy = {**state, "run": dict(state["run"])}
    legacy["run"].pop("skills", None)
    legacy["run"].pop("value_lenses", None)
    legacy.pop("value_review", None)
    assert run.next_phase(legacy) == run.next_phase(state) == ("research_debate", ["bull"])
    assert run.render_role_prompt("bull", legacy) == run.render_role_prompt("bull", state)


def test_all_selects_every_method_in_one_review(capsys):
    directory = init(capsys, "--skills", "all")
    settings = run.load_state(directory)["run"]
    assert settings["skills"] == "all"
    assert set(settings["value_lenses"]) == {"buffett", "duan", "li-lu", "munger", "graham"}
    submit(directory, "fundamentals")
    submit(directory, "memory")
    assert json.loads(invoke(capsys, "run", "next", "--run", directory)) == {
        "phase": "value_review",
        "roles": ["value_reviewer"],
    }


def test_finishing_primary_and_all_together_preserves_both_reports(capsys, monkeypatch):
    extended = init(capsys, "--skills", "all")
    primary = init(capsys)
    submit(extended, "memory")
    submit(extended, "fundamentals")
    findings = [
        {
            "method": name,
            "status": "insufficient_evidence",
            "claim": "No dated filing.",
            "evidence_ids": [],
            "counterargument": "The filing may support this case.",
            "next_observation": "Obtain the filing.",
        }
        for name in run.VALUE_LENSES
    ]
    submit(extended, "value_reviewer", json.dumps({"findings": findings}), ext="json")
    drive(extended)
    drive(primary)

    class Clock:
        current = datetime(2025, 3, 15)

        @classmethod
        def now(cls):
            return cls.current

        @classmethod
        def advance(cls, seconds):
            cls.current += timedelta(seconds=seconds)

    monkeypatch.setattr(run, "datetime", Clock)
    monkeypatch.setattr(run.time, "sleep", Clock.advance)
    first = Path(run.finish_run(extended)["report_dir"])
    second = Path(run.finish_run(primary)["report_dir"])
    assert first != second
    assert (first / "2_research/value_review.md").is_file()
    assert not (second / "2_research/value_review.md").exists()


@pytest.mark.parametrize(
    "selection, message",
    [
        (["--skills", "primary", "--value-lenses", "duan"], "--value-lenses"),
        (["--value-lenses", "unknown"], "invalid --value-lenses"),
        (["--value-lenses", ""], "invalid --value-lenses"),
        (["--skills", "all", "--analysts", "market"], "fundamentals"),
    ],
)
def test_invalid_selection_fails_before_creating_a_run(capsys, isolated_config, selection, message):
    error = invoke(
        capsys, "run", "init", "--ticker", "NVDA", "--date", TRADE_DATE, *selection, expected_code=1
    )
    assert message in error
    assert not (Path(isolated_config["runs_dir"]) / "NVDA").exists()


def test_selected_methods_reach_debate_risk_portfolio_and_report(capsys, monkeypatch):
    directory = init(capsys, "--value-lenses", "graham,duan")
    run_args = ["--run", directory]
    settings = run.load_state(directory)["run"]
    assert settings["skills"] == "all" and settings["value_lenses"] == ["duan", "graham"]
    filing = (
        "# Balance Sheet for NVDA (annual), USD in millions\n"
        f"# SEC EDGAR facts filed on or before {TRADE_DATE}, at the values filed then\n\n"
        ",2024-01-28\nCurrent Assets,20\nCurrent Liabilities,30\n"
    )
    monkeypatch.setattr("ta_skills.tools.call_tool", lambda *args, **kwargs: filing)
    invoke(
        capsys, "tool", "get_balance_sheet", *run_args, "--role", "fundamentals", "--freq", "annual"
    )
    submit(directory, "fundamentals")
    submit(directory, "memory")
    prompt = invoke(capsys, "run", "prompt", "value_reviewer", *run_args)
    assert "fundamentals-1" in prompt and "Current Assets,20" in prompt
    assert "Fundamentals body." in prompt

    claim = "Reported current assets fall short of current liabilities."
    findings = [
        {
            "method": "duan",
            "status": "insufficient_evidence",
            "claim": "The balance sheet gives no evidence on customer retention.",
            "evidence_ids": [],
            "counterargument": "High retention could still be present.",
            "next_observation": "Read the dated customer cohort disclosure.",
        },
        {
            "method": "graham",
            "status": "assessed",
            "claim": claim,
            "evidence_ids": ["fundamentals-999"],
            "counterargument": "An asset sale could improve recoveries.",
            "next_observation": "Read the collateral and creditor priority note.",
        },
    ]
    draft = directory / "drafts/value_reviewer.json"
    args = ["run", "submit", "value_reviewer", *run_args, "--file", draft]
    draft.write_text(json.dumps({"findings": findings}), encoding="utf-8")
    assert "fundamentals-999" in invoke(capsys, *args, expected_code=2)
    findings[1]["evidence_ids"] = ["fundamentals-1"]
    draft.write_text(json.dumps({"findings": findings}), encoding="utf-8")
    assert json.loads(invoke(capsys, *args))["roles"] == ["bull"]
    for role in (
        "bull",
        "bear",
        "research_manager",
        "trader",
        "aggressive",
        "conservative",
        "neutral",
        "portfolio_manager",
    ):
        text = invoke(capsys, "run", "prompt", role, *run_args)
        if role not in ("research_manager", "trader"):
            assert claim in text
        submit(directory, role)

    result = json.loads(invoke(capsys, "run", "finish", *run_args))
    assert result["rating"] == "Overweight"
    assert claim in (Path(result["report_dir"]) / "2_research/value_review.md").read_text()
    assert "Value lenses: duan, graham" in Path(result["complete_report"]).read_text()
