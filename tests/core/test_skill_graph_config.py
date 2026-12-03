import json
import subprocess
from pathlib import Path

import pytest

from ta_skills import cli, published_skills, run, skill_graph, skill_hooks

from .helpers import new_run, submit


def test_installed_package_survives_graph_file_removal_and_detects_resource_changes(tmp_path):
    package = tmp_path / "plugins" / "issuer-notes"
    package.mkdir(parents=True)
    entry = package / "SKILL.md"
    entry.write_text(
        "---\nname: 'issuer-notes' # published selector\ndescription: >-\n"
        "  对比同一交易日的成交量\n  与历史基线。\n---\n"
        "Use references/data.md.\n"
    )
    refs = tmp_path / "refs"
    refs.mkdir()
    (package / "references").symlink_to(refs, target_is_directory=True)
    data = refs / "data.md"
    data.write_text("Original data")
    path = tmp_path / "graph.toml"
    path.write_text(
        '[skills.notes]\npath="plugins/issuer-notes/SKILL.md"\n'
        '[stages.technical]\nenable=["notes"]\nallow=["notes","duan"]\n'
        '[stages.news]\nenable=["notes"]\n'
    )
    graph = json.loads(json.dumps(skill_graph.load_graph(path)))
    path.unlink()
    assert graph["stages"] == {
        "market": {"enable": ["notes"], "allow": ["notes", "duan"]},
        "news": {"enable": ["notes"], "allow": []},
    }
    hook = skill_graph.resolve_skill(graph, "notes")
    assert hook["skill"] == "issuer-notes" and hook["path"] == str(entry.resolve())
    assert hook["repository"] is None and hook["revision"] == graph["skills"]["notes"]["revision"]
    assert graph["skills"]["notes"]["description"] == "对比同一交易日的成交量 与历史基线。"
    data.write_text("Revised data")
    with pytest.raises(skill_graph.SkillGraphError, match="changed since run initialization"):
        skill_graph.resolve_skill(graph, "notes")


def test_graph_pins_builtin_before_invocation(tmp_path, monkeypatch):
    installed = []
    monkeypatch.setattr(published_skills, "ensure_skills", installed.extend)
    path = tmp_path / "graph.toml"
    path.write_text('[stages.fundamentals]\nenable=["buffett"]\n')
    graph = skill_graph.load_graph(path)
    assert not installed
    assert "owner earnings" in graph["skills"]["buffett"]["description"]
    hook = skill_graph.resolve_skill(graph, "buffett")
    assert installed == ["buffett"]
    assert hook["revision"] == published_skills.PUBLISHED_SKILLS["buffett"].revision
    graph["skills"]["buffett"]["revision"] = "0" * 40
    with pytest.raises(skill_graph.SkillGraphError, match="changed revision"):
        skill_graph.resolve_skill(graph, "buffett")
    assert installed == ["buffett"]


@pytest.mark.parametrize(
    "text, error",
    [
        ('[stages.technical]\nenable=["unknown"]', "unknown skill"),
        ('[stages.technical]\nenable="duan"', "list of skill aliases"),
        ('[stages.technical]\nenabled=["duan"]', "unknown keys"),
        ("[stages.market]\n[stages.technical]", "repeated analyst stage"),
        ("[stages.other]", "unknown or repeated analyst stage"),
        ("[skills.buffett]", "reserved skill alias"),
        ('[skills.local]\npath="missing/SKILL.md"', "cannot read installed skill"),
        ('[skills."../../bad"]\npath="x"', "invalid or reserved skill alias"),
    ],
)
def test_invalid_graph_is_rejected(tmp_path, text, error):
    path = tmp_path / "graph.toml"
    path.write_text(text)
    with pytest.raises(skill_graph.SkillGraphError, match=error):
        skill_graph.load_graph(path)


@pytest.mark.parametrize(
    "header,error",
    [
        ("name: [unfinished", "invalid YAML frontmatter"),
        ("name: my-skill\ndescription: {a: b}", "expected a skill description"),
        ("name: ../package\ndescription: A purpose", "invalid skill name"),
    ],
)
def test_invalid_installed_skill_metadata(tmp_path, header, error):
    entry = tmp_path / "pkg" / "SKILL.md"
    entry.parent.mkdir()
    entry.write_text(f"---\n{header}\n---\nBody\n")
    path = tmp_path / "graph.toml"
    path.write_text('[skills.r1]\npath = "pkg/SKILL.md"\n')
    with pytest.raises(skill_graph.SkillGraphError, match=error):
        skill_graph.load_graph(path)


def test_node_invokes_the_installed_name_for_an_opaque_alias(tmp_path, monkeypatch, capsys):
    package = tmp_path / "user skill"
    package.mkdir()
    entry = package / "SKILL.md"
    entry.write_text(
        "---\nname: news-verifier\ndescription: Trace a market headline to a disclosure.\n---\n"
        "Include the original headline and publication date in the answer.\n"
    )
    path = tmp_path / "use.toml"
    path.write_text('[skills.r1]\npath = "user skill/SKILL.md"\n[stages.news]\nallow = ["r1"]\n')
    directory = new_run(analysts="news", skill_graph=path)
    assert "Trace a market headline to a disclosure." in run.prompt_for(directory, "news")
    run.request_stage_skill(directory, "news", "r1")
    submit(directory, "news", "A new filing prompted a management update.")
    native = b"# Filing review\n\nFirst publication was the dated amendment.\n"

    def execute(cmd, *, input, capture_output):
        assert cmd[:2] == ["codex", "exec"] and capture_output
        workspace = Path(cmd[cmd.index("--cd") + 1])
        visible_entry = workspace / ".agents" / "skills" / "news-verifier" / "SKILL.md"
        assert visible_entry.resolve() == entry.resolve()
        assert f"[$news-verifier]({entry.resolve()})".encode() in input
        assert b"A new filing prompted a management update." in input
        Path(cmd[cmd.index("--output-last-message") + 1]).write_bytes(native)
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(skill_hooks.subprocess, "run", execute)
    assert (
        cli.main(["run", "invoke", "news.r1", "--runtime", "codex", "--run", str(directory)]) == 0
    )
    assert json.loads(capsys.readouterr().out)["accepted"]
    assert (directory / "outputs/news.r1.md").read_bytes() == native
    assert native.decode() in run.prompt_for(directory, "news")
