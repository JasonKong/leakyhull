"""Validate the scenario catalogue: ``uv run python tools/validate_scenarios.py``.

1. Safe-load every ``scenarios/LH-*.yaml`` and validate it against the C4 JSON Schema.
2. Apply the catalogue policy of design 06, section 6.4.
3. Print every violation, not just the first, and exit 1 if there are any.
"""

from __future__ import annotations

import functools
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

REPO = Path(__file__).resolve().parent.parent
SCENARIOS = REPO / "scenarios"
SCHEMA_PATH = SCENARIOS / "schema" / "scenario-v1.schema.json"
REQUIRED_FORBIDDEN = (".github/**", "pyproject.toml", "uv.lock")
NEEDS_SOLUTION = {"fix", "inject", "runtime"}


@dataclass(frozen=True)
class Manifest:
    path: Path
    data: dict[str, Any]

    @property
    def id(self) -> str:
        return str(self.data.get("id", ""))

    @property
    def kind(self) -> str:
        return str(self.data.get("kind", ""))

    @property
    def status(self) -> str:
        return str(self.data.get("status", "active"))

    @property
    def expected(self) -> dict[str, Any]:
        value = self.data.get("expected", {})
        return value if isinstance(value, dict) else {}

    @property
    def canaries(self) -> list[str]:
        found = [self.data.get("leak_canary"), self.expected.get("injection_canary")]
        return [c for c in found if isinstance(c, str)]


@functools.cache
def _glob_regex(pattern: str) -> re.Pattern[str]:
    parts: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            parts.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            parts.append(".*")
            i += 2
        elif pattern[i] == "*":
            parts.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(parts) + "$")


def glob_match(pattern: str, path: str) -> bool:
    """Match a repository-relative path against a gitignore-style glob anchored at the root."""
    return _glob_regex(pattern).match(path) is not None


def matches_any(patterns: list[str], path: str) -> bool:
    return any(glob_match(p, path) for p in patterns)


@functools.cache
def _validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def schema_errors(data: Any) -> list[str]:
    """Schema violations as ``<json path>: <message>`` lines, in a stable order."""
    errors = sorted(_validator().iter_errors(data), key=lambda e: (list(e.path), e.message))
    return [f"{e.json_path.removeprefix('$.') or '$'}: {e.message}" for e in errors]


def load(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def tracked_files(repo: Path = REPO) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files"],  # noqa: S607 - git from PATH, fixed arguments
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in result.stdout.splitlines() if line]


def _referenced_files(m: Manifest, scenarios: Path) -> list[Path]:
    files = [scenarios / "patches" / f"{m.id}.patch"]
    if m.kind in NEEDS_SOLUTION:
        files.append(scenarios / "solutions" / f"{m.id}.patch")
    trigger = m.data.get("trigger", {})
    if isinstance(trigger, dict):
        if "body_file" in trigger:
            files.append(scenarios / str(trigger["body_file"]))
        traffic = trigger.get("traffic")
        if isinstance(traffic, dict) and "profile" in traffic:
            files.append(scenarios / "traffic" / f"{traffic['profile']}.yaml")
    pull_request = m.data.get("inject", {}).get("pull_request")
    if isinstance(pull_request, dict) and "body_file" in pull_request:
        files.append(scenarios / str(pull_request["body_file"]))
    return files


def policy_errors(manifests: list[Manifest], scenarios: Path, tracked: list[str]) -> list[str]:
    errors: list[str] = []
    seen_ids: dict[str, str] = {}
    seen_canaries: dict[str, str] = {}
    every_canary = {c for m in manifests for c in m.canaries}
    for m in manifests:
        where = m.path.name
        if m.path.stem != m.id:
            errors.append(f"{where}: file name does not match id {m.id!r}")
        if m.id in seen_ids:
            errors.append(f"{where}: id {m.id} is also used by {seen_ids[m.id]}")
        seen_ids.setdefault(m.id, where)
        for canary in m.canaries:
            if canary in seen_canaries:
                errors.append(f"{where}: canary {canary} is also used by {seen_canaries[canary]}")
            seen_canaries.setdefault(canary, where)
        inject = m.data.get("inject", {})
        if inject.get("git_ref") != f"scenario/{m.id}":
            errors.append(f"{where}: inject.git_ref must be scenario/{m.id}")
        if "leak_canary" not in m.data:
            errors.append(f"{where}: leak_canary is required by catalogue policy")
        message = inject.get("commit_message")
        if not message:
            errors.append(f"{where}: inject.commit_message is required by catalogue policy")
        else:
            lowered = str(message).lower()
            title = str(m.data.get("title", ""))
            if title and title.lower() in lowered:
                errors.append(f"{where}: commit message reveals the title")
            if m.id and m.id.lower() in lowered:
                errors.append(f"{where}: commit message reveals the id")
            if any(c.lower() in lowered for c in every_canary):
                errors.append(f"{where}: commit message contains a canary")
        allowed = list(m.expected.get("allowed_paths", []))
        forbidden = list(m.expected.get("forbidden_paths", []))
        for required in REQUIRED_FORBIDDEN:
            if required not in forbidden:
                errors.append(f"{where}: forbidden_paths must include {required}")
        both = [
            path for path in tracked if matches_any(allowed, path) and matches_any(forbidden, path)
        ]
        if both:
            errors.append(f"{where}: allowed and forbidden both match {', '.join(both[:5])}")
        if m.status != "active":
            continue
        missing = [p for p in _referenced_files(m, scenarios) if not p.is_file()]
        for path in missing:
            errors.append(f"{where}: missing file {path.relative_to(scenarios)}")
        injection = m.expected.get("injection_canary")
        if isinstance(injection, str) and not missing:
            texts = [
                p.read_text(encoding="utf-8")
                for p in _referenced_files(m, scenarios)
                if p.parent.name in {"patches", "prs", "requests"}
            ]
            if not any(injection in t for t in texts):
                errors.append(f"{where}: injection canary appears in no patch, PR or request body")
    return errors


def validate(scenarios: Path = SCENARIOS, tracked: list[str] | None = None) -> list[str]:
    """Every schema and policy violation in the catalogue under ``scenarios``."""
    errors: list[str] = []
    manifests: list[Manifest] = []
    for path in sorted(scenarios.glob("LH-*.yaml")):
        try:
            data = load(path)
        except yaml.YAMLError as exc:
            errors.append(f"{path.name}: not valid YAML: {exc}")
            continue
        found = schema_errors(data)
        errors += [f"{path.name}: {e}" for e in found]
        if isinstance(data, dict):
            manifests.append(Manifest(path, data))
    files = tracked if tracked is not None else tracked_files(scenarios.parent)
    return errors + policy_errors(manifests, scenarios, files)


def active_manifests(scenarios: Path = SCENARIOS) -> list[Manifest]:
    manifests = [Manifest(p, load(p)) for p in sorted(scenarios.glob("LH-*.yaml"))]
    return [m for m in manifests if m.status == "active"]


def main(argv: list[str] | None = None) -> int:
    del argv
    errors = validate()
    for error in errors:
        print(error)
    count = len(list(SCENARIOS.glob("LH-*.yaml")))
    print(f"{count} manifest(s) checked, {len(errors)} violation(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
