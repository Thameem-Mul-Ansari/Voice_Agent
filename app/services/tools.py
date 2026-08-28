"""
Function-calling skills for the gpt-realtime voice agent.

Room types, prices, offers and policies are answered from the SCRAPED KB (RAG).
Bookings + guest profiles are persisted to Supabase, so a returning caller is
recognised on their next call. `schedule_callback` lets the agent honour a
caller's "call me back in 10-15 minutes" request.
"""
import uuid
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.services.supabase_client import get_supabase
from app.services.vector_store import search_kb
from app.services.tourist_spots import nearby_attractions
from app.services.guests import upsert_guest, normalize_phone

AMENITIES = ["Airport pickup", "Spa & wellness access", "Breakfast buffet",
             "Late checkout", "Rooftop pool", "Business lounge"]


# ---- Tool schema advertised to the realtime model ----------------------
TOOL_DEFINITIONS = [
    {"type": "function", "name": "search_knowledge_base",
     "description": "Look up room types, prices, offers, discounts, policies or any FAQ from Carlton Hotels' scraped knowledge base. Use this for ANY factual hotel question.",
     "parameters": {"type": "object",
        "properties": {"query": {"type": "string"}}, "required": ["query"]}},

    {"type": "function", "name": "book_room",
     "description": "Record a confirmed room booking. After confirming, upsell amenities.",
     "parameters": {"type": "object", "properties": {
        "guest_name": {"type": "string"}, "phone": {"type": "string"},
        "room_type": {"type": "string"}, "check_in": {"type": "string", "description": "YYYY-MM-DD"},
        "check_out": {"type": "string", "description": "YYYY-MM-DD"},
        "guests": {"type": "integer"}, "add_ons": {"type": "array", "items": {"type": "string"}}},
        "required": ["guest_name", "phone", "room_type", "check_in", "check_out"]}},

    {"type": "function", "name": "cancel_booking",
     "description": "Cancel a booking by reference. This transfers the call to a human agent.",
     "parameters": {"type": "object",
        "properties": {"booking_ref": {"type": "string"}}, "required": ["booking_ref"]}},

    {"type": "function", "name": "reschedule_booking",
     "description": "Change the dates of an existing booking.",
     "parameters": {"type": "object", "properties": {
        "booking_ref": {"type": "string"}, "new_check_in": {"type": "string"},
        "new_check_out": {"type": "string"}},
        "required": ["booking_ref", "new_check_in", "new_check_out"]}},

    {"type": "function", "name": "get_nearby_attractions",
     "description": "Nearby tourist attractions / points of interest around the hotel.",
     "parameters": {"type": "object", "properties": {}}},

    {"type": "function", "name": "list_amenities",
     "description": "Premium amenities the guest can add (upsell / cross-sell).",
     "parameters": {"type": "object", "properties": {}}},

    {"type": "function", "name": "schedule_callback",
     "description": "When the caller asks to be called back later (e.g. 'call me in 15 minutes'), schedule an automated outbound callback. Provide minutes_from_now.",
     "parameters": {"type": "object", "properties": {
        "phone": {"type": "string", "description": "Number to call back (default: the caller's number)"},
        "name": {"type": "string"},
        "minutes_from_now": {"type": "integer", "description": "Delay in minutes, e.g. 15"},
        "reason": {"type": "string", "description": "What to talk about on the callback"}},
        "required": ["minutes_from_now"]}},
]


def _nights(a, b):
    try:
        return max((datetime.strptime(b, "%Y-%m-%d") - datetime.strptime(a, "%Y-%m-%d")).days, 1)
    except Exception:
        return 1


# ---- Tool implementations ---------------------------------------------
async def search_knowledge_base(query: str) -> dict:
    hits = search_kb(query, top_k=4)
    return {"answer_context": "\n".join(h.get("content", "") for h in hits)[:2000],
            "sources": [h.get("source_url") for h in hits]}


async def book_room(guest_name, phone, room_type, check_in, check_out,
                    guests=1, add_ons=None, _lang=None) -> dict:
    sb = get_supabase()
    ref = "CH-" + uuid.uuid4().hex[:8].upper()
    e164 = normalize_phone(phone)
    sb.table("bookings").insert({
        "booking_ref": ref, "guest_name": guest_name, "phone": e164,
        "room_type": room_type, "check_in": check_in, "check_out": check_out,
        "guests": guests, "add_ons": add_ons or [], "status": "confirmed",
    }).execute()
    # Remember this guest so we recognise them next time they call.
    try:
        upsert_guest(e164, name=guest_name, language=_lang)
    except Exception:
        pass
    return {"booking_ref": ref, "confirmed": True,
            "nights": _nights(check_in, check_out),
            "upsell_prompt": "Would you like to add airport pickup, breakfast, or spa access?",
            "amenities_available": AMENITIES}


async def cancel_booking(booking_ref: str) -> dict:
    sb = get_supabase()
    sb.table("bookings").update({"status": "cancelling"}).eq("booking_ref", booking_ref).execute()
    return {"transfer": True, "transfer_number": settings.human_agent_number,
            "message": "Connecting you to a human agent to complete the cancellation."}


async def reschedule_booking(booking_ref, new_check_in, new_check_out) -> dict:
    sb = get_supabase()
    sb.table("bookings").update({
        "check_in": new_check_in, "check_out": new_check_out, "status": "rescheduled",
    }).eq("booking_ref", booking_ref).execute()
    return {"rescheduled": True, "booking_ref": booking_ref}


async def get_nearby_attractions() -> dict:
    return {"attractions": await nearby_attractions()}


async def list_amenities() -> dict:
    return {"amenities": AMENITIES}


async def schedule_callback(minutes_from_now, phone=None, name=None, reason=None,
                            _caller_phone=None) -> dict:
    """Persist a callback; the scheduler service polls due callbacks and dials them."""
    sb = get_supabase()
    target = normalize_phone(phone or _caller_phone or "")
    if not target:
        return {"error": "No phone number available for the callback."}
    due = datetime.now(timezone.utc) + timedelta(minutes=int(minutes_from_now))
    row = {
        "id": str(uuid.uuid4()),
        "phone": target,
        "name": name,
        "reason": reason or "Requested callback",
        "due_at": due.isoformat(),
        "status": "pending",
        "source": "agent",
    }
    sb.table("callbacks").insert(row).execute()
    return {"scheduled": True, "phone": target,
            "in_minutes": int(minutes_from_now),
            "message": f"I'll call you back in about {int(minutes_from_now)} minutes."}


# ---- Dispatcher used by the realtime bridge ---------------------------
DISPATCH = {
    "search_knowledge_base": search_knowledge_base,
    "book_room": book_room,
    "cancel_booking": cancel_booking,
    "reschedule_booking": reschedule_booking,
    "get_nearby_attractions": get_nearby_attractions,
    "list_amenities": list_amenities,
    "schedule_callback": schedule_callback,
}


async def execute_tool(name: str, arguments: dict, ctx: dict | None = None) -> dict:
    """ctx carries call metadata (caller phone, language) for tools that need it."""
    fn = DISPATCH.get(name)
    if not fn:
        return {"error": f"Unknown tool '{name}'"}
    args = dict(arguments or {})
    ctx = ctx or {}
    # Inject caller context for tools that support it.
    if name == "schedule_callback":
        args.setdefault("_caller_phone", ctx.get("caller_phone"))
    if name == "book_room":
        args["_lang"] = ctx.get("language")
        args.setdefault("phone", ctx.get("caller_phone") or "")
    try:
        return await fn(**args)
    except TypeError as exc:
        return {"error": f"Bad arguments for {name}: {exc}"}
    except Exception as exc:  # noqa
        return {"error": str(exc)}
