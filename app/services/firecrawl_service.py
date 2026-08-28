"""
Firecrawl website scraping -> markdown -> Supabase vector store.
Firecrawl v2 SDK.  Crawls the ENTIRE website (all reachable pages).

Design goals:
  * Crawl every page under a domain (configurable safety cap).
  * Work whether the SDK returns dicts OR typed objects (Document / metadata).
  * Handle paginated crawl results (large sites return `next` pages).
  * Ingest incrementally and update kb_sources progress as it goes.
  * Never crash the request on a single bad page — skip and continue.
"""
import logging
import time
import uuid

from firecrawl import Firecrawl
from firecrawl.types import ScrapeOptions

from app.config import settings
from app.services.supabase_client import get_supabase
from app.services.vector_store import ingest_document

log = logging.getLogger("firecrawl")

# Safety cap so an accidental crawl of a huge site doesn't run forever / cost a lot.
# Set high enough to cover a full hotel website. Override per-call if needed.
DEFAULT_MAX_PAGES = 1000
POLL_INTERVAL_SEC = 3
POLL_TIMEOUT_SEC = 900  # 15 minutes


# ---------------------------------------------------------------------------
# Helpers that read a field whether the object is a dict OR a typed object.
# ---------------------------------------------------------------------------
def _get(obj, *keys, default=None):
    for k in keys:
        if obj is None:
            return default
        if isinstance(obj, dict):
            if k in obj and obj[k] is not None:
                return obj[k]
        else:
            val = getattr(obj, k, None)
            if val is not None:
                return val
    return default


def _client() -> Firecrawl:
    if not settings.firecrawl_api_key:
        raise RuntimeError("FIRECRAWL_API_KEY not configured")
    return Firecrawl(api_key=settings.firecrawl_api_key)


def _extract_pages(crawl_result) -> list:
    """Return the list of page documents from any crawl-result shape."""
    pages = _get(crawl_result, "data", default=None)
    if pages is None and isinstance(crawl_result, dict):
        pages = crawl_result.get("data", [])
    return list(pages or [])


def _ingest_pages(source_id: str, pages: list) -> int:
    """Embed + store every page's markdown. Returns chunks added."""
    total = 0
    for page in pages:
        try:
            md = _get(page, "markdown", "content", default="") or ""
            if not md.strip():
                continue
            meta = _get(page, "metadata", default={}) or {}
            page_url = _get(meta, "source_url", "sourceURL", "url", "og_url", default=None)
            title = _get(meta, "title", "og_title", default=page_url or "Untitled")
            total += ingest_document(source_id, title, md, "website", page_url)
        except Exception as exc:  # never let one page kill the whole crawl
            log.warning("Skipped a page during ingest: %s", exc)
    return total


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------
def crawl_and_ingest(url: str, limit: int = DEFAULT_MAX_PAGES) -> dict:
    """
    Crawl the ENTIRE website at `url` and ingest every page into the KB.

    `limit` is the maximum number of pages to fetch (safety cap).
    Returns {source_id, pages, chunks, status}.
    """
    sb = get_supabase()
    app = _client()
    source_id = str(uuid.uuid4())

    sb.table("kb_sources").insert({
        "id": source_id, "title": url, "source_type": "website",
        "source_url": url, "status": "processing",
        "page_count": 0, "chunk_count": 0,
    }).execute()

    total_pages = 0
    total_chunks = 0

    try:
        # ------------------------------------------------------------------
        # Kick off a crawl of the whole site. `limit` bounds total pages.
        # scrape_options controls what we extract per page (markdown only).
        # ------------------------------------------------------------------
        crawl = app.crawl(
            url,
            limit=limit,
            scrape_options=ScrapeOptions(
                formats=["markdown"],
                only_main_content=True,   # strip nav/footer boilerplate
            ),
            poll_interval=POLL_INTERVAL_SEC,   # SDK waits until crawl completes
            timeout=POLL_TIMEOUT_SEC,
        )

        # First page of results.
        pages = _extract_pages(crawl)
        total_pages += len(pages)
        total_chunks += _ingest_pages(source_id, pages)

        # Progress update so the dashboard shows it filling up.
        sb.table("kb_sources").update({
            "page_count": total_pages, "chunk_count": total_chunks,
        }).eq("id", source_id).execute()

        # ------------------------------------------------------------------
        # Pagination: very large crawls return more pages via `next` / status.
        # Follow them until exhausted or we hit the page cap.
        # ------------------------------------------------------------------
        next_url = _get(crawl, "next", default=None)
        while next_url and total_pages < limit:
            try:
                more = app.get_crawl_status(next_url) if hasattr(app, "get_crawl_status") \
                    else app.crawl_status(next_url)
            except Exception as exc:
                log.warning("Could not fetch next crawl page: %s", exc)
                break
            more_pages = _extract_pages(more)
            if not more_pages:
                break
            total_pages += len(more_pages)
            total_chunks += _ingest_pages(source_id, more_pages)
            sb.table("kb_sources").update({
                "page_count": total_pages, "chunk_count": total_chunks,
            }).eq("id", source_id).execute()
            next_url = _get(more, "next", default=None)

        status = "ready"

    except Exception as exc:
        log.exception("Crawl failed for %s", url)
        status = "error"
        sb.table("kb_sources").update({
            "status": "error", "title": f"{url} (failed: {exc})",
        }).eq("id", source_id).execute()
        return {"source_id": source_id, "pages": total_pages,
                "chunks": total_chunks, "status": status, "error": str(exc)}

    sb.table("kb_sources").update({
        "status": status, "page_count": total_pages, "chunk_count": total_chunks,
    }).eq("id", source_id).execute()

    log.info("Crawl done: %s -> %d pages, %d chunks", url, total_pages, total_chunks)
    return {"source_id": source_id, "pages": total_pages,
            "chunks": total_chunks, "status": status}


# ---------------------------------------------------------------------------
# Single-page scrape (used by the "Add single link" button).
# ---------------------------------------------------------------------------
def scrape_single(url: str) -> dict:
    """Scrape ONE page and ingest it. Returns {source_id, chunks}."""
    sb = get_supabase()
    app = _client()
    source_id = str(uuid.uuid4())

    sb.table("kb_sources").insert({
        "id": source_id, "title": url, "source_type": "link",
        "source_url": url, "status": "processing",
    }).execute()

    try:
        doc = app.scrape(url, formats=["markdown"], only_main_content=True)
        md = _get(doc, "markdown", "content", default="") or ""
        meta = _get(doc, "metadata", default={}) or {}
        title = _get(meta, "title", "og_title", default=url)
        chunks = ingest_document(source_id, title, md, "link", url) if md.strip() else 0
        sb.table("kb_sources").update({
            "status": "ready", "chunk_count": chunks, "page_count": 1,
        }).eq("id", source_id).execute()
        return {"source_id": source_id, "chunks": chunks, "status": "ready"}
    except Exception as exc:
        log.exception("Single scrape failed for %s", url)
        sb.table("kb_sources").update({"status": "error"}).eq("id", source_id).execute()
        return {"source_id": source_id, "chunks": 0, "status": "error", "error": str(exc)}
