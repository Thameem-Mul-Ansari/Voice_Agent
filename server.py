import asyncio
import base64
import json
import logging
import os

from dotenv import load_dotenv
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response

from azure.core.credentials import AzureKeyCredential
from azure.ai.voicelive.aio import connect as voicelive_connect
from azure.ai.voicelive.models import (
    AzureStandardVoice,
    InputAudioFormat,
    Modality,
    OutputAudioFormat,
    RequestSession,
    ServerEventType,
    ServerVad,
)

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bridge")


# ---- Config -------------------------------------------------------------

def _require_env(name: str) -> str:
    """Read a required env var and fail loudly, right now, if it's missing
    OR blank. dotenv/os.environ happily returns "" for `KEY=""` in a .env
    file -- that does NOT raise a KeyError, so a blank-but-present value
    used to slip through and only blow up deep inside a call, with no
    obvious error. Better to refuse to start than to answer calls with a
    connection that was never going to work."""
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(
            f"Required environment variable {name} is missing or empty. "
            f"Set it in your .env file before starting the server."
        )
    return value


AZURE_ENDPOINT = _require_env("AZURE_VOICELIVE_ENDPOINT")
AZURE_API_KEY = _require_env("AZURE_VOICELIVE_API_KEY")
PUBLIC_BASE_URL = _require_env("PUBLIC_BASE_URL").rstrip("/")

MODEL = os.getenv("VOICELIVE_MODEL", "gpt-4o-realtime-preview")
VOICE_NAME = os.getenv("AGENT_VOICE", "en-IN-NeerjaNeural")
AGENT_INSTRUCTIONS = os.getenv(
    "AGENT_INSTRUCTIONS",
    "You are a helpful, concise voice assistant on a phone call. Keep replies short.",
)
GREETING = os.getenv("GREETING", "")

WS_HOST = PUBLIC_BASE_URL.split("://", 1)[-1]

log.info(
    "Config loaded: endpoint=%s model=%s voice=%s public_base_url=%s",
    AZURE_ENDPOINT, MODEL, VOICE_NAME, PUBLIC_BASE_URL,
)
if AZURE_ENDPOINT.startswith("wss://") or "/openai/realtime" in AZURE_ENDPOINT:
    log.warning(
        "AZURE_VOICELIVE_ENDPOINT looks like a full websocket URL. Recent "
        "SDK versions expect the bare Azure AI Foundry / Speech resource "
        "endpoint instead, e.g. https://<resource-name>.cognitiveservices.azure.com/ "
        "-- the connect() call builds the wss:// path, api-version, and "
        "model query param itself. If the agent connects but never speaks, "
        "try switching to that bare form."
    )
if not PUBLIC_BASE_URL.startswith("https://"):
    log.warning(
        "PUBLIC_BASE_URL doesn't start with https:// -- Vobiz needs a "
        "public https URL (e.g. your ngrok URL), not http or localhost."
    )

# Vobiz and VoiceLive both speak raw G.711 mu-law at 8kHz -> pass audio
# through untouched in both directions. This is the cheapest, lowest-latency
# path. Note these are two DIFFERENT wire formats, not one constant reused:
#
#   STREAM_CONTENT_TYPE   -> the <Stream contentType="..."> XML attribute.
#                            Vobiz's own examples declare this WITH the rate
#                            suffix, e.g. "audio/x-mulaw;rate=8000". This is
#                            what negotiates the INBOUND (caller -> us) format
#                            and is echoed back in the WS "start" event.
#
#   PLAYBACK_CONTENT_TYPE -> the "media.contentType" field on each outbound
#                            "playAudio" JSON message. Vobiz's docs show this
#                            as the bare MIME type with NO rate suffix; the
#                            rate is instead carried in the separate
#                            "media.sampleRate" field (SAMPLE_RATE below).
SAMPLE_RATE = 8000
STREAM_CONTENT_TYPE = f"audio/x-mulaw;rate={SAMPLE_RATE}"
PLAYBACK_CONTENT_TYPE = "audio/x-mulaw"

app = FastAPI()


# ---- 1. Answer webhook: tell Vobiz to open a media stream ----------------

@app.post("/answer")
async def answer(request: Request):
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Stream bidirectional="true" keepCallAlive="true" contentType="{STREAM_CONTENT_TYPE}">
    wss://{WS_HOST}/media-stream
  </Stream>
</Response>"""
    log.info("Answered call, handing off to wss://%s/media-stream", WS_HOST)
    return Response(content=xml, media_type="application/xml")


@app.post("/stream-status")
async def stream_status(request: Request):
    body = await request.body()
    log.info("Stream status callback: %s", body.decode(errors="ignore"))
    return {"ok": True}


# ---- 2. Media bridge: Vobiz WebSocket <-> Azure VoiceLive ----------------

@app.websocket("/media-stream")
async def media_stream(ws: WebSocket):
    await ws.accept()
    log.info("Vobiz media stream connected")

    stream_id: str | None = None
    send_lock = asyncio.Lock()

    async def send_to_vobiz(payload: dict):
        async with send_lock:
            await ws.send_text(json.dumps(payload))

    async def pump_voicelive_to_vobiz(conn):
        """Forward every VoiceLive server event that matters back to the call."""
        nonlocal stream_id
        async for event in conn:
            et = event.type

            if et == ServerEventType.RESPONSE_AUDIO_DELTA:
                if not stream_id:
                    continue
                delta = event.delta
                # SDK may hand back raw bytes or an already-base64 string
                # depending on version -- handle both defensively.
                payload = (
                    base64.b64encode(delta).decode("ascii")
                    if isinstance(delta, (bytes, bytearray))
                    else delta
                )
                await send_to_vobiz(
                    {
                        "event": "playAudio",
                        "streamId": stream_id,
                        "media": {
                            "contentType": PLAYBACK_CONTENT_TYPE,
                            "sampleRate": SAMPLE_RATE,
                            "payload": payload,
                        },
                    }
                )

            elif et == ServerEventType.INPUT_AUDIO_BUFFER_SPEECH_STARTED:
                # Caller started talking -> barge in: stop playback, cancel response.
                log.info("Caller started speaking - barging in")
                if stream_id:
                    await send_to_vobiz({"event": "clearAudio", "streamId": stream_id})
                try:
                    await conn.response.cancel()
                except Exception as exc:  # no active response to cancel, etc.
                    log.debug("response.cancel() no-op: %s", exc)

            elif et == ServerEventType.RESPONSE_DONE:
                log.debug("VoiceLive response complete")

            elif et == ServerEventType.ERROR:
                # Surface the actual server-side error text -- this is the
                # single most useful line when the agent goes silent for a
                # reason on VoiceLive's side (bad voice name, disallowed
                # model for the resource/region, malformed session, etc).
                log.error("VoiceLive error: %s", event.error)

            elif et == ServerEventType.SESSION_UPDATED:
                log.info("VoiceLive session ready (id=%s)", event.session.id)

    try:
        async with voicelive_connect(
            endpoint=AZURE_ENDPOINT,
            credential=AzureKeyCredential(AZURE_API_KEY),
            model=MODEL,
        ) as conn:
            log.info("Connected to Azure VoiceLive (model=%s)", MODEL)

            session = RequestSession(
                modalities=[Modality.TEXT, Modality.AUDIO],
                instructions=(
                    AGENT_INSTRUCTIONS
                    + (f" Start the call by saying: \"{GREETING}\"" if GREETING else "")
                ),
                input_audio_format=InputAudioFormat.G711_ULAW,
                output_audio_format=OutputAudioFormat.G711_ULAW,
                voice=AzureStandardVoice(name=VOICE_NAME, type="azure-standard"),
                turn_detection=ServerVad(
                    threshold=0.5, prefix_padding_ms=300, silence_duration_ms=500
                ),
            )
            await conn.session.update(session=session)

            pump_task = asyncio.create_task(pump_voicelive_to_vobiz(conn))

            try:
                while True:
                    raw = await ws.receive_text()
                    msg = json.loads(raw)
                    ev = msg.get("event")

                    if ev == "start":
                        stream_id = msg["start"]["streamId"]
                        log.info("Stream started (streamId=%s) - prompting greeting", stream_id)
                        # Kick the model off so it speaks first.
                        await conn.response.create()

                    elif ev == "media":
                        b64_audio = msg["media"]["payload"]
                        await conn.input_audio_buffer.append(audio=b64_audio)

                    elif ev == "playedStream":
                        log.debug("Checkpoint reached: %s", msg.get("name"))

                    elif ev == "clearedAudio":
                        log.debug("Vobiz confirmed queued audio cleared")

            except WebSocketDisconnect:
                log.info("Vobiz media stream disconnected (call ended)")
            finally:
                pump_task.cancel()
                try:
                    await pump_task
                except asyncio.CancelledError:
                    pass

    except WebSocketDisconnect:
        log.info("Vobiz media stream disconnected before VoiceLive connected")
    except Exception:
        # This used to fail silently: Vobiz's keepCallAlive="true" keeps the
        # phone call itself up even though this coroutine just died, so the
        # caller hears nothing and nothing looks obviously "wrong" -- the
        # call just never talks back. A bad AZURE_VOICELIVE_ENDPOINT shape,
        # an invalid/expired AZURE_VOICELIVE_API_KEY, a model not enabled
        # for this resource/region, or a missing `[aiohttp]` extra will all
        # land here. Check for this traceback first when debugging silence.
        log.exception("Azure VoiceLive session failed -- caller heard silence")
        try:
            await ws.close()
        except Exception:
            pass


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "server:app",
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", 8000)),
        log_level="info",
    )
