from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import BytesIO
from zipfile import ZipFile

import pytest

from ta_skills import published_skills as published


@pytest.fixture()
def upstream(monkeypatch):
    calls = []
    archives = {}
    for lens, spec in published.PUBLISHED_SKILLS.items():
        files = {
            "LICENSE": b"original license\n",
            f"{spec.path}/SKILL.md": f"---\nname: {spec.name}\n---\n".encode(),
            f"{spec.path}/invest.md": b"See ../../docs/reading-list.md\n",
            **dict.fromkeys(spec.resources, b"original reading list\n"),
        }
        spec = replace(spec, checksum=published._checksum(files))
        monkeypatch.setitem(published.PUBLISHED_SKILLS, lens, spec)
        archive = BytesIO()
        with ZipFile(archive, "w") as zipped:
            for name, data in {**files, "other-package/SKILL.md": b"unselected"}.items():
                zipped.writestr("archive-root/" + name, data)
        archives[spec.revision] = archive.getvalue()

    def get(url, *, timeout):
        revision = url.rsplit("/", 1)[1]
        calls.append(revision)
        response = published.requests.Response()
        response.status_code = 200
        response._content = archives[revision]
        return response

    monkeypatch.setattr(published.requests, "get", get)
    return calls, archives


def test_preserves_upstream_files_and_relative_dependencies(tmp_path, upstream, monkeypatch):
    calls, archives = upstream
    monkeypatch.setenv("TA_SKILLS_DIR", str(tmp_path))
    spec = published.PUBLISHED_SKILLS["li-lu"]
    published.ensure_skills(["li-lu", "li-lu"])
    entry = published.skill_path("li-lu")
    package = tmp_path / spec.name
    assert package.is_symlink()
    assert entry == (package / "SKILL.md").resolve()
    assert entry.read_bytes() == b"---\nname: li-lu-value\n---\n"
    assert (package / "invest.md").read_text() == "See ../../docs/reading-list.md\n"
    assert (package / "../../docs/reading-list.md").read_bytes() == b"original reading list\n"
    assert (entry.parent / "../../LICENSE").read_text() == "original license\n"
    assert not (entry.parent / "../../other-package").exists()
    assert not (tmp_path / "culture-judger").exists()
    # An offline repeat can also restore a missing discovery link from the verified snapshot.
    archives.clear()
    package.unlink()
    published.ensure_skills(["li-lu"])
    assert package.is_dir()
    assert calls == [spec.revision]


def test_concurrent_install_fetches_once_and_detects_changed_bytes(tmp_path, upstream):
    calls, _ = upstream

    def install(_):
        published.ensure_skills(["duan"], destination=tmp_path)

    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(install, range(8)))
    assert calls == [published.PUBLISHED_SKILLS["duan"].revision]
    published.skill_path("duan", destination=tmp_path).write_text("locally changed")
    with pytest.raises(published.SkillInstallError, match="checksum mismatch"):
        install(None)


def test_pin_update_retains_old_revision_for_existing_runs(tmp_path, upstream, monkeypatch):
    calls, archives = upstream
    published.ensure_skills(["duan"], destination=tmp_path)
    old_entry = published.skill_path("duan", destination=tmp_path)
    old_spec = published.PUBLISHED_SKILLS["duan"]
    new_spec = replace(old_spec, revision="a" * 40)
    monkeypatch.setitem(published.PUBLISHED_SKILLS, "duan", new_spec)
    archives[new_spec.revision] = archives[old_spec.revision]

    published.ensure_skills(["duan"], destination=tmp_path)
    new_entry = published.skill_path("duan", destination=tmp_path)
    assert old_entry != new_entry
    assert old_entry.read_bytes() == new_entry.read_bytes()
    assert calls == [old_spec.revision, new_spec.revision]
    # A process still using the old registry binds the old snapshot even after the link moves.
    monkeypatch.setitem(published.PUBLISHED_SKILLS, "duan", old_spec)
    assert published.skill_path("duan", destination=tmp_path) == old_entry
    assert (tmp_path / new_spec.name / "SKILL.md").resolve() == new_entry


@pytest.mark.parametrize("collision", ["file", "directory", "symlink"])
def test_preserves_foreign_names(tmp_path, upstream, collision):
    incoming = tmp_path / "culture-judger"
    if collision == "file":
        incoming.write_text("user's skill")
    elif collision == "directory":
        incoming.mkdir()
    else:
        incoming.symlink_to("elsewhere")
    with pytest.raises(published.SkillInstallError, match="already uses"):
        published.ensure_skills(["duan"], destination=tmp_path)
    assert incoming.exists() or incoming.is_symlink()
    assert upstream[0] == []


def test_failed_download_leaves_no_partial_discovery_links(tmp_path, upstream):
    _, archives = upstream
    archives[published.PUBLISHED_SKILLS["duan"].revision] = b"interrupted download"
    with pytest.raises(published.SkillInstallError, match="cannot install published skills"):
        published.ensure_skills(["buffett", "duan"], destination=tmp_path)
    assert not (tmp_path / "buffett-investment-framework").exists()
    assert not (tmp_path / "culture-judger").exists()
    assert not any(tmp_path.glob(".published/tmp*"))
    with pytest.raises(published.SkillInstallError, match="unknown published skill"):
        published.ensure_skills(["unregistered"], destination=tmp_path)
