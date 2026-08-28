"""Media bridge: telephony mu-law 8k <-> Azure VoiceLive gpt-realtime.

- Injects RETURNING-CALLER context (name + history) into the agent instructions.
- Injects OUTBOUND campaign/callback talking-points.
- Handles server-side tool calls, human transfer and call logging.
Built on the same connect() pattern as the original server.py.
"""
import asyncio
import json
import logging

from fastapi import WebSocket, WebSocketDisconnect
from azure.core.credentials import AzureKeyCredential
from azure.ai.voicelive.aio import connect as voicelive_connect
from azure.ai.voicelive.models import (
    AzureStandardVoice, InputAudioFormat, Modality, OutputAudioFormat,
    RequestSession, ServerEventType, ServerVad,
)

from app.config import settings
from app.services.agent_config import get_agent_config
from app.services.tools import TOOL_DEFINITIONS, execute_tool
from app.services.supabase_client import get_supabase
from app.services.guests import build_caller_context
from app.services.call_context import get_context

log = logging.getLogger("voice_bridge")


def _compose_instructions(base: str, caller_phone: str | None, ctx: dict) -> str:
    parts = [base, ""]
    # Returning-caller recognition (works for inbound; for outbound we already know them).
    if caller_phone:
        try:
            parts.append(build_caller_context(caller_phone))
        except Exception as exc:
            log.warning("caller context lookup failed: %s", exc)
    # Outbound talking-points (campaign / callback / review call).
    if ctx.get("direction") == "outbound":
        who = ctx.get("name") or "the guest"
        reason = ctx.get("reason") or "a courtesy call"
        parts.append(
            f"OUTBOUND CALL: You are calling {who}. Purpose: {reason}. "
            "Open by greeting them by name, state you're calling from Carlton Hotels, "
            "and briefly explain why you're calling. Be respectful of their time."
        )
    return "\n".join(p for p in parts if p is not None)


def _build_session(cfg: dict, instructions: str) -> RequestSession:
    return RequestSession(
        modalities=[Modality.TEXT, Modality.AUDIO],
        instructions=instructions,
        voice=AzureStandardVoice(name=cfg["voice"], type=cfg.get("voice_type", "azure-standard")),
        input_audio_format=InputAudioFormat.G711_ULAW,
        output_audio_format=OutputAudioFormat.G711_ULAW,
        turn_detection=ServerVad(threshold=0.5, prefix_padding_ms=300, silence_duration_ms=500),
        tools=TOOL_DEFINITIONS,
        temperature=cfg.get("temperature", 0.7),
    )


async def bridge(ws: WebSocket, provider, ctx_id: str | None = None):
    await ws.accept()
    cfg = get_agent_config()
    sb = get_supabase()
    ctx = get_context(ctx_id)

    transcript: list[dict] = []
    meta = {
        "provider": provider.name,
        "direction": ctx.get("direction", "inbound"),
        "from_number": ctx.get("from_number"),
        "to_number": ctx.get("to_number"),
        "caller_phone": ctx.get("caller_phone") or ctx.get("to_number") or ctx.get("from_number"),
        "language": None,
        "transferred": False,
        "callback_id": ctx.get("callback_id"),
        "campaign_row_id": ctx.get("campaign_row_id"),
    }
    log.info("Media stream connected (%s, %s)", provider.name, meta["direction"])

    instructions = _compose_instructions(cfg["instructions"], meta["caller_phone"], ctx)

    async with voicelive_connect(
        endpoint=settings.azure_voicelive_endpoint,
        credential=AzureKeyCredential(settings.azure_voicelive_api_key),
        model=cfg["model"],
    ) as rt:
        await rt.session.update(session=_build_session(cfg, instructions))
        await rt.response.create()  # greeting

        async def telephony_to_azure():
            try:
                while True:
                    raw = await ws.receive_text()
                    msg = json.loads(raw)
                    event = msg.get("event") or msg.get("type")
                    if event in ("media", "audio"):
                        payload = (msg.get("media") or {}).get("payload") or msg.get("audio")
                        if payload:
                            await rt.input_audio_buffer.append(audio=payload)
                    elif event in ("start", "connected"):
                        m = msg.get("start", {})
                        meta["from_number"] = meta["from_number"] or m.get("from") or msg.get("from")
                        meta["to_number"] = meta["to_number"] or m.get("to") or msg.get("to")
                        if not meta["caller_phone"]:
                            meta["caller_phone"] = meta["from_number"]
                    elif event in ("stop", "disconnected"):
                        break
            except WebSocketDisconnect:
                pass

        async def azure_to_telephony():
            async for ev in rt:
                t = ev.type
                if t == ServerEventType.RESPONSE_AUDIO_DELTA:
                    await ws.send_text(json.dumps({"event": "media", "media": {"payload": ev.delta}}))
                elif t == ServerEventType.RESPONSE_AUDIO_TRANSCRIPT_DONE:
                    transcript.append({"role": "assistant", "text": ev.transcript})
                elif t == ServerEventType.CONVERSATION_ITEM_INPUT_AUDIO_TRANSCRIPTION_COMPLETED:
                    transcript.append({"role": "user", "text": ev.transcript})
                elif t == ServerEventType.RESPONSE_FUNCTION_CALL_ARGUMENTS_DONE:
                    args = json.loads(ev.arguments or "{}")
                    result = await execute_tool(ev.name, args, ctx={
                        "caller_phone": meta["caller_phone"],
                        "language": meta["language"],
                    })
                    if result.get("transfer"):
                        meta["transferred"] = True
                        await ws.send_text(json.dumps(
                            {"event": "transfer", "number": result.get("transfer_number")}))
                    await rt.conversation.item.create(item={
                        "type": "function_call_output", "call_id": ev.call_id,
                        "output": json.dumps(result)})
                    await rt.response.create()
                elif t == ServerEventType.ERROR:
                    log.error("VoiceLive error: %s", getattr(ev, "error", None))

        try:
            await asyncio.gather(telephony_to_azure(), azure_to_telephony())
        finally:
            await _finalise(sb, meta, transcript)


async def _finalise(sb, meta, transcript):
    try:
        full = " ".join(x["text"] for x in transcript if x.get("text"))
        sb.table("calls").insert({
            "provider": meta["provider"], "direction": meta["direction"],
            "from_number": meta["from_number"], "to_number": meta["to_number"],
            "language": meta["language"], "transcript": transcript,
            "summary": full[:400],
            "outcome": "transferred" if meta["transferred"] else "info",
            "transferred": meta["transferred"],
        }).execute()
        # Mark callback / campaign row as completed if this call fulfilled one.
        if meta.get("callback_id"):
            sb.table("callbacks").update({"status": "completed"}).eq("id", meta["callback_id"]).execute()
        if meta.get("campaign_row_id"):
            sb.table("campaign_calls").update({"status": "completed"}).eq("id", meta["campaign_row_id"]).execute()
    except Exception as exc:
        log.warning("Failed to persist call: %s", exc)
