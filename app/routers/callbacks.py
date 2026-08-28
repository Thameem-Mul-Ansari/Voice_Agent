"""Callback management (agent-scheduled 'call me back in N minutes')."""
import uuid
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter
from pydantic import BaseModel

from app.services.supabase_client import get_supabase
from app.services.guests import normalize_phone

router = APIRouter()


class CallbackIn(BaseModel):
    phone: str
    name: str | None = None
    minutes_from_now: int = 15
    reason: str | None = None


@router.get("/api/callbacks")
async def list_callbacks():
    sb = get_supabase()
    return (
        sb.table("callbacks").select("*")
        .order("due_at", desc=False).limit(200).execute().data
    )


@router.post("/api/callbacks")
async def create_callback(body: CallbackIn):
    sb = get_supabase()
    due = datetime.now(timezone.utc) + timedelta(minutes=body.minutes_from_now)
    row = {
        "id": str(uuid.uuid4()), "phone": normalize_phone(body.phone),
        "name": body.name, "reason": body.reason or "Requested callback",
        "due_at": due.isoformat(), "status": "pending", "source": "manual",
    }
    sb.table("callbacks").insert(row).execute()
    return row


@router.delete("/api/callbacks/{cb_id}")
async def cancel_callback(cb_id: str):
    sb = get_supabase()
    sb.table("callbacks").update({"status": "cancelled"}).eq("id", cb_id).execute()
    return {"cancelled": cb_id}
