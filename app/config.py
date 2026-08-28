"""Central configuration loaded from environment (.env)."""
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # ---- Azure OpenAI (chat + embeddings) ----
    azure_openai_api_key: str = ""
    azure_openai_endpoint: str = ""
    azure_deployment_name: str = "gpt-4.1"
    azure_api_version: str = "2024-08-01-preview"
    azure_embedding_deployment: str = "text-embedding-ada-002"

    # ---- Azure VoiceLive (gpt-realtime) ----
    azure_voicelive_endpoint: str = ""
    azure_voicelive_api_key: str = ""
    voicelive_model: str = "gpt-realtime"
    agent_voice: str = "en-US-Ava:DragonHDLatestNeural"
    azure_voicelive_voice_type: str = "azure-standard"

    # ---- Telephony provider: "vobiz" or "twilio" ----
    telephony_provider: str = "vobiz"
    public_base_url: str = "http://localhost:8000"

    vobiz_auth_id: str = ""
    vobiz_auth_token: str = ""
    vobiz_from_number: str = ""

    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_from_number: str = ""

    # ---- Human agent transfer (single number) ----
    human_agent_number: str = ""

    # ---- Supabase ----
    supabase_url: str = ""
    supabase_service_key: str = ""

    # ---- Firecrawl ----
    firecrawl_api_key: str = ""

    # ---- Hotel location (OpenStreetMap attractions — no key needed) ----
    hotel_latitude: float = 12.9716
    hotel_longitude: float = 77.5946

    # ---- App ----
    cors_origins: str = "http://localhost:5173"
    embedding_dim: int = 1536
    default_country: str = "IN"


@lru_cache
def get_settings() -> "Settings":
    return Settings()


settings = get_settings()
