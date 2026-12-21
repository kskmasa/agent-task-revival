import subprocess
from dataclasses import replace

import pytest

from agent_task_revival import (
    Checkpoint, JsonCheckpointStore, LaunchBudget, Outcome, Refusal,
    Request, Worktree, parse, sign, validate,
)

KEY = bytes(range(32))
SCOPE = "example"


def git(path, *args):
    return subprocess.check_output(("git", "-C", str(path), *args), text=True).strip()


@pytest.fixture
def setup(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "Test")
    (repo / "tracked").write_text("first")
    git(repo, "add", "tracked")
    git(repo, "commit", "-qm", "first")
    workspace = tmp_path / "task tree"
    git(repo, "worktree", "add", "-qb", "task/demo", str(workspace))
    request = Request("demo", "c1", str(workspace), "task/demo", git(workspace, "rev-parse", "HEAD"))
    target = Worktree(repo, workspace, "task/demo", "refs/heads/main")
    store = JsonCheckpointStore(tmp_path / "checkpoints")
    store.save(Checkpoint("demo", "c1", "implement"))
    return request, target, store


def authorize(request, target, store):
    return validate(sign(request, KEY, scope=SCOPE), KEY, scope=SCOPE, store=store,
                    worktree=target, stages=("plan", "implement", "test"))


def test_parser_authenticates_all_fields_and_scope(setup):
    request, _, _ = setup
    text = sign(request, KEY, scope=SCOPE)
    assert parse(text + "\n", KEY, scope=SCOPE) == request
    for tampered, scope in [
        (text.replace("Checkpoint: c1", "Checkpoint: c2"), SCOPE),
        (text.replace("Signature:", "Into: plan\nSignature:"), SCOPE),
        (text, "other"),
    ]:
        with pytest.raises(Refusal, match="^invalid-signature$"):
            parse(tampered, KEY, scope=scope)
    with pytest.raises(Refusal, match="^malformed-request$"):
        parse(text.replace("Branch:", "Workspace:"), KEY, scope=SCOPE)
    with pytest.raises(Refusal, match="^malformed-request$"):
        sign(replace(request, head=request.head[:12]), KEY, scope=SCOPE)


def test_continuation_defaults_and_cannot_skip(setup):
    request, target, store = setup
    assert authorize(request, target, store) == (Checkpoint("demo", "c1", "implement"), "implement")
    assert authorize(replace(request, into="plan"), target, store)[1] == "plan"
    with pytest.raises(Refusal, match="^later-stage$"):
        authorize(replace(request, into="test"), target, store)
    with pytest.raises(Refusal, match="^unknown-continuation$"):
        authorize(replace(request, into="absent"), target, store)


def test_stale_and_missing_checkpoints(setup):
    request, target, store = setup
    store.save(Checkpoint("demo", "c2", "test"))
    with pytest.raises(Refusal, match="^stale-checkpoint$"):
        authorize(request, target, store)
    with pytest.raises(Refusal, match="^checkpoint-missing$"):
        authorize(replace(request, task="other"), target, store)
    (path,) = store.directory.glob("*.json")
    path.write_text("broken")
    with pytest.raises(Refusal, match="^checkpoint-unreadable$"):
        authorize(request, target, store)


def test_custom_checkpoint_store(setup):
    request, target, _ = setup

    class Memory:
        def load(self, task):
            return Checkpoint(task, "c1", "plan")

        def save(self, checkpoint):
            pytest.fail("validation must not advance a checkpoint")

    assert authorize(request, target, Memory())[1] == "plan"


def test_checkpoint_filenames_are_case_insensitively_distinct(tmp_path):
    store = JsonCheckpointStore(tmp_path)
    lower = Checkpoint("demo", "c1", "plan")
    upper = Checkpoint("Demo", "c2", "test")
    store.save(lower)
    store.save(upper)
    filenames = [p.name.casefold() for p in tmp_path.iterdir()]
    assert len(set(filenames)) == 2
    assert store.load("demo") == lower
    assert store.load("Demo") == upper


@pytest.mark.parametrize(("field", "bad_value", "reason"), [
    ("workspace", "/different/tree", "workspace-mismatch"),
    ("branch", "different", "branch-mismatch"),
    ("head", "0" * 40, "head-mismatch"),
])
def test_request_identity_must_match(setup, field, bad_value, reason):
    request, target, store = setup
    with pytest.raises(Refusal, match=f"^{reason}$"):
        authorize(replace(request, **{field: bad_value}), target, store)


def test_repository_and_actual_branch_must_match(setup, tmp_path):
    request, target, store = setup
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    with pytest.raises(Refusal, match="^repository-mismatch$"):
        authorize(request, replace(target, repository=other), store)
    git(target.path, "switch", "-q", "--detach")
    with pytest.raises(Refusal, match="^branch-mismatch$"):
        authorize(request, target, store)


@pytest.mark.parametrize("filename", ["tracked", "untracked"])
def test_refuse_dirty_tree(setup, filename):
    request, target, store = setup
    (target.path / filename).write_text("modified")
    with pytest.raises(Refusal, match="^dirty-worktree$"):
        authorize(request, target, store)


def test_committed_head_must_be_contained_in_base(setup):
    request, target, store = setup
    git(target.path, "commit", "-qm", "ahead", "--allow-empty")
    request = replace(request, head=git(target.path, "rev-parse", "HEAD"))
    with pytest.raises(Refusal, match="^head-not-in-base$"):
        authorize(request, target, store)
    git(target.repository, "merge", "--ff-only", "task/demo")
    assert authorize(request, target, store)[1] == "implement"


def test_provider_only_wait_is_refunded_once_and_work_hits_cap():
    budget = LaunchBudget(2, wait_seconds=60)
    waited = Outcome(True, False, True, 10, 70)
    first = budget.launch()
    assert budget.spent == 1 and budget.settle(first, waited)
    assert budget.spent == 0
    second = budget.launch()
    with pytest.raises(Refusal, match="^unknown-launch$"):
        budget.settle(first, waited)
    assert not budget.settle(second, replace(waited, did_work=True))
    assert not budget.settle(budget.launch(), replace(waited, finished_at=71))
    with pytest.raises(Refusal, match="^launch-cap$"):
        budget.launch()


@pytest.mark.parametrize("outcome", [
    None, Outcome(True, False, False, 1, 2), Outcome(False, False, True, 1, 2),
    Outcome(True, False, True, 3, 2), Outcome(True, False, True, float("nan"), 2),
])
def test_uncertain_wait_is_charged(outcome):
    budget = LaunchBudget(spent=1)
    run = budget.launch()
    with pytest.raises(Refusal, match="^launch-active$"):
        budget.launch()
    assert not budget.settle(run, outcome)
    assert budget.spent == 2
