import json
from pathlib import Path

import pytest

from ta_skills import cli, published_skills, run, skill_hooks
from ta_skills.data.files import locked

from .helpers import TRADE_DATE, drive, submit


def test_optional_hook_reaches_cli_dispatch_and_report_metadata(
    tmp_path, capsys, offline_skill_install
):
    graph = tmp_path / "graph.toml"
    graph.write_text('[stages.fundamentals]\nallow = ["duan", "li-lu"]\n')

    def call(*args):
        assert cli.main(list(map(str, args))) == 0
        return capsys.readouterr().out

    preview = json.loads(call("skills", "graph", graph))
    assert preview["stages"]["fundamentals"]["allow"] == ["duan", "li-lu"]
    directory = Path(
        call(
            "run",
            "init",
            "--ticker",
            "NVDA",
            "--date",
            TRADE_DATE,
            "--analysts",
            "fundamentals",
            "--skill-graph",
            graph,
        ).strip()
    )
    graph.unlink()
    assert not offline_skill_install
    args = ["--run", directory]
    assert "hooks" not in json.loads(call("run", "next", *args))
    requested = json.loads(call("run", "request", "duan", "--stage", "fundamentals", *args))
    assert requested == {"role": "fundamentals.duan"}
    submit(directory, "fundamentals", "A voluntary recall reduced annual profits.")
    step = json.loads(call("run", "next", *args))
    assert step["roles"] == ["fundamentals.duan", "memory"]
    assert set(step["hooks"]) == {"fundamentals.duan"}
    assert step["hooks"]["fundamentals.duan"]["skill"] == "culture-judger"
    assert "voluntary recall" in call("run", "prompt", "fundamentals.duan", *args)
    submit(directory, "fundamentals.duan", "The filing describes the repair decision.")
    assert "repair decision" in call("run", "prompt", "fundamentals", *args)
    drive(directory)
    result = json.loads(call("run", "finish", *args))
    complete = Path(result["complete_report"])
    assert "Analyst stage skills: fundamentals.duan" in complete.read_text()
    assert "fundamentals.duan" in complete.with_suffix(".html").read_text()
    assert all("li-lu" not in names for names in offline_skill_install)


def test_unavailable_skill_does_not_hide_other_ready_roles(tmp_path, capsys, monkeypatch):
    graph = tmp_path / "graph.toml"
    graph.write_text('[stages.fundamentals]\nenable = ["duan"]\n')
    directory = run.init_run(
        ticker="NVDA", trade_date=TRADE_DATE, analysts="news,fundamentals", skill_graph=graph
    )
    submit(directory, "fundamentals")

    def unavailable(*args):
        raise published_skills.SkillInstallError("upstream unavailable")

    monkeypatch.setattr(published_skills, "ensure_skills", unavailable)
    assert cli.main(["run", "next", "--run", str(directory)]) == 0
    ready = json.loads(capsys.readouterr().out)
    assert set(ready["roles"]) == {"news", "memory", "fundamentals.duan"}
    assert ready["hooks"]["fundamentals.duan"]["error"] == "upstream unavailable"


def test_redispatch_of_an_active_node_does_not_start_another_runtime(
    tmp_path, offline_skill_install
):
    graph = tmp_path / "graph.toml"
    graph.write_text('[stages.news]\nenable = ["duan"]\n')
    directory = run.init_run(
        ticker="NVDA", trade_date=TRADE_DATE, analysts="news", skill_graph=graph
    )
    submit(directory, "news")
    with (
        locked(directory / "drafts/news.duan.invocation"),
        pytest.raises(run.RunError, match="already running"),
    ):
        skill_hooks.invoke(directory, "news.duan", "claude")
    assert not offline_skill_install
    assert "news.duan" in run.next_phase(run.load_state(directory))[1]
