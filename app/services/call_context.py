"""In-memory call-context registry.

When we start an OUTBOUND call we stash the target's phone, name, direction and
the reason/talking-points under a short ctx id. The /answer webhook and the
media bridge read it back so the agent knows who it's calling and why.
For inbound calls we register context keyed by the caller's number on the fly.
"""
import uuid
import time

_STORE: dict[str, dict] = {}
_TTL_SECONDS = 60 * 60  # 1 hour


def _gc():
    now = time.time()
    for k in [k for k, v in _STORE.items() if now - v.get("_ts", now) > _TTL_SECONDS]:
        _STORE.pop(k, None)


def create_context(**data) -> str:
    _gc()
    ctx_id = uuid.uuid4().hex[:12]
    data["_ts"] = time.time()
    _STORE[ctx_id] = data
    return ctx_id


def get_context(ctx_id: str | None) -> dict:
    if not ctx_id:
        return {}
    return _STORE.get(ctx_id, {})


def pop_context(ctx_id: str | None) -> dict:
    if not ctx_id:
        return {}
    return _STORE.pop(ctx_id, {})
