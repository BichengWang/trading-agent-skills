"""Local graph packages may pin files or directories shared with sibling skills."""

import hashlib
import json
from pathlib import Path

import pytest

from ta_skills import skill_graph


def config(tmp_path, resources):
    upstream = tmp_path / "upstream"
    package = upstream / "skills" / "review"
    package.mkdir(parents=True)
    entry = package / "SKILL.md"
    entry.write_text(
        "---\nname: review\ndescription: Review evidence.\n---\nSee ../../docs/shared.md."
    )
    checkout = tmp_path / "caller"
    checkout.mkdir()
    (checkout / "installed-review").symlink_to(package, target_is_directory=True)
    path = checkout / "graph.toml"
    path.write_text(
        '[skills.custom]\npath = "installed-review/SKILL.md"\n'
        f'resources = {json.dumps(resources)}\n[stages.market]\nenable = ["custom"]\n'
    )
    shared = upstream / "docs" / "shared.md"
    shared.parent.mkdir()
    shared.write_text("Text from an external reference.")
    return path, shared


def test_external_resources_follow_real_package_and_pin_only_declared_sources(tmp_path):
    names = ["../../docs/shared.md", "../../tables"]
    path, shared = config(tmp_path, [*names, *names])
    nested = shared.parent.parent / "tables" / "2025" / "facts.csv"
    nested.parent.mkdir(parents=True)
    nested.write_text("period,fcf\n2025,120\n")
    graph = json.loads(json.dumps(skill_graph.load_graph(path)))
    ref = graph["skills"]["custom"]
    assert ref["resources"] == names
    assert shared.read_text() not in json.dumps(graph)
    assert nested.name not in json.dumps(graph)
    path.unlink()
    (shared.parent / "unrelated.md").write_text("Other research.")
    expected = shared.parent.parent / "skills" / "review" / "SKILL.md"
    assert skill_graph.resolve_skill(graph, "custom")["path"] == str(expected.resolve())
    nested.write_text("period,fcf\n2025,110\n")
    with pytest.raises(skill_graph.SkillGraphError, match="changed since run initialization"):
        skill_graph.resolve_skill(graph, "custom")
    nested.write_text("period,fcf\n2025,120\n")
    shared.write_text("Revised external reference.")
    with pytest.raises(skill_graph.SkillGraphError, match="changed since run initialization"):
        skill_graph.resolve_skill(graph, "custom")
    shared.unlink()
    with pytest.raises(skill_graph.SkillGraphError, match="shared.md"):
        skill_graph.resolve_skill(graph, "custom")


def test_missing_dependency_fails_at_graph_load(tmp_path):
    path, _shared = config(tmp_path, ["../../docs/absent.md"])
    with pytest.raises(skill_graph.SkillGraphError, match="absent.md"):
        skill_graph.load_graph(path)


@pytest.mark.parametrize("resources", ["../../docs/shared.md", [42], [""], ["/tmp/table"]])
def test_local_resources_require_relative_path_list(tmp_path, resources):
    path, _shared = config(tmp_path, resources)
    with pytest.raises(skill_graph.SkillGraphError, match="list of paths relative"):
        skill_graph.load_graph(path)


def test_older_local_revision_without_resources_still_resolves(tmp_path):
    path, _shared = config(tmp_path, [])
    graph = skill_graph.load_graph(path)
    ref = graph["skills"]["custom"]
    ref.pop("resources")
    old_revision = hashlib.sha256(
        b"SKILL.md\0" + hashlib.sha256(Path(ref["path"]).read_bytes()).digest()
    ).hexdigest()
    assert skill_graph.resolve_skill(graph, "custom")["revision"] == old_revision
