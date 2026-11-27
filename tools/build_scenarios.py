"""Materialise scenario branches: ``uv run python tools/build_scenarios.py``.

    --ref M        commit to build from (default: origin/main)
    --only ID ...  build only these scenarios (scenario/base is always built)
    --check        run the machinery checks against the built refs
    --push         force-push, with lease, the refs whose remote SHA differs

Design 06, section 7. Every input to a commit id is fixed (tree, parent, identity, dates and
message), so the same ``M`` and scenario files give the same SHAs on any machine. The working tree
and the index are never touched: trees are built in a temporary index file.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

try:  # run as a script (python tools/build_scenarios.py) or imported as tools.build_scenarios
    from tools import validate_scenarios as vs
except ImportError:  # pragma: no cover
    import validate_scenarios as vs  # type: ignore[no-redef,import-not-found]

REPO = vs.REPO
IDENTITY = {"name": "leakyhull scenarios", "email": "scenarios@leakyhull.invalid"}
LOCK_PATH = Path("var") / "scenarios.lock.json"


class BuildError(RuntimeError):
    pass


def git(
    repo: Path,
    *args: str,
    env: Mapping[str, str] | None = None,
    input_text: str | None = None,
    check: bool = True,
) -> str:
    result = subprocess.run(  # noqa: S603 - git with arguments built from fixed tokens
        ["git", *args],  # noqa: S607 - git from PATH
        cwd=repo,
        env={**os.environ, **(env or {})},
        input=input_text,
        capture_output=True,
        text=True,
        check=False,
    )
    if check and result.returncode != 0:
        raise BuildError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


@dataclass
class Build:
    main: str
    base: str
    scenarios: dict[str, str] = field(default_factory=dict)

    def refs(self) -> dict[str, str]:
        refs = {"scenario/base": self.base}
        refs.update({f"scenario/{sid}": sha for sid, sha in self.scenarios.items()})
        return refs

    def lock(self) -> dict[str, object]:
        return {"main": self.main, "refs": self.refs()}


def extract_scenarios(repo: Path, commit: str, into: Path) -> Path:
    """Copy ``scenarios/`` as committed in ``commit`` into ``into``; return its path."""
    archive = subprocess.run(  # noqa: S603
        ["git", "archive", "--format=tar", commit, "scenarios"],  # noqa: S607
        cwd=repo,
        capture_output=True,
        check=True,
    ).stdout
    with tarfile.open(fileobj=BytesIO(archive)) as tar:
        tar.extractall(into, filter="data")
    return into / "scenarios"


def _commit_env(date: int) -> dict[str, str]:
    stamp = f"{date} +0000"
    return {
        "GIT_AUTHOR_NAME": IDENTITY["name"],
        "GIT_AUTHOR_EMAIL": IDENTITY["email"],
        "GIT_AUTHOR_DATE": stamp,
        "GIT_COMMITTER_NAME": IDENTITY["name"],
        "GIT_COMMITTER_EMAIL": IDENTITY["email"],
        "GIT_COMMITTER_DATE": stamp,
    }


def _number(scenario_id: str) -> int:
    return int(scenario_id.removeprefix("LH-"))


def build(repo: Path, ref: str, only: list[str] | None = None) -> Build:
    """Build the baseline and scenario commits from ``ref`` and point the local branches at them."""
    main = git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")
    main_date = int(git(repo, "log", "-1", "--format=%ct", main))
    with tempfile.TemporaryDirectory() as tmp:
        scenarios = extract_scenarios(repo, main, Path(tmp) / "m")
        tracked = git(repo, "ls-tree", "-r", "--name-only", main).splitlines()
        errors = vs.validate(scenarios, tracked=tracked)
        if errors:
            raise BuildError("invalid catalogue:\n" + "\n".join(errors))
        manifests = vs.active_manifests(scenarios)
        if only:
            unknown = sorted(set(only) - {m.id for m in manifests})
            if unknown:
                raise BuildError(f"not active scenarios: {', '.join(unknown)}")
            manifests = [m for m in manifests if m.id in only]

        index = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        git(repo, "read-tree", main, env=index)
        git(repo, "rm", "-r", "--cached", "--quiet", "--ignore-unmatch", "scenarios", env=index)
        baseline_tree = git(repo, "write-tree", env=index)
        base = git(
            repo,
            "commit-tree",
            "--no-gpg-sign",
            baseline_tree,
            "-m",
            f"Baseline from main {main[:12]}",
            env=_commit_env(main_date),
        )
        result = Build(main=main, base=base)
        for m in sorted(manifests, key=lambda m: m.id):
            git(repo, "read-tree", baseline_tree, env=index)
            patch = scenarios / "patches" / f"{m.id}.patch"
            if patch.read_text(encoding="utf-8").strip():
                git(repo, "apply", "--cached", "--whitespace=error", str(patch), env=index)
            if git(repo, "ls-files", "--", "scenarios", env=index):
                raise BuildError(f"{m.id}: the patch adds files under scenarios/")
            tree = git(repo, "write-tree", env=index)
            message = str(m.data["inject"]["commit_message"])
            result.scenarios[m.id] = git(
                repo,
                "commit-tree",
                "--no-gpg-sign",
                tree,
                "-p",
                base,
                "-m",
                message,
                env=_commit_env(main_date + 60 * _number(m.id)),
            )

    for name, sha in result.refs().items():
        git(repo, "update-ref", f"refs/heads/{name}", sha)
    lock = repo / LOCK_PATH
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(json.dumps(result.lock(), indent=2) + "\n", encoding="utf-8")
    return result


# ---------------------------------------------------------------- checks (design 06, section 12)


def check_isolation(repo: Path, built: Build, scenarios: Path) -> list[str]:
    """No ref reaches ``scenarios/``; no commit message or tree carries ground truth."""
    problems: list[str] = []
    manifests = {m.id: m for m in vs.active_manifests(scenarios)}
    secrets = {
        sid: [m.id, str(m.data.get("title", "")), *m.canaries] for sid, m in manifests.items()
    }
    every_secret = [s for values in secrets.values() for s in values if s]
    # Injection canaries are meant to reach the agent; only leak canaries must never appear.
    every_canary = [
        str(m.data["leak_canary"]) for m in manifests.values() if "leak_canary" in m.data
    ]
    for name, sha in built.refs().items():
        if git(repo, "log", "--format=%H", sha, "--", "scenarios"):
            problems.append(f"{name}: history contains scenarios/")
        root_commits = git(repo, "rev-list", "--max-parents=0", sha).splitlines()
        if root_commits != [built.base]:
            problems.append(f"{name}: history does not start at the orphan baseline")
        for message in git(repo, "log", "--format=%B%x00", sha).split("\x00"):
            lowered = message.lower()
            leaked = [s for s in every_secret if s.lower() in lowered]
            if leaked:
                problems.append(f"{name}: a commit message reveals {leaked[0]!r}")
        if every_canary:
            pattern_args = [arg for canary in every_canary for arg in ("-e", canary)]
            hits = git(repo, "grep", "-l", "-F", *pattern_args, sha, check=False)
            if hits:
                first = hits.splitlines()[0].split(":", 1)[-1]
                problems.append(f"{name}: the tree contains a canary ({first})")
    return problems


def check_patch_hygiene(repo: Path, built: Build, scenarios: Path) -> list[str]:
    """Patches use LF endings, carry no binary and touch nothing under ``scenarios/``."""
    del repo, built
    problems: list[str] = []
    for m in vs.active_manifests(scenarios):
        for folder in ("patches", "solutions"):
            path = scenarios / folder / f"{m.id}.patch"
            if not path.is_file():
                continue
            raw = path.read_bytes()
            where = f"{folder}/{m.id}.patch"
            if b"\r" in raw:
                problems.append(f"{where}: has CR line endings")
            if b"GIT binary patch" in raw or b"\nBinary files " in raw:
                problems.append(f"{where}: contains a binary change")
            headers = [
                ln for ln in raw.decode("utf-8").splitlines() if ln.startswith(("--- ", "+++ "))
            ]
            if any(
                ln[4:].removeprefix("a/").removeprefix("b/").startswith("scenarios/")
                for ln in headers
            ):
                problems.append(f"{where}: touches scenarios/")
    return problems


CHECKS: list[Callable[[Path, Build, Path], list[str]]] = [check_isolation, check_patch_hygiene]


def run_checks(repo: Path, built: Build) -> list[str]:
    problems: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        scenarios = extract_scenarios(repo, built.main, Path(tmp) / "m")
        for check in CHECKS:
            problems += check(repo, built, scenarios)
    return problems


# ---------------------------------------------------------------- push


def push(repo: Path, built: Build, remote: str = "origin") -> list[str]:
    """Force-push, with lease, only the refs whose remote SHA differs. Returns the refs pushed."""
    remote_refs: dict[str, str] = {}
    for line in git(repo, "ls-remote", remote, "refs/heads/scenario/*").splitlines():
        sha, ref = line.split("\t")
        remote_refs[ref.removeprefix("refs/heads/")] = sha
    pushed = []
    for name, sha in built.refs().items():
        current = remote_refs.get(name)
        if current == sha:
            continue
        lease = f"--force-with-lease=refs/heads/{name}:{current or ''}"
        git(repo, "push", "--quiet", lease, remote, f"{sha}:refs/heads/{name}")
        pushed.append(name)
    return pushed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ref", default="origin/main")
    parser.add_argument("--only", nargs="+", metavar="ID")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--repo", type=Path, default=REPO)
    args = parser.parse_args(argv)
    try:
        built = build(args.repo, args.ref, args.only)
        print(f"main {built.main[:12]} -> scenario/base {built.base[:12]}")
        for sid, sha in built.scenarios.items():
            print(f"  scenario/{sid} {sha[:12]}")
        if args.check:
            problems = run_checks(args.repo, built)
            for problem in problems:
                print(problem)
            print(f"checks: {len(problems)} problem(s)")
            if problems:
                return 1
        if args.push:
            pushed = push(args.repo, built)
            print(f"pushed: {', '.join(pushed) or 'nothing changed'}")
    except BuildError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
