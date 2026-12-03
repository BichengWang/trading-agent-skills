import stat
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import pytest

from ta_skills import published_skills, skill_graph

COMMIT = "abc01234" * 5


def test_configured_github_package_is_lazy_pinned_and_verified_offline(tmp_path, monkeypatch):
    monkeypatch.setenv("TA_SKILLS_DIR", str(tmp_path / "installed"))
    config = tmp_path / "graph.toml"
    config.write_text(
        f'[skills.r1]\nrepo="owner/catalog"\nrevision="{COMMIT}"\npath="packs/curve"\n'
        'resources=["evidence/units.md"]\ndescription="Inspect curve conventions."\n'
        '[stages.market]\nallow=["r1"]\n'
    )
    archive = BytesIO()
    header = "---\nname: yield-curve\ndescription: Measure curve shape.\n---\nOriginal text.\n"
    with ZipFile(archive, "w") as z:
        for path, contents in {
            "packs/curve/SKILL.md": header,
            "packs/curve/references/basis.md": "Package reference",
            "evidence/units.md": "Shared units",
            "LICENSE": "Project license",
            "other/skip.md": "Unselected",
        }.items():
            z.writestr("catalog-archive/" + path, contents)

    class Response:
        content = archive.getvalue()

        def raise_for_status(self):
            pass

    calls = []

    def get(url, *, timeout):
        calls.append(url)
        return Response()

    monkeypatch.setattr(published_skills.requests, "get", get)
    graph = skill_graph.load_graph(config)
    assert graph["skills"]["r1"]["description"] == "Inspect curve conventions." and not calls
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda _: skill_graph.resolve_skill(graph, "r1"), range(2))
    assert first == second and first["skill"] == "yield-curve" and first["revision"] == COMMIT
    assert calls == [f"https://codeload.github.com/owner/catalog/zip/{COMMIT}"]
    entry = Path(first["path"])
    source = entry.parents[2]
    assert entry.read_text() == header
    assert (source / "evidence/units.md").read_text() == "Shared units"
    assert not (source / "other/skip.md").exists()
    assert not (tmp_path / "installed" / "yield-curve").exists()

    # Same Git commit, different dependency set: no accidental reuse of the first tree.
    graph["skills"]["r1"]["resources"].clear()
    changed = Path(skill_graph.resolve_skill(graph, "r1")["path"])
    assert changed != entry and not (changed.parents[2] / "evidence/units.md").exists()
    assert len(calls) == 2
    monkeypatch.setattr(published_skills.requests, "get", lambda *_a, **_k: pytest.fail("network"))
    graph["skills"]["r1"]["resources"].append("evidence/units.md")
    assert skill_graph.resolve_skill(graph, "r1") == first
    (source / "evidence/units.md").write_text("modified")
    with pytest.raises(published_skills.SkillInstallError, match="checksum mismatch"):
        skill_graph.resolve_skill(graph, "r1")


@pytest.mark.parametrize(
    "repo,revision,path,resources",
    [
        ("../catalog", COMMIT, "skill", []),
        ("owner/catalog", "main", "skill", []),
        ("owner/catalog", COMMIT, "../skill", []),
        ("owner/catalog", COMMIT, "/skill", []),
        ("owner/catalog", COMMIT, "skill", ["../data"]),
        ("owner/catalog", COMMIT, "skill", ["C:/data"]),
    ],
)
def test_invalid_github_source_is_rejected_before_installing(repo, revision, path, resources):
    with pytest.raises(published_skills.SkillInstallError):
        published_skills.github_source(repo, revision, path, resources)


def test_root_package_and_missing_shared_resource(tmp_path, monkeypatch):
    monkeypatch.setenv("TA_SKILLS_DIR", str(tmp_path))
    spec = published_skills.github_source("owner/root", COMMIT, ".", ["docs/missing.md"])
    monkeypatch.setattr(published_skills, "_download", lambda _: ({"SKILL.md": b"Native"}, set()))
    with pytest.raises(published_skills.SkillInstallError, match="missing resource"):
        published_skills.ensure_github_skill(spec)
    root = published_skills.github_source("owner/root", COMMIT, ".")
    entry = published_skills.ensure_github_skill(root)
    assert entry.read_bytes() == b"Native"


def _mock_linked_archive(monkeypatch, members):
    archive = BytesIO()
    with ZipFile(archive, "w") as z:
        for name, (mode, contents) in members.items():
            entry = ZipInfo("catalog-archive/" + name)
            entry.create_system = 3
            entry.external_attr = mode << 16
            z.writestr(entry, contents)
    response = published_skills.requests.Response()
    response.status_code = 200
    response._content = archive.getvalue()
    monkeypatch.setattr(published_skills.requests, "get", lambda *_a, **_kw: response)


def test_linked_skill_directory_entry_and_shared_assets(tmp_path, monkeypatch):
    monkeypatch.setenv("TA_SKILLS_DIR", str(tmp_path))
    regular = stat.S_IFREG | 0o644
    link = stat.S_IFLNK | 0o777
    _mock_linked_archive(
        monkeypatch,
        {
            "packs/curve": (link, "../packages/curve"),
            "packages/curve/SKILL.md": (link, "../../shared/entry.md"),
            "packages/curve/reference": (link, "../../shared/reference"),
            "packages/curve/run": (link, "reference/extract"),
            "shared/entry.md": (regular, "Original method"),
            "shared/reference/extract": (stat.S_IFREG | 0o755, "#!/bin/sh\n"),
            "shared/reference/__pycache__/original.pyc": (regular, b"Published bytecode"),
            "docs/units.md": (link, "../shared/units.md"),
            "shared/units.md": (regular, "Basis points"),
            "other/broken": (link, "/unused"),
        },
    )
    spec = published_skills.github_source("owner/linked", COMMIT, "packs/curve", ["docs/units.md"])
    entry = published_skills.ensure_github_skill(spec)
    assert entry.read_text() == "Original method" and not entry.is_symlink()
    package = entry.parent
    assert (package / "../../docs/units.md").read_text() == "Basis points"
    assert not (package / "../../shared").exists()
    for script in [package / "run", package / "reference/extract"]:
        assert script.read_text() == "#!/bin/sh\n" and script.stat().st_mode & 0o111
    monkeypatch.setattr(published_skills.requests, "get", lambda *_a, **_k: pytest.fail("network"))
    cache = package / "reference/__pycache__"
    (cache / "generated.cpython-311.pyc").write_bytes(b"generated")
    assert published_skills.ensure_github_skill(spec) == entry
    (package / "run").chmod(0o644)
    with pytest.raises(published_skills.SkillInstallError, match="checksum mismatch"):
        published_skills.ensure_github_skill(spec)
    (package / "run").chmod(0o755)
    (cache / "original.pyc").unlink()
    with pytest.raises(published_skills.SkillInstallError, match="checksum mismatch"):
        published_skills.ensure_github_skill(spec)


@pytest.mark.parametrize(
    "target,match",
    [
        ("/outside", "invalid archive symlink"),
        ("../../outside", "escapes the repository"),
        ("missing", "missing archive symlink"),
        ("SKILL.md", "symlink cycle"),
        (".", "directory cycle"),
    ],
)
def test_invalid_selected_archive_link_fails_atomically(tmp_path, monkeypatch, target, match):
    monkeypatch.setenv("TA_SKILLS_DIR", str(tmp_path))
    _mock_linked_archive(monkeypatch, {"pack/SKILL.md": (stat.S_IFLNK | 0o777, target)})
    spec = published_skills.github_source("owner/linked", COMMIT, "pack")
    with pytest.raises(published_skills.SkillInstallError, match=match):
        published_skills.ensure_github_skill(spec)
    assert not list(tmp_path.rglob("sha256"))
