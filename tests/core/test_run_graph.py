"""Run a configured analyst stage from its first tool call through its final report."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from ta_skills import run

from .helpers import SENTIMENT, TRADE_DATE, drive, new_run, submit

SNAPSHOT_PARAMS = {"curr_date": TRADE_DATE, "output_format": "json"}


def graph(tmp_path, stages):
    package = tmp_path / "review"
    package.mkdir()
    (package / "SKILL.md").write_text(
        "---\nname: independent-review\ndescription: Review the supplied data.\n---\n# Review\n",
        encoding="utf-8",
    )
    path = tmp_path / "graph.toml"
    path.write_text('[skills.review]\npath = "review/SKILL.md"\n' + stages, encoding="utf-8")
    return path


def next_roles(directory):
    return run.next_phase(run.load_state(directory))


def test_graph_stages_use_their_own_inputs_and_feed_their_revised_reports(tmp_path, monkeypatch):
    path = graph(tmp_path, '[stages.technical]\nenable=["review"]\n[stages.news]\nallow=["review"]')
    directory = new_run(analysts="technical,news,fundamentals", skill_graph=path)
    # A resumed run uses the saved selection, including an optional node requested by its analyst.
    path.unlink()
    assert run.request_stage_skill(directory, "news", "review") == "news.review"
    assert run.request_stage_skill(directory, "news", "review") == "news.review"
    assert "request ALIAS --stage news" in run.prompt_for(directory, "news")
    assert next_roles(directory) == ("analysts", ["market", "news", "fundamentals", "memory"])
    # Preserve every value of the structured technical packet, beyond the generic excerpt size.
    snapshot = json.dumps(
        {
            "ohlcv": {"close": 105},
            "indicators": {"rsi": {"value": 71}},
            "recent_closes": list(range(1300)),
        }
    )
    news_data = "An audit changed the earnings date."
    monkeypatch.setattr(
        "ta_skills.tools.call_tool",
        lambda name, *_args, **_kwargs: news_data if name == "get_news" else snapshot,
    )
    assert (
        run.run_tool(directory, "get_verified_market_snapshot", "market", SNAPSHOT_PARAMS)
        == snapshot
    )
    assert run.run_tool(directory, "get_news", "news", {}) == news_data
    working = "Technical working report."
    result = submit(directory, "market", working)
    assert result["provisional"] and result["roles"] == [
        "market.review",
        "news",
        "fundamentals",
        "memory",
    ]
    assert run.load_state(directory)["market_report"] == ""
    assert (directory / "outputs/market.working.md").read_text() == working
    assert not (directory / "outputs/market.md").exists()
    with pytest.raises(run.RunError, match="not runnable"):
        submit(directory, "market", "Premature final.")
    submit(directory, "news", "News working report.")
    assert next_roles(directory) == (
        "analysts",
        ["market.review", "news.review", "fundamentals", "memory"],
    )
    info = run.skill_hook(directory, "market.review")
    assert info["skill"] == "independent-review"
    assert Path(info["path"]).parent == tmp_path / "review"
    market_packet = run.prompt_for(directory, "market.review")
    assert all(term in market_packet for term in (working, snapshot, "[market-1]", "2025-03-14"))
    assert news_data not in market_packet
    news_packet = run.prompt_for(directory, "news.review")
    assert news_data in news_packet and snapshot not in news_packet
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert all(
            entry["accepted"]
            for entry in pool.map(
                lambda role: submit(directory, role),
                ["news.review", "market.review", "fundamentals"],
            )
        )
    with pytest.raises(run.RunError, match="not runnable"):
        submit(directory, "news.review")
    assert next_roles(directory) == ("analysts", ["market", "news", "memory"])
    market_revision = run.prompt_for(directory, "market")
    news_revision = run.prompt_for(directory, "news")
    assert all(term in market_revision for term in (working, snapshot, "market.review argument"))
    assert "news.review argument" not in market_revision
    assert "news.review argument" in news_revision and "market.review argument" not in news_revision
    final_market = "Revised price view after the market reviewer challenged the signal."
    final_news = "Revised news view after the news reviewer checked the filing."
    submit(directory, "market", final_market)
    submit(directory, "news", final_news)
    submit(directory, "memory")
    assert next_roles(directory) == ("research_debate", ["bull"])
    debate = run.prompt_for(directory, "bull")
    assert final_market in debate and final_news in debate and working not in debate
    drive(directory)
    report = Path(run.finish_run(directory, html=False)["complete_report"])
    assert final_market in report.read_text() and final_news in report.read_text()


def test_requested_and_enabled_hooks_block_independently_and_accept_a_retry(
    tmp_path, offline_skill_install, monkeypatch, isolated_config
):
    isolated_config["max_tool_rounds"] = 1
    path = graph(tmp_path, '[stages.market]\nenable=["review"]\nallow=["duan","li-lu"]')
    directory = new_run(analysts="market", skill_graph=path)
    assert run.request_stage_skill(directory, "technical", "duan") == "market.duan"
    with pytest.raises(run.RunError, match="--curr-date " + TRADE_DATE):
        submit(directory, "market")
    assert "last market tool round" in run.run_tool(directory, "get_stock_data", "market", {})
    missing = "NO_DATA_AVAILABLE: No session on or before the cutoff."
    monkeypatch.setattr("ta_skills.tools.call_tool", lambda *_a, **_kw: "Error: Invalid indicator.")
    with pytest.raises(run.RunError, match="Invalid indicator"):
        run.run_tool(directory, "get_verified_market_snapshot", "market", SNAPSHOT_PARAMS)
    monkeypatch.setattr("ta_skills.tools.call_tool", lambda *_a, **_kw: missing)
    assert (
        run.run_tool(directory, "get_verified_market_snapshot", "market", SNAPSHOT_PARAMS)
        == missing
    )
    submit(directory, "market")
    with pytest.raises(run.RunError, match="before submitting"):
        run.request_stage_skill(directory, "market", "li-lu")
    with pytest.raises(run.RunError, match="not runnable"):
        run.skill_hook(directory, "market.li-lu")
    assert not offline_skill_install
    assert run.skill_hook(directory, "market.duan")["repository"]
    assert offline_skill_install == [("duan",)]
    packet = run.prompt_for(directory, "market.review")
    assert missing in packet
    assert "frozen" in run.run_tool(directory, "get_stock_data", "market", {})
    assert run.load_state(directory)["run"]["tool_calls"]["market"] == 1
    assert packet == run.prompt_for(directory, "market.duan")
    with pytest.raises(run.RunError, match="empty"):
        submit(directory, "market.review", " ")
    assert next_roles(directory)[1] == ["market.review", "market.duan", "memory"]
    native = b"## Review\r\n\r\nFindings.\r\n"
    answer = tmp_path / "answer.md"
    answer.write_bytes(native)
    run.submit_role(directory, "market.review", answer)
    assert (directory / "outputs/market.review.md").read_bytes() == native
    assert next_roles(directory)[1] == ["market.duan", "memory"]
    submit(directory, "market.duan")
    assert next_roles(directory)[1] == ["market", "memory"]
    assert run.load_state(directory)["run"]["stage_results"]["market.review"] == native.decode()


def test_handoff_waits_for_inflight_evidence_and_leaves_independent_stage_runnable(
    tmp_path, monkeypatch
):
    path = graph(tmp_path, '[stages.news]\nenable=["review"]')
    directory = new_run(analysts="news,fundamentals", skill_graph=path)
    started, release = Event(), Event()

    def fetch(*args, **kwargs):
        started.set()
        assert release.wait(timeout=5)
        return "Evidence from an in-flight call."

    monkeypatch.setattr("ta_skills.tools.call_tool", fetch)
    with ThreadPoolExecutor(max_workers=3) as pool:
        tool = pool.submit(run.run_tool, directory, "get_news", "news", {})
        assert started.wait(timeout=5)
        handoff = pool.submit(submit, directory, "news")
        assert pool.submit(submit, directory, "fundamentals").result(timeout=5)["accepted"]
        assert not handoff.done()
        release.set()
        assert handoff.result(timeout=5)["provisional"]
        assert tool.result(timeout=5) in run.prompt_for(directory, "news.review")


def test_unused_allowed_and_unselected_stages_need_no_install_or_second_pass(
    tmp_path, offline_skill_install
):
    path = graph(tmp_path, '[stages.market]\nenable=["li-lu"]\n[stages.news]\nallow=["duan"]')
    with pytest.raises(run.RunError, match="primary"):
        new_run(skill_graph=path, skills="primary")
    directory = new_run(analysts="news", skill_graph=path)
    with pytest.raises(run.RunError, match="not configured"):
        run.request_stage_skill(directory, "market", "li-lu")
    assert "provisional" not in submit(directory, "news")
    with pytest.raises(run.RunError, match="before submitting"):
        run.request_stage_skill(directory, "news", "duan")
    submit(directory, "memory")
    assert next_roles(directory) == ("research_debate", ["bull"])
    assert not offline_skill_install


def test_structured_analyst_keeps_schema_and_uses_its_prefetched_sources(tmp_path):
    path = graph(tmp_path, '[stages.sentiment]\nenable=["review"]')
    directory = new_run(analysts="sentiment", skill_graph=path)
    run.prompt_for(directory, "sentiment")
    with pytest.raises(run.RunError):
        submit(directory, "sentiment", "Invalid structured draft.")
    assert "stage_drafts" not in run.load_state(directory)["run"]
    submit(directory, "sentiment")
    packet = run.prompt_for(directory, "sentiment.review")
    assert "NEWS-BLOCK" in packet and SENTIMENT["narrative"] in packet
    submit(directory, "sentiment.review", "Consider the audience bias.")
    final = {**SENTIMENT, "narrative": "The reviewer identified audience bias."}
    with pytest.raises(run.RunError):
        submit(directory, "sentiment", "Invalid final.")
    submit(directory, "sentiment", json.dumps(final))
    state = run.load_state(directory)
    assert final["narrative"] in state["sentiment_report"]
    assert state["run"]["done_roles"].count("sentiment") == 1


def test_stage_graph_can_precede_an_explicit_legacy_all_review(tmp_path, offline_skill_install):
    path = graph(tmp_path, '[stages.fundamentals]\nenable=["review"]')
    directory = new_run(analysts="fundamentals", skill_graph=path, skills="all")
    submit(directory, "memory")
    submit(directory, "fundamentals")
    submit(directory, "fundamentals.review")
    submit(directory, "fundamentals", "Fundamentals revised against the stage review.")
    assert next_roles(directory) == ("value_review", list(run.VALUE_LENSES))
    assert "Fundamentals revised" in run.prompt_for(directory, "buffett")
