import hashlib
import hmac
import re
from dataclasses import dataclass

_HEADER = "AGENT_TASK_REVIVAL v1"
_FIELDS = ("Task", "Checkpoint", "Workspace", "Branch", "Head")
_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")
_HEAD = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_MAC = re.compile(r"[0-9a-f]{64}")


class Refusal(ValueError):
    """A stable reason code for a request that must not launch work."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class Request:
    task: str
    checkpoint: str
    workspace: str
    branch: str
    head: str
    into: str | None = None


def _canonical(request: Request) -> str:
    values = (request.task, request.checkpoint, request.workspace, request.branch, request.head)
    if any(not v or v != v.strip() or not v.isprintable() for v in values):
        raise Refusal("malformed-request")
    if not (_ID.fullmatch(request.task) and _ID.fullmatch(request.checkpoint)
            and _HEAD.fullmatch(request.head)):
        raise Refusal("malformed-request")
    lines = [_HEADER, *(f"{key}: {value}" for key, value in zip(_FIELDS, values))]
    if request.into is not None:
        if not _ID.fullmatch(request.into):
            raise Refusal("malformed-request")
        lines.append(f"Into: {request.into}")
    body = "\n".join(lines)
    if len(body.encode("utf-8")) > 8192:
        raise Refusal("malformed-request")
    return body


def _seal(body: str, key: bytes, scope: str) -> str:
    if len(key) < 32 or not scope or "\0" in scope:
        raise ValueError("use a random key of at least 32 bytes and a nonempty scope")
    payload = (scope + "\0" + body).encode("utf-8")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def sign(request: Request, key: bytes, *, scope: str) -> str:
    body = _canonical(request)
    return f"{body}\nSignature: {_seal(body, key, scope)}"


def parse(text: str, key: bytes, *, scope: str) -> Request:
    if len(text) > 8500:
        raise Refusal("malformed-request")
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    if len(lines) not in (7, 8) or lines[0] != _HEADER:
        raise Refusal("malformed-request")
    names = (*_FIELDS, "Into", "Signature") if len(lines) == 8 else (*_FIELDS, "Signature")
    values = []
    for name, line in zip(names, lines[1:]):
        prefix = f"{name}: "
        if not line.startswith(prefix):
            raise Refusal("malformed-request")
        values.append(line[len(prefix):])
    request = Request(*values[:-1])
    body = _canonical(request)
    if not _MAC.fullmatch(values[-1]) or not hmac.compare_digest(values[-1], _seal(body, key, scope)):
        raise Refusal("invalid-signature")
    return request
