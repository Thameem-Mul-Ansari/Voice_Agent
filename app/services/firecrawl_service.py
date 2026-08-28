import uuid

from firecrawl import Firecrawl
from firecrawl.types import ScrapeOptions

from app.config import settings
from app.services.supabase_client import get_supabase
from app.services.vector_store import ingest_document


def _client() -> Firecrawl:
    if not settings.firecrawl_api_key:
        raise RuntimeError("FIRECRAWL_API_KEY not configured")

    return Firecrawl(api_key=settings.firecrawl_api_key)


def crawl_and_ingest(url: str, limit: int = 25) -> dict:
    sb = get_supabase()
    app = _client()

    source_id = str(uuid.uuid4())

    sb.table("kb_sources").insert({
        "id": source_id,
        "title": url,
        "source_type": "website",
        "source_url": url,
        "status": "processing",
    }).execute()

    crawl = app.crawl(
        url,
        limit=limit,
        scrape_options=ScrapeOptions(
            formats=["markdown"]
        ),
    )
    
    pages = crawl.get("data", []) if isinstance(crawl, dict) else getattr(crawl, "data", [])

    total = 0
    for page in pages:
        p = page if isinstance(page, dict) else page.__dict__
        md = p.get("markdown") or ""
        meta = p.get("metadata", {}) or {}
        page_url = meta.get("sourceURL") or meta.get("url") or url
        if md.strip():
            total += ingest_document(source_id, meta.get("title") or page_url,
                                     md, "website", page_url)

    sb.table("kb_sources").update({
        "status": "ready", "chunk_count": total, "page_count": len(pages),
    }).eq("id", source_id).execute()
    return {"source_id": source_id, "pages": len(pages), "chunks": total}
