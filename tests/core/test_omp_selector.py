import json
import os
import subprocess

import pytest

from ta_skills import run, skill_hooks


@pytest.mark.parametrize("present", [True, False])
def test_omp_resolves_the_verified_file_when_a_different_skill_has_the_bare_name(
    tmp_path, monkeypatch, present
):
    entry = tmp_path / "pinned" / "li-lu-value" / "SKILL.md"
    overlay = tmp_path / "omp-config.yml"
    other = tmp_path / "user" / "li-lu-value" / "SKILL.md"
    monkeypatch.setenv("PI_CONFIG_FILES", "/other/config.yml")

    def list_skills(cmd, *, env, capture_output, check):
        assert cmd == ["omp", "skill", "list", "--json"] and capture_output and check
        assert env["PI_CONFIG_FILES"].split(os.pathsep) == ["/other/config.yml", str(overlay)]
        assert json.loads(overlay.read_text())["skills"] == {
            "customDirectories": [str(entry.parent.parent)],
            "enableSkillCommands": True,
        }
        skills = [{"name": "li-lu-value", "filePath": str(other)}]
        if present:
            skills.append({"name": "claude/li-lu-value", "filePath": str(entry)})
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"skills": skills}).encode(), b"")

    monkeypatch.setattr(skill_hooks.subprocess, "run", list_skills)
    if present:
        assert skill_hooks._omp_selector(entry, overlay) == "claude/li-lu-value"
    else:
        with pytest.raises(run.RunError, match="did not discover the installed skill"):
            skill_hooks._omp_selector(entry, overlay)
