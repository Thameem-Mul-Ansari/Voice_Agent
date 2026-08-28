"""Scheduled outbound-call campaigns from an uploaded Excel/CSV file.

Expected columns (case-insensitive, flexible names):
  phone / number / mobile      -> required
  name / guest                 -> optional
  script / message / talk /
      what_to_talk / notes      -> what the agent should talk about
  time / scheduled_at / when /
      call_time / datetime      -> when to call (ISO, 'YYYY-MM-DD HH:MM', etc.)
  language / lang               -> optional preferred language
"""
import io
import uuid
from datetime import datetime, timezone

import pandas as pd
from dateutil import parser as dateparser  # provided via pandas' dep
from fastapi import APIRouter, UploadFile, File, HTTPException
from pydantic import BaseModel

from app.services.supabase_client import get_supabase
from app.services.guests import normalize_phone

router = APIRouter()

PHONE_KEYS = ["phone", "number", "mobile", "phone_number", "contact"]
NAME_KEYS = ["name", "guest", "guest_name", "customer"]
SCRIPT_KEYS = ["script", "message", "talk", "what_to_talk", "whattotalk", "notes", "purpose", "reason"]
TIME_KEYS = ["time", "scheduled_at", "when", "call_time", "datetime", "date_time", "schedule"]
LANG_KEYS = ["language", "lang", "preferred_language"]


def _pick(row: dict, keys: list[str]):
    norm = {str(k).strip().lower().replace(" ", "_"): v for k, v in row.items()}
    for k in keys:
        if k in norm and pd.notna(norm[k]):
            return norm[k]
    return None


def _parse_time(val) -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return datetime.now(timezone.utc).isoformat()
    if isinstance(val, (datetime, pd.Timestamp)):
        dt = pd.Timestamp(val).to_pydatetime()
    else:
        try:
            dt = dateparser.parse(str(val))
        except Exception:
            dt = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


@router.post("/api/campaigns/upload")
async def upload_campaign(file: UploadFile = File(...)):
    raw = await file.read()
    name = (file.filename or "").lower()
    try:
        if name.endswith(".csv"):
            df = pd.read_csv(io.BytesIO(raw))
        else:
            df = pd.read_excel(io.BytesIO(raw))  # openpyxl
    except Exception as exc:
        raise HTTPException(400, f"Could not read file: {exc}")

    sb = get_supabase()
    batch_id = str(uuid.uuid4())
    rows, skipped = [], 0
    for _, r in df.iterrows():
        d = r.to_dict()
        phone = _pick(d, PHONE_KEYS)
        if not phone:
            skipped += 1
            continue
        rows.append({
            "id": str(uuid.uuid4()),
            "batch_id": batch_id,
            "phone": normalize_phone(str(phone)),
            "name": (str(_pick(d, NAME_KEYS)) if _pick(d, NAME_KEYS) else None),
            "script": (str(_pick(d, SCRIPT_KEYS)) if _pick(d, SCRIPT_KEYS) else "Courtesy call"),
            "language": (str(_pick(d, LANG_KEYS)) if _pick(d, LANG_KEYS) else None),
            "scheduled_at": _parse_time(_pick(d, TIME_KEYS)),
            "status": "pending",
            "source": file.filename,
        })

    if rows:
        sb.table("campaign_calls").insert(rows).execute()
    return {"batch_id": batch_id, "scheduled": len(rows), "skipped": skipped}


class CampaignRow(BaseModel):
    phone: str
    name: str | None = None
    script: str | None = None
    scheduled_at: str | None = None


@router.get("/api/campaigns")
async def list_campaigns():
    sb = get_supabase()
    return (
        sb.table("campaign_calls").select("*")
        .order("scheduled_at", desc=False).limit(500).execute().data
    )


@router.post("/api/campaigns")
async def add_campaign_row(row: CampaignRow):
    sb = get_supabase()
    item = {
        "id": str(uuid.uuid4()), "batch_id": "manual",
        "phone": normalize_phone(row.phone), "name": row.name,
        "script": row.script or "Courtesy call",
        "scheduled_at": _parse_time(row.scheduled_at),
        "status": "pending", "source": "manual",
    }
    sb.table("campaign_calls").insert(item).execute()
    return item


@router.delete("/api/campaigns/{row_id}")
async def delete_campaign_row(row_id: str):
    sb = get_supabase()
    sb.table("campaign_calls").delete().eq("id", row_id).execute()
    return {"deleted": row_id}
