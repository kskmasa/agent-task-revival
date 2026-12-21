import hashlib
import json
import os
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol, Sequence

from .protocol import Refusal, Request, _ID, parse


@dataclass(frozen=True)
class Checkpoint:
    task: str
    id: str
    stopped_stage: str


class CheckpointStore(Protocol):
    def load(self, task: str) -> Checkpoint | None: ...
    def save(self, checkpoint: Checkpoint) -> None: ...


class JsonCheckpointStore:
    """Latest checkpoint per task; the caller serializes writers."""

    def __init__(self, directory: str | Path):
        self.directory = Path(directory)

    def _path(self, task: str) -> Path:
        if not _ID.fullmatch(task):
            raise Refusal("invalid-task")
        digest = hashlib.sha256(task.encode("ascii")).hexdigest()
        return self.directory / f"{digest}.json"

    def load(self, task: str) -> Checkpoint | None:
        path = self._path(task)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            checkpoint = Checkpoint(**data)
            if checkpoint.task != task or not all(
                isinstance(v, str) and _ID.fullmatch(v)
                for v in (checkpoint.id, checkpoint.stopped_stage)
            ):
                raise ValueError
            return checkpoint
        except FileNotFoundError:
            return None
        except (OSError, TypeError, ValueError):
            raise Refusal("checkpoint-unreadable") from None

    def save(self, checkpoint: Checkpoint) -> None:
        path = self._path(checkpoint.task)
        if not all(_ID.fullmatch(v) for v in (checkpoint.id, checkpoint.stopped_stage)):
            raise Refusal("invalid-checkpoint")
        self.directory.mkdir(parents=True, exist_ok=True)
        temp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory, delete=False)
        staged = Path(temp.name)
        try:
            with temp:
                json.dump(asdict(checkpoint), temp)
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


@dataclass(frozen=True)
class Worktree:
    repository: Path
    path: Path
    branch: str
    base_ref: str


def _git(path: Path, *args: str, mismatch: str = "git-check-failed") -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        run = subprocess.run(
            ("git", "--no-optional-locks", "-C", str(path), "-c", "core.fsmonitor=false", *args),
            env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
        )
        if run.returncode:
            raise Refusal(mismatch if run.returncode == 1 else "git-check-failed")
        return os.fsdecode(run.stdout.removesuffix(b"\n"))
    except (OSError, subprocess.TimeoutExpired):
        raise Refusal("git-check-failed") from None


def _matches_path(actual: str, expected: Path) -> bool:
    try:
        path = Path(actual)
        return path.is_absolute() and path.resolve() == expected.resolve()
    except (OSError, RuntimeError, ValueError):
        return False


def check_worktree(request: Request, expected: Worktree) -> None:
    if not _matches_path(request.workspace, expected.path):
        raise Refusal("workspace-mismatch")
    if request.branch != expected.branch:
        raise Refusal("branch-mismatch")
    path = expected.path.resolve()
    if not path.is_dir() or not _matches_path(_git(path, "rev-parse", "--show-toplevel"), path):
        raise Refusal("not-a-worktree-root")
    common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
    if Path(_git(path, *common)).resolve() != Path(_git(expected.repository, *common)).resolve():
        raise Refusal("repository-mismatch")
    branch = _git(path, "symbolic-ref", "--quiet", "HEAD", mismatch="branch-mismatch")
    if branch != f"refs/heads/{expected.branch}":
        raise Refusal("branch-mismatch")
    head = _git(path, "rev-parse", "--verify", "HEAD")
    if head != request.head:
        raise Refusal("head-mismatch")
    if _git(path, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none"):
        raise Refusal("dirty-worktree")
    base = _git(expected.repository, "rev-parse", "--verify", "--end-of-options", expected.base_ref + "^{commit}")
    _git(expected.repository, "--no-replace-objects", "merge-base", "--is-ancestor", head, base,
         mismatch="head-not-in-base")


def validate(
    text: str, key: bytes, *, scope: str, store: CheckpointStore,
    worktree: Worktree, stages: Sequence[str],
) -> tuple[Checkpoint, str]:
    """Check a signed request without advancing a checkpoint or launching work."""
    request = parse(text, key, scope=scope)
    checkpoint = store.load(request.task)
    if checkpoint is None:
        raise Refusal("checkpoint-missing")
    if checkpoint.task != request.task or checkpoint.id != request.checkpoint:
        raise Refusal("stale-checkpoint")
    ordered = tuple(stages)
    if len(set(ordered)) != len(ordered) or checkpoint.stopped_stage not in ordered:
        raise Refusal("unknown-stop-stage")
    into = request.into or checkpoint.stopped_stage
    if into not in ordered:
        raise Refusal("unknown-continuation")
    if ordered.index(into) > ordered.index(checkpoint.stopped_stage):
        raise Refusal("later-stage")
    check_worktree(request, worktree)
    return checkpoint, into
