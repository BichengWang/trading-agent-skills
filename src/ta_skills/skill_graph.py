"""Read stage bindings and verify the installed skill a saved run intends to invoke."""

from __future__ import annotations

import hashlib
import re
import tomllib
from pathlib import Path, PureWindowsPath

import yaml

from ta_skills import published_skills

_STAGES = {"market", "fundamentals", "news", "sentiment"}
_ALIAS = re.compile(r"[a-z0-9][a-z0-9_-]*")
_SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


class SkillGraphError(ValueError):
    """A graph binding or its installed package cannot be resolved."""


def _table(value, keys, location: str) -> dict:
    if not isinstance(value, dict):
        raise SkillGraphError(f"{location} must be a TOML table")
    unknown = value.keys() - keys
    if unknown:
        raise SkillGraphError(f"unknown keys in {location}: {', '.join(sorted(unknown))}")
    return value


def _package_revision(entry: Path, resources: list[str]) -> str:
    """Hash the package and its explicitly declared relative resources in place."""
    digest = hashlib.sha256()
    root = entry.parent

    def visit(path: Path, parents: set[Path]) -> None:
        if path.is_file():
            with path.open("rb") as stream:
                checksum = hashlib.file_digest(stream, "sha256").digest()
            digest.update(path.relative_to(root).as_posix().encode() + b"\0" + checksum)
            return
        if not path.is_dir():
            raise SkillGraphError(f"missing or unreadable skill resource: {path}")
        physical = path.resolve()
        if physical in parents:
            raise SkillGraphError(f"cyclic directory link in skill package: {path}")
        for child in sorted(path.iterdir()):
            if child.name not in (".git", "__pycache__"):
                visit(child, parents | {physical})

    visit(root, set())
    for resource in resources:
        digest.update(b"\0resource\0" + resource.encode() + b"\0")
        visit(root / resource, set())
    return digest.hexdigest()


def _skill_metadata(path: Path) -> dict:
    try:
        entry = path.resolve(strict=True)
        if entry.name != "SKILL.md" or not entry.is_file():
            raise SkillGraphError(f"expected an installed SKILL.md entry file: {path}")
        lines = [line.rstrip() for line in entry.read_text(encoding="utf-8-sig").splitlines()]
        if not lines or lines[0] != "---" or "---" not in lines[1:]:
            raise SkillGraphError(f"missing skill frontmatter: {entry}")
        try:
            header = yaml.safe_load("\n".join(lines[1 : lines.index("---", 1)]))
        except yaml.YAMLError as exc:
            raise SkillGraphError(f"invalid YAML frontmatter in {entry}: {exc}") from exc
        if not isinstance(header, dict):
            raise SkillGraphError(f"expected skill frontmatter fields in {entry}")
        name = header.get("name")
        if not isinstance(name, str) or not _SKILL_NAME.fullmatch(name):
            raise SkillGraphError(f"invalid skill name {name!r} in {entry}")
        purpose = header.get("description")
        if not isinstance(purpose, str) or not purpose.strip():
            raise SkillGraphError(f"expected a skill description in {entry}")
        description = " ".join(purpose.split())
        return {
            "name": name,
            "description": description if len(description) <= 512 else description[:511] + "…",
            "path": str(entry),
        }
    except (OSError, RuntimeError, UnicodeError) as exc:
        raise SkillGraphError(f"cannot read installed skill at {path}: {exc}") from exc


def _local_skill(path: Path, resources: list[str]) -> dict:
    if not isinstance(resources, list) or any(
        not isinstance(name, str)
        or not name.strip()
        or "\0" in name
        or Path(name).is_absolute()
        or PureWindowsPath(name).anchor
        for name in resources
    ):
        raise SkillGraphError(
            "local resources must be a list of paths relative to the skill directory"
        )
    names = sorted({Path(name).as_posix() for name in resources})
    metadata = _skill_metadata(path)
    try:
        revision = _package_revision(Path(metadata["path"]), names)
    except (OSError, RuntimeError, UnicodeError) as exc:
        raise SkillGraphError(f"cannot read skill resources at {path}: {exc}") from exc
    return {**metadata, "kind": "local", "revision": revision, "resources": names}


def _declaration(item, alias: str, directory: Path) -> dict:
    table = _table(
        item, {"path", "repo", "revision", "resources", "description"}, f"skills.{alias}"
    )
    if "repo" in table:
        try:
            source = published_skills.github_source(
                table["repo"], table.get("revision"), table.get("path"), table.get("resources", [])
            )
        except published_skills.SkillInstallError as exc:
            raise SkillGraphError(f"skills.{alias}: {exc}") from exc
        description = table.get("description", f"{source.repo} · {source.path}")
        if not isinstance(description, str) or not description.strip():
            raise SkillGraphError(f"skills.{alias}.description must be nonempty text")
        return {
            "kind": "github",
            "repo": source.repo,
            "revision": source.revision,
            "path": source.path,
            "resources": list(source.resources),
            "description": " ".join(description.split())[:512],
        }
    entry = _table(table, {"path", "resources"}, f"skills.{alias}").get("path")
    if not isinstance(entry, str) or not entry.strip():
        raise SkillGraphError(f"skills.{alias}.path must name an installed SKILL.md")
    return _local_skill(directory / Path(entry).expanduser(), table.get("resources", []))


def load_graph(path: str | Path) -> dict:
    """Load a TOML graph into a JSON-serializable snapshot for a new run."""
    location = Path(path).expanduser()
    try:
        with location.open("rb") as stream:
            config = _table(tomllib.load(stream), {"skills", "stages"}, "graph")
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise SkillGraphError(f"cannot load skill graph {location}: {exc}") from exc

    declared = config.get("skills", {})
    bound = config.get("stages", {})
    if not isinstance(declared, dict) or not isinstance(bound, dict):
        raise SkillGraphError("skills and stages must be TOML tables")
    skills = {}
    for alias, item in declared.items():
        if not _ALIAS.fullmatch(alias) or alias in published_skills.PUBLISHED_SKILLS:
            raise SkillGraphError(f"invalid or reserved skill alias: {alias!r}")
        skills[alias] = _declaration(item, alias, location.parent)

    stages = {}
    for key, bindings in bound.items():
        stage = "market" if key == "technical" else key
        if stage not in _STAGES or stage in stages:
            raise SkillGraphError(f"unknown or repeated analyst stage: {key!r}")
        fields = _table(bindings, {"enable", "allow"}, f"stages.{key}")
        stages[stage] = {}
        for field in ("enable", "allow"):
            names = fields.get(field, [])
            if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
                raise SkillGraphError(f"stages.{key}.{field} must be a list of skill aliases")
            for alias in names:
                if alias in skills:
                    continue
                if alias not in published_skills.PUBLISHED_SKILLS:
                    raise SkillGraphError(f"unknown skill {alias!r} in stages.{key}.{field}")
                spec = published_skills.PUBLISHED_SKILLS[alias]
                skills[alias] = {
                    "kind": "published",
                    "id": alias,
                    "revision": spec.revision,
                    "description": spec.description,
                }
            stages[stage][field] = list(dict.fromkeys(names))
    return {"skills": skills, "stages": stages}


def published_hook(alias: str, revision: str | None = None) -> dict:
    """Return the verified installed entry of a built-in package."""
    spec = published_skills.PUBLISHED_SKILLS.get(alias)
    if spec is None:
        raise SkillGraphError(f"unknown published skill: {alias!r}")
    if revision is not None and revision != spec.revision:
        raise SkillGraphError(
            f"published skill {alias!r} changed revision since run initialization"
        )
    published_skills.ensure_skills([alias])
    return {
        "skill": spec.name,
        "path": str(published_skills.skill_path(alias)),
        "repository": spec.repo,
        "revision": spec.revision,
        "source_path": spec.path,
    }


def resolve_skill(graph: dict, alias: str) -> dict:
    """Resolve a saved binding, checking its revision again at invocation time."""
    ref = graph["skills"].get(alias)
    if ref is None:
        raise SkillGraphError(f"unknown skill in run graph: {alias!r}")
    if ref["kind"] == "published":
        return published_hook(ref["id"], ref["revision"])
    if ref["kind"] == "github":
        spec = published_skills.github_source(
            ref["repo"], ref["revision"], ref["path"], ref["resources"]
        )
        entry = published_skills.ensure_github_skill(spec)
        return {
            "skill": _skill_metadata(entry)["name"],
            "path": str(entry),
            "repository": spec.repo,
            "revision": spec.revision,
            "source_path": spec.path,
        }
    current = _local_skill(Path(ref["path"]), ref.get("resources", []))
    if current["revision"] != ref["revision"] or current["name"] != ref["name"]:
        raise SkillGraphError(
            f"installed skill {alias!r} changed since run initialization: {ref['path']}"
        )
    return {
        "skill": ref["name"],
        "path": ref["path"],
        "repository": None,
        "revision": ref["revision"],
        "source_path": ref["path"],
    }
