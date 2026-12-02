"""Exercise the native selectors and submission boundary without starting a model."""

import json
import subprocess
from pathlib import Path

import pytest

from ta_skills import cli, published_skills, run, skill_hooks

from .helpers import TRADE_DATE, new_run, submit

pytestmark = pytest.mark.usefixtures("offline_skill_install")


def ready_for(role, **options):
    directory = new_run(analysts=["fundamentals"], value_lenses=role, **options)
    submit(directory, "fundamentals")
    submit(directory, "memory")
    return directory


def omp_discovery(cmd, role):
    skill = published_skills.PUBLISHED_SKILLS[role]
    listing = {"skills": [{"name": skill.name, "filePath": str(published_skills.skill_path(role))}]}
    return subprocess.CompletedProcess(cmd, 0, json.dumps(listing).encode(), b"")


def test_install_and_next_expose_the_same_pinned_hook(capsys, offline_skill_install):
    assert cli.main(["skills", "install", "--value-lenses", "duan"]) == 0
    installed = json.loads(capsys.readouterr().out)
    assert offline_skill_install == [("duan",)]
    assert set(installed) == {"duan"}
    spec = published_skills.PUBLISHED_SKILLS["duan"]
    assert installed["duan"] == {
        "skill": spec.name,
        "path": str(published_skills.skill_path("duan")),
        "repository": spec.repo,
        "revision": spec.revision,
        "source_path": spec.path,
    }
    directory = ready_for("duan")
    assert cli.main(["run", "next", "--run", str(directory)]) == 0
    assert json.loads(capsys.readouterr().out)["hooks"] == installed


@pytest.mark.parametrize("runtime", ["claude", "codex", "omp"])
def test_invoke_passes_the_packet_and_saves_only_the_native_answer(runtime, monkeypatch, capsys):
    directory = ready_for("li-lu", quick_model="selected-model")
    native = b"\r\n# Native finding\r\n\r\n| A | B |\r\n|---|---|\r\n| 1 | 2 |\r\n"
    name = published_skills.PUBLISHED_SKILLS["li-lu"].name

    def execute(cmd, *, input=None, capture_output, **options):
        if cmd == ["omp", "skill", "list", "--json"]:
            return omp_discovery(cmd, "li-lu")
        assert capture_output and cmd[0] == runtime
        assert cmd[cmd.index("--model") + 1] == "selected-model"
        packet = input.decode()
        assert TRADE_DATE in packet and "Fundamentals body." in packet
        if runtime == "codex":
            assert cmd[-1] == "-"
            workspace = Path(cmd[cmd.index("--cd") + 1])
            installed = workspace / ".agents" / "skills" / name / "SKILL.md"
            assert installed.resolve() == published_skills.skill_path("li-lu")
            assert packet.startswith(f"[${name}]({published_skills.skill_path('li-lu')})\n\n")
            Path(cmd[cmd.index("--output-last-message") + 1]).write_bytes(native)
            return subprocess.CompletedProcess(cmd, 0, b"runtime progress", b"")
        if runtime == "claude":
            plugin = Path(cmd[cmd.index("--plugin-dir") + 1])
            assert (plugin / "skills" / name).resolve() == published_skills.skill_path(
                "li-lu"
            ).parent
            assert "-p" in cmd and packet.startswith(f"/{plugin.name}:{name} ")
        if runtime == "omp":
            assert cmd[cmd.index("--skills") + 1] == name and cmd[-1] == f"/skill:{name}"
        return subprocess.CompletedProcess(cmd, 0, native, b"runtime progress")

    monkeypatch.setattr(skill_hooks.subprocess, "run", execute)
    assert cli.main(["run", "invoke", "li-lu", "--runtime", runtime, "--run", str(directory)]) == 0
    assert json.loads(capsys.readouterr().out)["roles"] == ["bull"]
    assert (directory / "outputs/li-lu.md").read_bytes() == native


@pytest.mark.parametrize(
    "runtime,exit_code,stdout,message",
    [
        ("omp", 7, b"partial text", "provider unavailable"),
        ("claude", 0, b"\n", "empty submission"),
        ("codex", 0, b"startup banner", "no answer"),
    ],
)
def test_failed_invoke_leaves_the_role_pending(runtime, exit_code, stdout, message, monkeypatch):
    directory = ready_for("buffett")

    def execute(cmd, **kwargs):
        if cmd == ["omp", "skill", "list", "--json"]:
            return omp_discovery(cmd, "buffett")
        assert "--model" not in cmd
        return subprocess.CompletedProcess(cmd, exit_code, stdout, b"provider unavailable")

    monkeypatch.setattr(skill_hooks.subprocess, "run", execute)
    with pytest.raises(run.RunError, match=message):
        skill_hooks.invoke(directory, "buffett", runtime)
    assert run.next_phase(run.load_state(directory)) == ("value_review", ["buffett"])
    assert not (directory / "outputs/buffett.md").exists()


def test_primary_run_never_starts_a_published_runtime(monkeypatch):
    directory = new_run(analysts=["fundamentals"])
    submit(directory, "fundamentals")
    submit(directory, "memory")
    monkeypatch.setattr(skill_hooks.subprocess, "run", lambda *a, **kw: pytest.fail("started"))
    with pytest.raises(run.RunError):
        skill_hooks.invoke(directory, "duan", "claude")
