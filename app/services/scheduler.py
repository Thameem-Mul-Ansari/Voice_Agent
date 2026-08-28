"""Background scheduler.

Every 30s it looks for:
  - `callbacks`      that are due (agent-requested "call me in 15 mins")
  - `campaign_calls` that are due (from an uploaded Excel schedule)
and places the outbound call, injecting the right talking-points so the
voice agent knows who it's calling and why.
"""
import logging
from datetime import datetime, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.services.supabase_client import get_supabase
from app.services.call_context import create_context
from app.services.guests import lookup_guest
from app.providers.twilio_sip import get_provider

log = logging.getLogger("scheduler")
_scheduler: AsyncIOScheduler | None = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dial(phone: str, name: str, reason: str, *, callback_id=None, campaign_row_id=None) -> bool:
    """Place a single outbound call with context. Returns True on success."""
    provider = get_provider()
    # Enrich with guest name if we recognise the number.
    if not name:
        g = lookup_guest(phone)
        name = (g or {}).get("name") if g else None
    ctx_id = create_context(
        direction="outbound",
        to_number=phone,
        caller_phone=phone,
        name=name,
        reason=reason,
        callback_id=callback_id,
        campaign_row_id=campaign_row_id,
    )
    try:
        provider.place_call(phone, context_id=ctx_id)
        return True
    except Exception as exc:
        log.error("Outbound dial failed for %s: %s", phone, exc)
        return False


def _process_callbacks():
    sb = get_supabase()
    try:
        due = (
            sb.table("callbacks")
            .select("*")
            .eq("status", "pending")
            .lte("due_at", _now_iso())
            .limit(10)
            .execute()
            .data
            or []
        )
    except Exception as exc:
        log.warning("callbacks poll failed: %s", exc)
        return
    for cb in due:
        sb.table("callbacks").update({"status": "dialing"}).eq("id", cb["id"]).execute()
        ok = _dial(cb["phone"], cb.get("name"), cb.get("reason") or "Requested callback",
                   callback_id=cb["id"])
        sb.table("callbacks").update({"status": "dialing" if ok else "failed"}).eq("id", cb["id"]).execute()


def _process_campaigns():
    sb = get_supabase()
    try:
        due = (
            sb.table("campaign_calls")
            .select("*")
            .eq("status", "pending")
            .lte("scheduled_at", _now_iso())
            .limit(10)
            .execute()
            .data
            or []
        )
    except Exception as exc:
        log.warning("campaign poll failed: %s", exc)
        return
    for row in due:
        sb.table("campaign_calls").update({"status": "dialing"}).eq("id", row["id"]).execute()
        ok = _dial(row["phone"], row.get("name"), row.get("script") or "Courtesy call",
                   campaign_row_id=row["id"])
        sb.table("campaign_calls").update({"status": "dialing" if ok else "failed"}).eq("id", row["id"]).execute()


def _tick():
    _process_callbacks()
    _process_campaigns()


def start_scheduler():
    global _scheduler
    if _scheduler:
        return
    _scheduler = AsyncIOScheduler(timezone="UTC")
    _scheduler.add_job(_tick, "interval", seconds=30, id="dialer", max_instances=1)
    _scheduler.start()
    log.info("Scheduler started (callbacks + campaigns, every 30s)")


def shutdown_scheduler():
    global _scheduler
    if _scheduler:
        _scheduler.shutdown(wait=False)
        _scheduler = None
