"""Agent configuration endpoints (prompt / voice / numbers)."""
from fastapi import APIRouter
from app.services.agent_config import get_agent_config, update_agent_config

router = APIRouter()


@router.get("/config")
async def get_config():
    return get_agent_config()


@router.put("/config")
async def put_config(patch: dict):
    return update_agent_config(patch)
