"""Invoke an installed skill with the host runtime and collect its native Markdown output."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from ta_skills import published_skills, run


def _omp_selector(entry: Path, config: Path) -> str:
    """Resolve omp's possibly namespaced command to this verified entry point."""
    config.write_text(
        json.dumps(
            {
                "skills": {
                    "customDirectories": [str(entry.parent.parent)],
                    "enableSkillCommands": True,
                }
            }
        ),
        encoding="utf-8",
    )
    # The list subcommand accepts overlays through PI_CONFIG_FILES. Print mode
    # receives the same final overlay through --config.
    inherited = os.environ.get("PI_CONFIG_FILES")
    overlays = f"{inherited}{os.pathsep}{config}" if inherited else str(config)
    try:
        listed = subprocess.run(
            ["omp", "skill", "list", "--json"],
            env={**os.environ, "PI_CONFIG_FILES": overlays},
            capture_output=True,
            check=True,
        )
    except FileNotFoundError as exc:
        raise run.RunError("runtime CLI not found: omp") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr[-1800:].decode("utf-8", errors="replace").strip()
        raise run.RunError(f"omp skill discovery failed ({exc.returncode}): {detail}") from exc
    try:
        for skill in json.loads(listed.stdout)["skills"]:
            if Path(skill["filePath"]).resolve() == entry:
                return skill["name"]
    except (KeyError, TypeError, ValueError) as exc:
        raise run.RunError("omp returned an invalid skill list") from exc
    raise run.RunError(f"omp did not discover the installed skill at {entry}")


def invoke(run_dir, role: str, runtime: str) -> dict:
    spec = published_skills.PUBLISHED_SKILLS[role]
    # Checks eligibility and resolves the pinned package before starting a model.
    packet = run.prompt_for(run_dir, role)
    model = run.load_state(run_dir)["run"].get("quick_model")
    model_args = ["--model", model] if model and model != "unspecified" else []
    with TemporaryDirectory(dir=Path(run_dir) / "drafts", prefix=f"{role}-") as temp:
        answer = Path(temp) / "answer.md"
        if runtime == "codex":
            # Exact-path mentions select discovered skills. Register the pinned folder
            # in this invocation's workspace even when TA_SKILLS_DIR is elsewhere.
            workspace = Path(temp).resolve()
            skill = published_skills.skill_path(role)
            catalog = workspace / ".agents" / "skills"
            catalog.mkdir(parents=True)
            (catalog / spec.name).symlink_to(skill.parent, target_is_directory=True)
            cmd = [
                "codex",
                "exec",
                "--cd",
                str(workspace),
                "--skip-git-repo-check",
                "--ephemeral",
                "--sandbox",
                "read-only",
                *model_args,
                "--output-last-message",
                str(answer.resolve()),
                "-",
            ]
            packet = f"[${spec.name}]({skill})\n\n{packet}"
        elif runtime == "claude":
            # A bare /name can resolve to a personal skill ahead of this project's copy.
            # The plugin directory name supplies a private, revision-specific namespace.
            plugin = Path(temp) / f"published-{role}-{spec.revision[:12]}"
            (plugin / "skills").mkdir(parents=True)
            (plugin / "skills" / spec.name).symlink_to(
                published_skills.skill_path(role).parent, target_is_directory=True
            )
            cmd = [
                "claude",
                "-p",
                "--plugin-dir",
                str(plugin.resolve()),
                "--strict-mcp-config",
                "--no-session-persistence",
                "--permission-mode",
                "dontAsk",
                "--tools",
                "Read,Glob,Grep,Skill",
                "--allowedTools",
                "Read,Glob,Grep,Skill",
                *model_args,
            ]
            packet = f"/{plugin.name}:{spec.name} {packet}"
        elif runtime == "omp":
            config = Path(temp).resolve() / "omp-config.yml"
            selector = _omp_selector(published_skills.skill_path(role), config)
            cmd = [
                "omp",
                "-p",
                "--no-session",
                "--config",
                str(config),
                "--skills",
                selector,
                "--no-tools",
                "--tools",
                "read",
                *model_args,
                f"/skill:{selector}",
            ]
        else:
            raise run.RunError(f"unknown runtime: {runtime}")
        try:
            result = subprocess.run(cmd, input=packet.encode("utf-8"), capture_output=True)
        except FileNotFoundError as exc:
            raise run.RunError(f"runtime CLI not found: {runtime}") from exc
        if result.returncode:
            detail = (result.stderr.strip() or result.stdout.strip())[-1800:].decode(
                "utf-8", errors="replace"
            )
            raise run.RunError(
                f"{runtime} failed invoking {spec.name} ({result.returncode}): {detail}"
            )
        if runtime != "codex":
            answer.write_bytes(result.stdout)
        if not answer.is_file():
            raise run.RunError(f"{runtime} returned no answer for {spec.name}")
        return run.submit_role(run_dir, role, answer)
