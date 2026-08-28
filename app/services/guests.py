"""Guest identification + normalization.

Used to recognise returning callers: when a call comes in we look up the
caller's phone number in `guests` (and their past `bookings`) so the voice
agent can greet them by name and reference their history.
"""
import phonenumbers
from app.config import settings
from app.services.supabase_client import get_supabase


def normalize_phone(raw: str) -> str:
    """Best-effort E.164 normalization. Falls back to digits with a +."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    try:
        region = settings.default_country or "IN"
        num = phonenumbers.parse(raw, None if raw.startswith("+") else region)
        return phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164)
    except Exception:
        digits = "".join(ch for ch in raw if ch.isdigit())
        return ("+" + digits) if digits else raw


def lookup_guest(phone: str) -> dict | None:
    """Return the guest profile + recent bookings for a phone number, or None."""
    sb = get_supabase()
    e164 = normalize_phone(phone)
    if not e164:
        return None

    g = sb.table("guests").select("*").eq("phone", e164).limit(1).execute()
    guest = g.data[0] if g.data else None

    bookings = (
        sb.table("bookings")
        .select("booking_ref,room_type,check_in,check_out,status")
        .eq("phone", e164)
        .order("created_at", desc=True)
        .limit(5)
        .execute()
        .data
        or []
    )

    if not guest and not bookings:
        return None

    return {
        "known": True,
        "phone": e164,
        "name": (guest or {}).get("name"),
        "vip": (guest or {}).get("vip", False),
        "language": (guest or {}).get("language"),
        "total_stays": (guest or {}).get("total_stays", len(bookings)),
        "recent_bookings": bookings,
        "last_booking": bookings[0] if bookings else None,
    }


def upsert_guest(phone: str, name: str | None = None, language: str | None = None) -> dict:
    """Create or update a guest profile (called after a booking)."""
    sb = get_supabase()
    e164 = normalize_phone(phone)
    existing = sb.table("guests").select("*").eq("phone", e164).limit(1).execute()
    if existing.data:
        patch = {}
        if name:
            patch["name"] = name
        if language:
            patch["language"] = language
        patch["total_stays"] = (existing.data[0].get("total_stays") or 0) + 1
        sb.table("guests").update(patch).eq("phone", e164).execute()
        return {**existing.data[0], **patch}
    row = {"phone": e164, "name": name, "language": language, "total_stays": 1}
    sb.table("guests").insert(row).execute()
    return row


def build_caller_context(phone: str) -> str:
    """Human-readable context string injected into the agent's instructions."""
    guest = lookup_guest(phone)
    if not guest:
        return (
            "CALLER CONTEXT: This is a NEW or unrecognised caller. "
            "Greet them warmly as a first-time guest and ask how you can help."
        )
    name = guest.get("name") or "our returning guest"
    last = guest.get("last_booking")
    parts = [
        f"CALLER CONTEXT: This is a RETURNING guest named {name}.",
        f"They have {guest.get('total_stays', 1)} stay(s) with us.",
    ]
    if guest.get("vip"):
        parts.append("They are a VIP — be extra attentive.")
    if last:
        parts.append(
            f"Their most recent booking was {last.get('room_type')} "
            f"({last.get('check_in')} to {last.get('check_out')}, "
            f"status: {last.get('status')}, ref {last.get('booking_ref')})."
        )
    parts.append(
        f"Greet them BY NAME ({name}) at the start of the call and, if relevant, "
        "reference their history. If they prefer a language, use it."
    )
    return " ".join(parts)
