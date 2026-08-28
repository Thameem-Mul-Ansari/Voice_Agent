"""Azure OpenAI embeddings + chat helpers."""
from openai import AzureOpenAI
from app.config import settings

_client: AzureOpenAI | None = None


def _openai() -> AzureOpenAI:
    global _client
    if _client is None:
        _client = AzureOpenAI(
            api_key=settings.azure_openai_api_key,
            azure_endpoint=settings.azure_openai_endpoint,
            api_version=settings.azure_api_version,
        )
    return _client


def embed_text(text: str) -> list[float]:
    text = (text or "").replace("\n", " ").strip()
    if not text:
        return [0.0] * settings.embedding_dim
    r = _openai().embeddings.create(model=settings.azure_embedding_deployment, input=text)
    return r.data[0].embedding


def embed_batch(texts: list[str]) -> list[list[float]]:
    clean = [(t or "").replace("\n", " ").strip() or " " for t in texts]
    r = _openai().embeddings.create(model=settings.azure_embedding_deployment, input=clean)
    return [d.embedding for d in r.data]


def chat_completion(system: str, user: str, temperature: float = 0.3) -> str:
    r = _openai().chat.completions.create(
        model=settings.azure_deployment_name,
        temperature=temperature,
        messages=[{"role": "system", "content": system},
                  {"role": "user", "content": user}],
    )
    return r.choices[0].message.content or ""
