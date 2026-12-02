"""Exercise value review through the same CLI and locked submissions that the role skills use."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from ta_skills import cli, published_skills, run

from .helpers import TRADE_DATE, drive, submit

pytestmark = pytest.mark.usefixtures("offline_skill_install")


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
def test_primary_and_older_runs_reach_the_same_unmodified_debate(
    capsys, flags, offline_skill_install
):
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
    assert not offline_skill_install


def test_all_installs_and_schedules_three_independent_skills(capsys, offline_skill_install):
    directory = init(capsys, "--skills", "all")
    settings = run.load_state(directory)["run"]
    assert settings["skills"] == "all"
    assert settings["value_lenses"] == ["buffett", "duan", "li-lu"]
    assert offline_skill_install == [("buffett", "duan", "li-lu")]
    submit(directory, "fundamentals")
    submit(directory, "memory")
    step = json.loads(invoke(capsys, "run", "next", "--run", directory))
    assert (step["phase"], step["roles"]) == ("value_review", ["buffett", "duan", "li-lu"])
    # The aggregate and the subsequent debate retain each concurrently submitted report.
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda role: submit(directory, role), reversed(step["roles"])))
    assert all(result["accepted"] for result in results)
    assert run.next_phase(run.load_state(directory)) == ("research_debate", ["bull"])
    review = run.load_state(directory)["value_review"]
    positions = [review.index(f"{lens} argument") for lens in settings["value_lenses"]]
    assert positions == sorted(positions)


@pytest.mark.parametrize(
    "original, completed, remaining",
    [
        (["buffett", "munger", "graham", "li-lu"], False, ["buffett", "li-lu"]),
        (["munger", "graham"], False, []),
        (["munger", "graham"], True, []),
    ],
)
def test_legacy_value_runs_resume_without_repeating_completed_reviews(
    capsys, original, completed, remaining
):
    directory = init(capsys)
    submit(directory, "fundamentals")
    submit(directory, "memory")
    state = run.load_state(directory)
    state["run"].update(skills="all", value_lenses=original)
    if completed:
        state["run"]["done_roles"].append("value_reviewer")
        state["value_review"] = "Original combined review."
    run._migrate_unfinished_value_review(state)
    if completed:
        assert state["run"]["value_lenses"] == original
        assert state["value_review"] == "Original combined review."
    else:
        assert state["run"]["value_lenses"] == remaining
        assert state["run"]["legacy_value_lenses"] == original
    assert run.next_phase(state) == (
        ("value_review", remaining) if remaining else ("research_debate", ["bull"])
    )


def test_finishing_primary_and_all_together_preserves_both_reports(capsys, monkeypatch):
    extended = init(capsys, "--skills", "all")
    primary = init(capsys)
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


def test_report_retains_the_revision_used_by_an_earlier_submission(capsys, monkeypatch):
    directory = init(capsys, "--value-lenses", "duan,li-lu")
    submit(directory, "fundamentals")
    submit(directory, "memory")
    submit(directory, "duan")
    duan = published_skills.PUBLISHED_SKILLS["duan"]
    later = replace(duan, revision="f" * 40)
    monkeypatch.setitem(published_skills.PUBLISHED_SKILLS, "duan", later)
    submit(directory, "li-lu")
    report = run.load_state(directory)["value_review"]
    assert duan.source_url in report and later.source_url not in report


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
    directory = init(capsys, "--value-lenses", "duan,buffett")
    run_args = ["--run", directory]
    settings = run.load_state(directory)["run"]
    assert settings["skills"] == "all" and settings["value_lenses"] == ["buffett", "duan"]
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
    for lens in settings["value_lenses"]:
        packet = invoke(capsys, "run", "prompt", lens, *run_args)
        assert "fundamentals-1" in packet and "Current Assets,20" in packet
        assert "Fundamentals body." in packet and TRADE_DATE in packet and "English" in packet
        assert not (directory / "prompts" / f"{lens}.md").exists()

    duan = "Customer retention remains unclear."
    assert submit(directory, "duan", duan)["roles"] == ["buffett"]
    draft = directory / "drafts/buffett.md"
    args = ["run", "submit", "buffett", *run_args, "--file", draft]
    draft.write_text("\n   ", encoding="utf-8")
    assert "empty submission" in invoke(capsys, *args, expected_code=2)
    buffett = "Cash available to owners remains uncertain."
    native = f"\r\n# Owner earnings\r\n\r\n{buffett}\r\n".encode()
    draft.write_bytes(native)
    assert json.loads(invoke(capsys, *args))["roles"] == ["bull"]
    assert (directory / "outputs/buffett.md").read_bytes() == native
    assert (directory / "outputs/duan.md").read_text() == duan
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
            assert buffett in text and duan in text
        submit(directory, role)

    result = json.loads(invoke(capsys, "run", "finish", *run_args))
    assert result["rating"] == "Overweight"
    review = (Path(result["report_dir"]) / "2_research/value_review.md").read_text()
    assert review.index(buffett) < review.index(duan)
    assert all(
        published_skills.PUBLISHED_SKILLS[lens].source_url in review
        for lens in settings["value_lenses"]
    )
    assert "Value lenses: buffett, duan" in Path(result["complete_report"]).read_text()
