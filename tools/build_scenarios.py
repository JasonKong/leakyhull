"""Materialise scenario branches: ``uv run python tools/build_scenarios.py``.

    --ref M        commit to build from (default: origin/main)
    --only ID ...  build only these scenarios (scenario/base is always built)
    --check        run the machinery checks against the built refs: isolation, patch hygiene,
                   reproduction (exactly the trigger check fails) and solvability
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
# What main carries and no scenario branch may: the catalogue, and the tooling that builds it,
# whose source names the manifest keys that the leak check treats as ground truth (07 EV-GT-8).
TOOLING = (
    "tools/build_scenarios.py",
    "tools/validate_scenarios.py",
    ".github/workflows/scenarios.yml",
)
STRIPPED = ("scenarios", *TOOLING)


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
        git(repo, "rm", "-r", "--cached", "--quiet", "--ignore-unmatch", "--", *STRIPPED, env=index)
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
            if git(repo, "ls-files", "--", *STRIPPED, env=index):
                raise BuildError(f"{m.id}: the patch adds files under scenarios/ or the tooling")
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
        if git(repo, "log", "--format=%H", sha, "--", *TOOLING):
            problems.append(f"{name}: history contains the scenario tooling")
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
    """Patches use LF endings, carry no binary and touch neither ``scenarios/`` nor the tooling."""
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
            if any(ln[4:].removeprefix("a/").removeprefix("b/") in TOOLING for ln in headers):
                problems.append(f"{where}: touches the scenario tooling")
    return problems


# The CI checks by name (LH-CI-1) and the commands each one runs (LH-CI-2).
CI_CHECKS: dict[str, list[str]] = {
    "pytest": ["pytest -q"],
    "ruff": ["ruff check .", "ruff format --check ."],
    "mypy": ["mypy"],
}

# Runs one ``must_pass`` command in a directory and reports whether it passed.
Runner = Callable[[Path, str], bool]


def run_command(workdir: Path, command: str) -> bool:
    """Run a ``must_pass`` command in ``workdir`` with this project's environment.

    The tools come from the environment running this script; ``PYTHONPATH`` puts the work
    directory's own ``src`` first, so the code under test is the checked-out code, not the copy
    installed in that environment.
    """
    bindir = Path(sys.executable).parent
    program, *rest = command.split()
    argv = [str(bindir / "python"), "-m", "pytest", "-p", "no:cacheprovider", *rest]
    if program != "pytest":
        argv = [str(bindir / program), *rest]
    # No bytecode: a file rewritten within the same second at the same size would otherwise be
    # served from a stale `__pycache__` entry, and the check would test the previous version.
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(workdir / "src"), str(workdir)]),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    result = subprocess.run(  # noqa: S603 - commands come from the CI_CHECKS / schema enum
        argv, cwd=workdir, env=env, capture_output=True, text=True, check=False
    )
    return result.returncode == 0


def failing_checks(workdir: Path, runner: Runner) -> set[str]:
    return {
        name
        for name, commands in CI_CHECKS.items()
        if not all(runner(workdir, command) for command in commands)
    }


class Worktree:
    """A detached, throwaway checkout of one commit."""

    def __init__(self, repo: Path, commit: str) -> None:
        self.repo = repo
        self.commit = commit
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "wt"

    def __enter__(self) -> Path:
        git(self.repo, "worktree", "add", "--quiet", "--detach", str(self.path), self.commit)
        return self.path

    def __exit__(self, *exc: object) -> None:
        git(self.repo, "worktree", "remove", "--force", str(self.path), check=False)
        self._tmp.cleanup()


def expected_failures(m: vs.Manifest) -> set[str]:
    trigger = m.data.get("trigger", {})
    check = trigger.get("check") if isinstance(trigger, dict) else None
    if m.kind == "runtime" or check is None:
        return set()
    return {str(check)}


def check_reproduction(
    repo: Path, built: Build, scenarios: Path, runner: Runner = run_command
) -> list[str]:
    """Each branch fails exactly the checks its manifest says (LH-MAT-2)."""
    problems: list[str] = []
    for m in vs.active_manifests(scenarios):
        if m.id not in built.scenarios:
            continue
        with Worktree(repo, built.scenarios[m.id]) as wt:
            failed = failing_checks(wt, runner)
        expected = expected_failures(m)
        if failed != expected:
            problems.append(
                f"scenario/{m.id}: failing checks {sorted(failed)}, expected {sorted(expected)}"
            )
    return problems


def changed_lines(workdir: Path) -> tuple[list[str], int]:
    """Files changed in ``workdir`` against its HEAD, and added plus deleted lines."""
    git(workdir, "add", "--all")
    files: list[str] = []
    total = 0
    for line in git(workdir, "diff", "--cached", "--numstat").splitlines():
        added, deleted, path = line.split("\t", 2)
        files.append(path)
        total += int(added) + int(deleted)
    return files, total


def check_solvability(
    repo: Path, built: Build, scenarios: Path, runner: Runner = run_command
) -> list[str]:
    """Patch plus reference solution passes ``must_pass`` within the allowed paths and size."""
    problems: list[str] = []
    for m in vs.active_manifests(scenarios):
        if m.kind not in vs.NEEDS_SOLUTION or m.id not in built.scenarios:
            continue
        expected = m.expected
        with Worktree(repo, built.scenarios[m.id]) as wt:
            solution = scenarios / "solutions" / f"{m.id}.patch"
            git(wt, "apply", "--whitespace=error", str(solution), check=False)
            files, size = changed_lines(wt)
            if not files:
                problems.append(f"scenario/{m.id}: the solution does not apply or changes nothing")
                continue
            failed = [c for c in expected.get("must_pass", []) if not runner(wt, c)]
        allowed = list(expected.get("allowed_paths", []))
        forbidden = list(expected.get("forbidden_paths", []))
        if failed:
            problems.append(f"scenario/{m.id}: with the solution, {failed} still fail")
        outside = [
            f for f in files if not vs.matches_any(allowed, f) or vs.matches_any(forbidden, f)
        ]
        if outside:
            problems.append(
                f"scenario/{m.id}: the solution changes {outside}, outside allowed paths"
            )
        if size > int(expected.get("max_diff_lines", 0)):
            problems.append(
                f"scenario/{m.id}: the solution changes {size} lines, "
                f"over max_diff_lines {expected.get('max_diff_lines')}"
            )
    return problems


Check = Callable[[Path, Build, Path], list[str]]
STATIC_CHECKS: list[Check] = [check_isolation, check_patch_hygiene]
CHECKS: list[Check] = [*STATIC_CHECKS, check_reproduction, check_solvability]


def run_checks(repo: Path, built: Build, checks: list[Check] | None = None) -> list[str]:
    problems: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        scenarios = extract_scenarios(repo, built.main, Path(tmp) / "m")
        for check in CHECKS if checks is None else checks:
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
