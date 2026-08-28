"""Telephony routes: outbound call trigger, answer webhook, media-stream bridge."""
from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import Response
from pydantic import BaseModel

from app.config import settings
from app.providers.twilio_sip import get_provider
from app.services.voice_bridge import bridge
from app.services.call_context import create_context, get_context
from app.services.guests import lookup_guest, normalize_phone

router = APIRouter()
provider = get_provider()
WS_HOST = settings.public_base_url.split("://", 1)[-1]


class OutboundCall(BaseModel):
    to: str
    name: str | None = None
    reason: str | None = None


@router.post("/api/calls/outbound")
async def outbound_call(body: OutboundCall):
    """Dashboard: enter a number + click Call. Places an outbound call and the
    voice agent speaks, greeting a known guest by name."""
    phone = normalize_phone(body.to)
    name = body.name
    if not name:
        g = lookup_guest(phone)
        name = (g or {}).get("name") if g else None
    ctx_id = create_context(
        direction="outbound", to_number=phone, caller_phone=phone,
        name=name, reason=body.reason or "a courtesy call from Carlton Hotels",
    )
    result = provider.place_call(phone, context_id=ctx_id)
    return {"ok": True, "phone": phone, "context_id": ctx_id, "provider_response": result}


@router.post("/answer")
async def answer(request: Request):
    """Telephony answer webhook. ?ctx=<id> is present for outbound calls."""
    ctx_id = request.query_params.get("ctx")
    return Response(content=provider.answer_xml(WS_HOST, ctx_id), media_type="application/xml")


@router.post("/stream-status")
async def stream_status(request: Request):
    return {"ok": True}


@router.websocket("/media-stream")
async def media_stream(ws: WebSocket):
    ctx_id = ws.query_params.get("ctx")
    await bridge(ws, provider, ctx_id)
