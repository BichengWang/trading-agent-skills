"""Install selected upstream skills at immutable GitHub revisions."""

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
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
    checksum: str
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
    ),
    "duan": PublishedSkill(
        "kangarooking/duan-yongping-skill",
        "4498bed1e6e161a00de3c2adf37f42901d0da50c",
        "business-logic/culture-judger",
        "0dc32aa6633d2b05c9ec2294d9ca4d0b3ab0975806edb26575a8a2c178b07123",
    ),
    "li-lu": PublishedSkill(
        "questflowai/investorskills",
        "2844d7809a73c01e769c8c1c7ae8189788db4d9e",
        "skills/li-lu-value",
        "64465d41f1352885a3a88ca69032e55e1e8bb185b0e4e8f6bee6f3ea38463ddd",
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


def _selected(name: str, spec: PublishedSkill) -> bool:
    return (
        ".." not in Path(name).parts
        and "\\" not in name
        and (name.startswith(spec.path + "/") or name in ("LICENSE", *spec.resources))
    )


def _download(spec: PublishedSkill) -> dict[str, bytes]:
    url = f"https://codeload.github.com/{spec.repo}/zip/{spec.revision}"
    response = requests.get(url, timeout=30)
    response.raise_for_status()
    with ZipFile(BytesIO(response.content)) as archive:
        files = {}
        for entry in archive.infolist():
            _, _, name = entry.filename.partition("/")
            if not entry.is_dir() and _selected(name, spec):
                files[name] = archive.read(entry)
    return files


def _prepare(spec: PublishedSkill, snapshot: Path, stage: Path) -> None:
    if snapshot.is_dir():
        # Verify the original file list. Tools run by users can create caches beside source.
        names = (snapshot / ".installed-files").read_text(encoding="utf-8").splitlines()
        files = {name: (snapshot / name).read_bytes() for name in names if _selected(name, spec)}
    else:
        files = _download(spec)
    if _checksum(files) != spec.checksum:
        raise SkillInstallError(
            f"package checksum mismatch for {spec.repo}@{spec.revision} at {snapshot}"
        )
    if snapshot.is_dir():
        return
    staged = stage / spec.name
    for name, data in files.items():
        target = staged / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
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
