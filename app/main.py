"""Carlton Hotels Voice Platform — FastAPI entrypoint."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import telephony, knowledge, calls, analytics, agent, campaigns, callbacks
from app.services.scheduler import start_scheduler, shutdown_scheduler

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("main")


logging.getLogger("httpx").setLevel(logging.WARNING)

logging.getLogger("apscheduler").setLevel(logging.WARNING)

logging.getLogger("hpack").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Start the background dialer (callbacks + scheduled campaigns).
    try:
        start_scheduler()
    except Exception as exc:
        log.warning("Scheduler not started: %s", exc)
    yield
    shutdown_scheduler()


app = FastAPI(title="Carlton Hotels Voice Platform", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
    allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
)

# Telephony + outbound call routes live at the root (/answer, /media-stream, /api/calls/outbound)
app.include_router(telephony.router, tags=["telephony"])
app.include_router(campaigns.router, tags=["campaigns"])
app.include_router(callbacks.router, tags=["callbacks"])
app.include_router(knowledge.router, prefix="/api/kb", tags=["knowledge"])
app.include_router(calls.router, prefix="/api/calls", tags=["calls"])
app.include_router(analytics.router, prefix="/api/analytics", tags=["analytics"])
app.include_router(agent.router, prefix="/api/agent", tags=["agent"])


@app.get("/health")
async def health():
    return {"status": "ok", "provider": settings.telephony_provider}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
