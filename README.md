# Agent Task Revival

A small Python library for authorizing continuation of checkpointed work. It
does not launch workers, execute workflow stages, or look up checkpoints or
repository settings in any external service. Requires Python 3.10+ and Git
2.31+ for worktree checks.

```sh
python -m pip install .
```

```python
from pathlib import Path
from agent_task_revival import (
    Checkpoint, JsonCheckpointStore, Request, Worktree, sign, validate,
)

def authorize(key: bytes, root: Path, head: str, checkpoint_id: str):
    # Trusted host configuration (never take these settings from a request).
    workspace = root / "worker-tree"
    target = Worktree(root / "repository", workspace, "task/demo", "refs/heads/main")
    store = JsonCheckpointStore(root / "checkpoints")
    store.save(Checkpoint("demo", checkpoint_id, "plan"))

    request = Request("demo", checkpoint_id, str(workspace), "task/demo", head)
    message = sign(request, key, scope="project-demo")
    checkpoint, into = validate(message, key, scope="project-demo", store=store,
                                worktree=target, stages=("plan", "implement", "test"))
    return checkpoint, into  # "plan"
```

## Protocol and trust

The versioned text consists of a header, ordered fields, and an HMAC:

```text
AGENT_TASK_REVIVAL v1
Task: demo
Checkpoint: checkpoint-42
Workspace: /example/worker-tree
Branch: task/demo
Head: 0123456789abcdef0123456789abcdef01234567
Into: plan
Signature: <64 lowercase hexadecimal characters>
```

- Use a privately provisioned random key of at least 32 bytes and a stable
  scope unique to the deployment or project. A valid signature authenticates
  a shared-key holder, not a particular person. No compatibility with other
  Revival wire formats is claimed.
- `parse` checks structure and signature. `validate` additionally checks the
  latest checkpoint, expected path and repository, checked-out branch, full
  HEAD, clean Git status (including nonignored untracked files), and HEAD
  ancestry under the configured local base ref. It never fetches or checks out.
- Omit `Into` to continue at the stopped stage. An explicit stage must be at
  or before the stopped stage in the supplied order. Only use an order where
  earlier stages are safe to rerun. `Refusal.reason` is a stable code such as
  `invalid-signature`, `stale-checkpoint`, `dirty-worktree`, `head-not-in-base`,
  or `later-stage`.
- The host supplies the expected worktree and fresh base ref. Use trusted Git
  metadata/config and a worktree with no concurrent or untrusted writers;
  ignored files and index flags are not a sandbox boundary. Lock validation,
  checkpoint consumption, and launch together in the host; validation is
  read-only, so a request can validate again until the checkpoint changes.
  Use a new, never-reused ID each time. Do not use validation to bypass task
  holds or other authorization rules.
- The default store writes one JSON file per task using atomic replacement.
  It is not a compare-and-swap or a workflow-state database. Implement
  `CheckpointStore` in the host for another backend or transactional handling.

## Launch cap

`LaunchBudget.launch()` charges one slot before launch and refuses when the cap
is reached (default 12). Settle each returned handle once. Pass trusted
`Outcome` evidence to refund an attempt only if the provider alone was
unavailable, no work occurred, the lineage is unchanged, and the task is within
the bounded wait window (default 72 hours since last progress). Real work,
missing evidence, and expired waits stay charged. Do not update last progress
on a wait. The host serializes calls, sets retry pacing, and persists
`budget.spent` at admission and settlement if the cap must survive restarts.

Run tests with `python -m pip install '.[test]'` and `python -m pytest`.

## 日本語

署名付きの再開要求を検証し、checkpoint・作業ツリー・再開段階が一致する場合
だけ許可します。停止段階を飛び越えず、利用枠待ちだけの実行は条件付きで
起動上限から除外します。実行と排他制御は呼び出し側が担当します。
