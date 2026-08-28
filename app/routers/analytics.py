"""Analytics endpoints (KPIs, timeseries, outcomes, languages)."""
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter
from app.services.supabase_client import get_supabase

router = APIRouter()

OUTCOME_COLORS = {"booked": "#10b981", "info": "#6366f1",
                  "transferred": "#f59e0b", "cancelled": "#f43f5e"}
LANG_COLORS = ["#6366f1", "#8b5cf6", "#06b6d4", "#ec4899", "#10b981", "#f59e0b"]


@router.get("/kpis")
async def kpis():
    sb = get_supabase()
    calls = sb.table("calls").select("*").execute().data or []
    bookings = sb.table("bookings").select("*").execute().data or []
    inbound = [c for c in calls if c.get("direction") == "inbound"]
    outbound = [c for c in calls if c.get("direction") == "outbound"]
    transferred = [c for c in calls if c.get("transferred")]
    durations = [c.get("duration_sec") or 0 for c in calls]
    avg = int(sum(durations) / len(durations)) if durations else 0
    return {
        "total_calls": len(calls), "inbound": len(inbound), "outbound": len(outbound),
        "bookings": len(bookings), "transfers": len(transferred),
        "conversion": round(len(bookings) / len(calls) * 100, 1) if calls else 0,
        "avg_duration": avg,
    }


@router.get("/timeseries")
async def timeseries(days: int = 7):
    sb = get_supabase()
    calls = sb.table("calls").select("created_at,direction").execute().data or []
    buckets = {}
    for i in range(days - 1, -1, -1):
        d = (datetime.now(timezone.utc) - timedelta(days=i)).strftime("%Y-%m-%d")
        buckets[d] = {"date": d[5:], "inbound": 0, "outbound": 0}
    for c in calls:
        d = (c.get("created_at") or "")[:10]
        if d in buckets:
            buckets[d][c.get("direction", "inbound")] = buckets[d].get(c.get("direction", "inbound"), 0) + 1
    return list(buckets.values())


@router.get("/outcomes")
async def outcomes():
    sb = get_supabase()
    calls = sb.table("calls").select("outcome").execute().data or []
    counts: dict[str, int] = {}
    for c in calls:
        o = c.get("outcome") or "info"
        counts[o] = counts.get(o, 0) + 1
    return [{"name": k.capitalize(), "value": v, "color": OUTCOME_COLORS.get(k, "#6366f1")}
            for k, v in counts.items()]


@router.get("/languages")
async def languages():
    sb = get_supabase()
    calls = sb.table("calls").select("language").execute().data or []
    counts: dict[str, int] = {}
    for c in calls:
        lang = c.get("language") or "Unknown"
        counts[lang] = counts.get(lang, 0) + 1
    total = sum(counts.values()) or 1
    out = []
    for i, (k, v) in enumerate(counts.items()):
        out.append({"name": k, "value": round(v / total * 100), "color": LANG_COLORS[i % len(LANG_COLORS)]})
    return out
