import asyncio
import base64
import json
import logging

from fastapi import WebSocket, WebSocketDisconnect
from azure.core.credentials import AzureKeyCredential
from azure.ai.voicelive.aio import connect as voicelive_connect
from azure.ai.voicelive.models import (
    AzureStandardVoice, FunctionCallOutputItem, InputAudioFormat, Modality,
    OutputAudioFormat, RequestSession, ServerEventType, ServerVad,
)

from app.config import settings
from app.services.agent_config import get_agent_config
from app.services.tools import TOOL_DEFINITIONS, execute_tool
from app.services.supabase_client import get_supabase
from app.services.guests import build_caller_context
from app.services.call_context import get_context

log = logging.getLogger("voice_bridge")

# Vobiz playAudio format — matches OutputAudioFormat.G711_ULAW below, so no
# resampling/transcoding is needed between Azure and the caller.
PLAYAUDIO_CONTENT_TYPE = "audio/x-mulaw"
PLAYAUDIO_SAMPLE_RATE = 8000


def _b64_payload(delta) -> str:
    """RESPONSE_AUDIO_DELTA.delta arrives as raw bytes from this SDK (it
    auto-decodes the wire's base64 for you). Vobiz needs it re-encoded as a
    base64 string. Defensive: pass str through unchanged in case a future
    SDK version stops auto-decoding."""
    if isinstance(delta, (bytes, bytearray)):
        return base64.b64encode(delta).decode("ascii")
    return delta


def _compose_instructions(base: str, caller_phone: str | None, ctx: dict) -> str:
    parts = [base, ""]
    if caller_phone:
        try:
            parts.append(build_caller_context(caller_phone))
        except Exception as exc:
            log.warning("caller context lookup failed: %s", exc)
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
        # Vobiz's <Stream> doesn't set a contentType attribute, so it defaults
        # to raw L16 (PCM16) @ 8kHz for INBOUND audio — confirmed directly from
        # a live call's `start` event: {"mediaFormat": {"encoding":
        # "audio/x-l16", "sampleRate": 8000}}. This must match what we tell
        # Azure to expect, or Azure decodes PCM samples as if they were
        # compressed mu-law and effectively hears noise.
        input_audio_format=InputAudioFormat.PCM16,
        input_audio_sampling_rate=8000,
        # Outbound playback format is independent and already confirmed
        # working (Vobiz accepts mu-law @ 8kHz for playAudio) — left as-is.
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
        "checkpoint_seq": 0,
        "audio_frames_out": 0,   # first-frame / total counter, for diagnostics
        "audio_frames_in": 0,
        "stream_id": None,  # Vobiz streamId — required on every playAudio/clearAudio/checkpoint command
    }
    # Vobiz sends `start` (with streamId) right after the socket opens. We must
    # not send playAudio before we have it, so the greeting waits on this.
    stream_ready = asyncio.Event()
    # Azure confirms session.update via a SESSION_UPDATED server event — sending
    # response.create() before that confirmation arrives can generate a response
    # against a not-yet-applied session (wrong/default voice, no audio modality),
    # producing a transcript with ZERO audio bytes. The greeting must wait for
    # this too, not just for Vobiz's stream to be ready.
    session_ready = asyncio.Event()
    log.info("Media stream connected (%s, %s)", provider.name, meta["direction"])

    instructions = _compose_instructions(cfg["instructions"], meta["caller_phone"], ctx)

    async def _send(payload: dict):
        """Guard every outbound WS send — one malformed frame should never
        take down the whole call."""
        try:
            await ws.send_text(json.dumps(payload))
        except Exception as exc:
            log.warning("Failed to send %s to Vobiz: %s", payload.get("event"), exc)

    try:
        async with voicelive_connect(
            endpoint=settings.azure_voicelive_endpoint,
            credential=AzureKeyCredential(settings.azure_voicelive_api_key),
            model=cfg["model"],
        ) as rt:
            log.info(
                "Connected to Azure VoiceLive (model=%s, endpoint=%s)",
                cfg["model"], settings.azure_voicelive_endpoint,
            )
            session = _build_session(cfg, instructions)
            await rt.session.update(session=session)
            log.info(
                "Azure VoiceLive session.update sent (voice=%s, in=%s@%sHz, out=%s)",
                cfg.get("voice"), session.input_audio_format,
                session.input_audio_sampling_rate, session.output_audio_format,
            )

            async def telephony_to_azure():
                try:
                    while True:
                        raw = await ws.receive_text()
                        msg = json.loads(raw)
                        event = msg.get("event") or msg.get("type")
                        if event in ("media", "audio"):
                            payload = (msg.get("media") or {}).get("payload") or msg.get("audio")
                            if payload:
                                meta["audio_frames_in"] += 1
                                if meta["audio_frames_in"] == 1:
                                    log.info("First inbound audio frame received from Vobiz")
                                await rt.input_audio_buffer.append(audio=payload)
                        elif event in ("start", "connected"):
                            # Log the raw start payload once — if Vobiz's schema
                            # ever differs from what we parse below, this is the
                            # single fastest way to spot it.
                            log.info("Vobiz '%s' event: %s", event, json.dumps(msg)[:800])
                            m = msg.get("start", {})
                            meta["from_number"] = meta["from_number"] or m.get("from") or msg.get("from")
                            meta["to_number"] = meta["to_number"] or m.get("to") or msg.get("to")
                            meta["stream_id"] = m.get("streamId") or msg.get("streamId")
                            if not meta["stream_id"]:
                                log.warning(
                                    "No streamId found in '%s' event — outbound "
                                    "playAudio will be silently dropped until this "
                                    "is set. Check the raw payload logged above "
                                    "against Vobiz's documented start-event schema.",
                                    event,
                                )
                            if not meta["caller_phone"]:
                                meta["caller_phone"] = meta["from_number"]
                            stream_ready.set()
                        elif event in ("stop", "disconnected"):
                            break
                except WebSocketDisconnect:
                    pass
                finally:
                    # Vobiz doesn't send an inbound `stop` on hangup — the socket
                    # just closes. Either way, don't leave the responder waiting.
                    stream_ready.set()

            async def azure_to_telephony():
                await stream_ready.wait()
                async for ev in rt:
                    t = ev.type

                    if t == ServerEventType.SESSION_UPDATED:
                        log.info("Azure session confirmed ready (session id=%s)",
                                 getattr(getattr(ev, "session", None), "id", None))
                        session_ready.set()

                    elif t == ServerEventType.RESPONSE_AUDIO_DELTA:
                        if not meta["stream_id"]:
                            log.warning(
                                "Got RESPONSE_AUDIO_DELTA from Azure but no Vobiz "
                                "streamId yet — dropping this audio frame."
                            )
                            continue
                        meta["audio_frames_out"] += 1
                        if meta["audio_frames_out"] == 1:
                            log.info(
                                "First audio frame from Azure -> forwarding to "
                                "Vobiz (stream_id=%s)", meta["stream_id"],
                            )
                        await _send({
                            "event": "playAudio",
                            "streamId": meta["stream_id"],
                            "media": {
                                "contentType": PLAYAUDIO_CONTENT_TYPE,
                                "sampleRate": PLAYAUDIO_SAMPLE_RATE,
                                "payload": _b64_payload(ev.delta),
                            },
                        })

                    elif t == ServerEventType.INPUT_AUDIO_BUFFER_SPEECH_STARTED:
                        # Caller started talking over the agent — stop the model
                        # generating more audio, and clear whatever's already
                        # queued for playback on Vobiz's side.
                        try:
                            await rt.response.cancel()
                        except Exception:
                            pass  # nothing in-flight to cancel — fine, ignore
                        if meta["stream_id"]:
                            await _send({"event": "clearAudio", "streamId": meta["stream_id"]})

                    elif t == ServerEventType.RESPONSE_AUDIO_TRANSCRIPT_DONE:
                        transcript.append({"role": "assistant", "text": ev.transcript})

                    elif t == ServerEventType.CONVERSATION_ITEM_INPUT_AUDIO_TRANSCRIPTION_COMPLETED:
                        transcript.append({"role": "user", "text": ev.transcript})

                    elif t == ServerEventType.RESPONSE_FUNCTION_CALL_ARGUMENTS_DONE:
                        try:
                            args = json.loads(ev.arguments or "{}")
                            result = await execute_tool(ev.name, args, ctx={
                                "caller_phone": meta["caller_phone"],
                                "language": meta["language"],
                            })
                            if result.get("transfer"):
                                meta["transferred"] = True
                                await _send({"event": "transfer", "number": result.get("transfer_number")})
                        except Exception:
                            log.exception("Tool call '%s' failed — telling the model instead of "
                                          "crashing the call", ev.name)
                            result = {"error": f"'{ev.name}' failed unexpectedly"}
                        await rt.conversation.item.create(item=FunctionCallOutputItem(
                            call_id=ev.call_id,
                            output=json.dumps(result),
                        ))
                        await rt.response.create()

                    elif t == ServerEventType.RESPONSE_DONE:
                        # This utterance's audio has fully finished generating —
                        # tell Vobiz so it can confirm once playback actually catches up.
                        if meta["stream_id"]:
                            meta["checkpoint_seq"] += 1
                            await _send({
                                "event": "checkpoint",
                                "streamId": meta["stream_id"],
                                "name": f"response-{meta['checkpoint_seq']}",
                            })
                        if meta["audio_frames_out"] == 0:
                            log.warning(
                                "RESPONSE_DONE fired but zero audio frames were "
                                "ever sent to Vobiz for this response — the model "
                                "produced no audio (check modalities/voice config, "
                                "or look for a preceding ERROR event)."
                            )

                    elif t == ServerEventType.ERROR:
                        log.error("VoiceLive error: %s", getattr(ev, "error", None))

            async def greet():
                await stream_ready.wait()
                await session_ready.wait()
                log.info("Triggering greeting via response.create() (session confirmed applied)")
                await rt.response.create()

            try:
                await asyncio.gather(telephony_to_azure(), azure_to_telephony(), greet())
            finally:
                log.info(
                    "Call ended (direction=%s): %d inbound audio frames, %d outbound "
                    "audio frames sent.", meta["direction"],
                    meta["audio_frames_in"], meta["audio_frames_out"],
                )
                await _finalise(sb, meta, transcript)
    except Exception:
        log.exception(
            "Azure VoiceLive session crashed for this call (direction=%s). "
            "Because Vobiz's <Stream keepCallAlive=\"true\"> keeps the phone "
            "call open regardless, this is the #1 cause of a call that "
            "connects but is completely silent. Check the traceback above "
            "for the real error (auth, endpoint, region, model deployment, "
            "or SDK/enum mismatch).", meta.get("direction"),
        )
        raise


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
        if meta.get("callback_id"):
            sb.table("callbacks").update({"status": "completed"}).eq("id", meta["callback_id"]).execute()
        if meta.get("campaign_row_id"):
            sb.table("campaign_calls").update({"status": "completed"}).eq("id", meta["campaign_row_id"]).execute()
    except Exception as exc:
        log.warning("Failed to persist call: %s", exc)
