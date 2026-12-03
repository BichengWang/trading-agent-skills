"""Install selected upstream skills at immutable GitHub revisions."""

import hashlib
import json
import re
import stat
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

import requests

from ta_skills.data.files import locked
from ta_skills.prompts import skills_dir


class SkillInstallError(ValueError):
    """A published skill could not be installed at its registered revision."""


@dataclass(frozen=True)
class PublishedSkill:
    repo: str
    revision: str
    path: str
    checksum: str | None
    description: str
    resources: tuple[str, ...] = ()

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    @property
    def source_url(self) -> str:
        return f"https://github.com/{self.repo}/blob/{self.revision}/{self.path}/SKILL.md"


PUBLISHED_SKILLS = {
    "buffett": PublishedSkill(
        "finterm-ai/investment-skills",
        "7235d3411601036cc79137fa0aec0d587f2c8e19",
        "skills/buffett-investment-framework",
        "e5586072183657a529e5c444f3624104fd5e21eb6f00469c665030532837b69d",
        "Review financial disclosures, owner earnings, business quality and valuation assumptions.",
    ),
    "duan": PublishedSkill(
        "kangarooking/duan-yongping-skill",
        "4498bed1e6e161a00de3c2adf37f42901d0da50c",
        "business-logic/culture-judger",
        "0dc32aa6633d2b05c9ec2294d9ca4d0b3ab0975806edb26575a8a2c178b07123",
        "Evaluate management integrity, customer orientation and company culture from observed decisions.",
    ),
    "li-lu": PublishedSkill(
        "questflowai/investorskills",
        "2844d7809a73c01e769c8c1c7ae8189788db4d9e",
        "skills/li-lu-value",
        "64465d41f1352885a3a88ca69032e55e1e8bb185b0e4e8f6bee6f3ea38463ddd",
        "Assess the limits of business knowledge, permanent downside and long-term compounding.",
        ("docs/podcast-list.md", "docs/reading-list.md", "docs/youtube-list.md"),
    ),
}


def _spec(lens: str) -> PublishedSkill:
    try:
        return PUBLISHED_SKILLS[lens]
    except KeyError:
        raise SkillInstallError(f"unknown published skill: {lens!r}") from None


def skill_path(lens: str, *, destination: Path | None = None) -> Path:
    """The installed entry file. Its real directory preserves upstream relative references."""
    spec = _spec(lens)
    root = Path(destination or skills_dir()).resolve()
    return root / ".published" / spec.name / spec.revision / spec.path / "SKILL.md"


def _checksum(files: dict[str, bytes]) -> str:
    """Hash sorted repository-relative names and their content digests, independent of zip metadata."""
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    return digest.hexdigest()


def _repo_path(value: str) -> bool:
    return (
        isinstance(value, str)
        and bool(PurePosixPath(value).parts)
        and PurePosixPath(value).as_posix() == value
        and not PurePosixPath(value).is_absolute()
        and not PureWindowsPath(value).drive
        and ".." not in PurePosixPath(value).parts
        and "\\" not in value
        and "\0" not in value
    )


def github_source(repo: str, revision: str, path: str, resources=()) -> PublishedSkill:
    """Validate a graph-defined package before using any values as a URL or local path."""
    if (
        not isinstance(repo, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", repo)
        or repo.split("/")[1] in (".", "..")
    ):
        raise SkillInstallError("repo must be a GitHub owner/repository")
    if not isinstance(revision, str) or not re.fullmatch(r"[a-fA-F0-9]{40}", revision):
        raise SkillInstallError("revision must be a full 40-character Git commit SHA")
    if path != "." and (not _repo_path(path) or PurePosixPath(path).name == "SKILL.md"):
        raise SkillInstallError("path must be a repository-relative skill directory (or .)")
    if not isinstance(resources, (list, tuple)) or not all(_repo_path(p) for p in resources):
        raise SkillInstallError("resources must be a list of repository-relative paths")
    return PublishedSkill(repo, revision.lower(), path, None, "", tuple(sorted(set(resources))))


def _selected(name: str, spec: PublishedSkill) -> bool:
    return _repo_path(name) and (
        spec.path == "."
        or name.startswith(spec.path + "/")
        or name == "LICENSE"
        or any(name == p or name.startswith(p + "/") for p in spec.resources)
    )


def _archive_files(archive: ZipFile, spec: PublishedSkill) -> tuple[dict[str, bytes], set[str]]:
    """Materialize selected Git paths, resolving links exclusively inside the archived tree."""
    entries = {}
    children = defaultdict(set)
    for entry in archive.infolist():
        _, _, name = entry.filename.partition("/")
        if entry.is_dir() or not _repo_path(name):
            continue
        path = PurePosixPath(name)
        entries[path] = entry
        for parent in path.parents:
            children[parent].add(path.name)
            path = parent

    root = PurePosixPath(".")

    def resolve(base, parts, following):
        for part in parts:
            if part == "..":
                if base == root:
                    raise SkillInstallError("archive symlink escapes the repository")
                base = base.parent
                continue
            base /= part
            entry = entries.get(base)
            if entry is None or not stat.S_ISLNK(entry.external_attr >> 16):
                continue
            if base in following:
                raise SkillInstallError(f"archive symlink cycle at {base}")
            target = archive.read(entry).decode("utf-8")
            if (
                not target
                or target.startswith("/")
                or "\\" in target
                or "\0" in target
                or PureWindowsPath(target).drive
            ):
                raise SkillInstallError(f"invalid archive symlink target at {base}")
            linked = resolve(base.parent, PurePosixPath(target).parts, following | {base})
            if linked not in entries and linked not in children:
                raise SkillInstallError(f"missing archive symlink target at {base}")
            base = linked
        return base

    files = {}
    executables = set()

    def materialize(source, dest, ancestors):
        if source in ancestors:
            raise SkillInstallError(f"archive symlink directory cycle at {dest}")
        if source in entries:
            if dest.as_posix() not in files:
                member = entries[source]
                files[dest.as_posix()] = archive.read(member)
                if (member.external_attr >> 16) & 0o111:
                    executables.add(dest.as_posix())
            return
        for name in sorted(children.get(source, ())):
            resolved = resolve(source, (name,), set())
            materialize(resolved, dest / name, ancestors | {source})

    for name in (spec.path, *spec.resources, "LICENSE"):
        dest = PurePosixPath(name)
        materialize(resolve(root, dest.parts, set()), dest, set())
    return files, executables


def _download(spec: PublishedSkill) -> tuple[dict[str, bytes], set[str]]:
    url = f"https://codeload.github.com/{spec.repo}/zip/{spec.revision}"
    response = requests.get(url, timeout=30)
    response.raise_for_status()
    with ZipFile(BytesIO(response.content)) as archive:
        return _archive_files(archive, spec)


def _write_files(root: Path, files: dict[str, bytes], executables: set[str]) -> None:
    for name, data in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        if name in executables:
            target.chmod(0o755)


def _verify_github_cache(snapshot: Path) -> None:
    source = snapshot / "source"
    if snapshot.is_symlink() or not source.is_dir() or source.is_symlink():
        raise SkillInstallError(f"invalid cached GitHub package directory: {source}")
    checksum = (snapshot / "sha256").read_text(encoding="ascii").strip()
    # Existing content-only snapshots continue to work offline.
    manifest = None
    if checksum.startswith("v2:"):
        manifest = json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            raise SkillInstallError(f"invalid cached GitHub package manifest: {snapshot}")
        checksum = checksum.removeprefix("v2:")
    files = {}
    executables = set()
    for p in source.rglob("*"):
        if p.is_symlink():
            raise SkillInstallError(f"unexpected link in cached GitHub package: {p}")
        if p.is_file():
            name = p.relative_to(source)
            if (
                manifest is not None
                and name.parent.name == "__pycache__"
                and name.suffix == ".pyc"
                and name.as_posix() not in manifest
            ):
                continue
            files[name.as_posix()] = p.read_bytes()
            if p.stat().st_mode & 0o111:
                executables.add(name.as_posix())
    if _checksum(files) != checksum or (
        manifest is not None and manifest != {p: p in executables for p in files}
    ):
        raise SkillInstallError(f"GitHub skill checksum mismatch at {snapshot}")


def ensure_github_skill(spec: PublishedSkill) -> Path:
    """Cache GitHub's first pinned archive response and verify its digest on later uses."""
    selection = hashlib.sha256(json.dumps([spec.path, spec.resources]).encode()).hexdigest()
    parent = skills_dir().resolve() / ".published" / "github" / spec.repo / spec.revision
    snapshot = parent / selection
    source = snapshot / "source"
    entry = source / spec.path / "SKILL.md"
    try:
        parent.mkdir(parents=True, exist_ok=True)
        with locked(snapshot):
            if snapshot.exists():
                _verify_github_cache(snapshot)
                if not entry.is_file():
                    raise SkillInstallError(f"missing skill entry at {entry}")
                return entry
            files, executables = _download(spec)
            if entry.relative_to(source).as_posix() not in files:
                raise SkillInstallError(
                    f"missing {spec.path}/SKILL.md at {spec.repo}@{spec.revision}"
                )
            for resource in spec.resources:
                if not any(p == resource or p.startswith(resource + "/") for p in files):
                    raise SkillInstallError(
                        f"missing resource {resource} at {spec.repo}@{spec.revision}"
                    )
            with TemporaryDirectory(dir=parent) as tmp:
                stage = Path(tmp) / "package"
                _write_files(stage / "source", files, executables)
                (stage / "sha256").write_text("v2:" + _checksum(files), encoding="ascii")
                manifest = {p: p in executables for p in files}
                (stage / "manifest.json").write_text(json.dumps(manifest, sort_keys=True))
                stage.rename(snapshot)
    except (
        OSError,
        BadZipFile,
        UnicodeError,
        json.JSONDecodeError,
        requests.RequestException,
    ) as exc:
        raise SkillInstallError(f"cannot install {spec.repo}@{spec.revision}: {exc}") from exc
    return entry


def _prepare(spec: PublishedSkill, snapshot: Path, stage: Path) -> None:
    if snapshot.is_dir():
        # Verify the original file list. Tools run by users can create caches beside source.
        names = (snapshot / ".installed-files").read_text(encoding="utf-8").splitlines()
        files = {name: (snapshot / name).read_bytes() for name in names if _selected(name, spec)}
    else:
        files, executables = _download(spec)
    if _checksum(files) != spec.checksum:
        raise SkillInstallError(
            f"package checksum mismatch for {spec.repo}@{spec.revision} at {snapshot}"
        )
    if snapshot.is_dir():
        return
    staged = stage / spec.name
    _write_files(staged, files, executables)
    (staged / ".installed-files").write_text("\n".join(sorted(files)), encoding="utf-8")
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    staged.rename(snapshot)


def ensure_skills(lenses: Iterable[str], *, destination: Path | None = None) -> None:
    """Make selected skills discoverable. A verified local installation works offline."""
    specs = [_spec(lens) for lens in dict.fromkeys(lenses)]
    if not specs:
        return
    root = Path(destination or skills_dir())
    cache = root / ".published"
    try:
        cache.mkdir(parents=True, exist_ok=True)
        with locked(cache / "install"), TemporaryDirectory(dir=cache) as tmp:
            stage = Path(tmp)
            links = []
            for spec in specs:
                link = root / spec.name
                snapshot = cache / spec.name / spec.revision
                relative = (snapshot / spec.path).relative_to(root)
                previous = None
                if link.is_symlink():
                    previous = link.readlink()
                    if previous != relative and (
                        previous.parts[:2] != relative.parts[:2]
                        or previous.parts[3:] != relative.parts[3:]
                        or not re.fullmatch("[0-9a-f]{40}", previous.parts[2])
                    ):
                        raise SkillInstallError(f"another skill already uses {link}")
                elif link.exists():
                    raise SkillInstallError(f"another skill already uses {link}")
                _prepare(spec, snapshot, stage)
                if previous != relative:
                    links.append((link, relative, previous))
            # Publish only after all selected packages are ready.
            for link, relative, previous in links:
                if previous is None:
                    link.symlink_to(relative, target_is_directory=True)
                else:
                    if link.readlink() != previous:
                        raise SkillInstallError(f"skill link changed during install: {link}")
                    staged = stage / link.name
                    staged.symlink_to(relative, target_is_directory=True)
                    staged.replace(link)
    except (OSError, BadZipFile, requests.RequestException) as exc:
        names = ", ".join(spec.name for spec in specs)
        raise SkillInstallError(f"cannot install published skills ({names}): {exc}") from exc
