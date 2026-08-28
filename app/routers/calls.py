"""Call history endpoints."""
from datetime import datetime, timezone
from fastapi import APIRouter
from app.services.supabase_client import get_supabase

router = APIRouter()


@router.get("/")
async def list_calls(limit: int = 100):
    sb = get_supabase()
    return sb.table("calls").select("*").order("created_at", desc=True).limit(limit).execute().data


@router.get("/today")
async def today():
    sb = get_supabase()
    start = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return sb.table("calls").select("*").gte("created_at", start).order("created_at", desc=True).execute().data
