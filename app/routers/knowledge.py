"""Knowledge base: crawl site, add link, upload docs, list & delete sources."""
import uuid
from io import BytesIO
from fastapi import APIRouter, UploadFile, File, Form
from pypdf import PdfReader

from app.services.supabase_client import get_supabase
from app.services.vector_store import ingest_document, delete_source
from app.services.firecrawl_service import crawl_and_ingest

router = APIRouter()


@router.get("/sources")
async def list_sources():
    sb = get_supabase()
    return sb.table("kb_sources").select("*").order("created_at", desc=True).execute().data


@router.post("/crawl")
async def crawl(payload: dict):
    return crawl_and_ingest(payload["url"], int(payload.get("limit", 25)))


@router.post("/link")
async def add_link(payload: dict):
    return crawl_and_ingest(payload["url"], limit=1)


@router.post("/upload")
async def upload_doc(file: UploadFile = File(...), title: str = Form(None)):
    sb = get_supabase()
    raw = await file.read()
    if file.filename.lower().endswith(".pdf"):
        reader = PdfReader(BytesIO(raw))
        text = "\n".join((p.extract_text() or "") for p in reader.pages)
    else:
        text = raw.decode(errors="ignore")

    path = f"kb/{uuid.uuid4()}_{file.filename}"
    try:
        sb.storage.from_("knowledge").upload(path, raw)
    except Exception:
        pass

    source_id = str(uuid.uuid4())
    sb.table("kb_sources").insert({
        "id": source_id, "title": title or file.filename,
        "source_type": "document", "source_url": path, "status": "processing",
    }).execute()
    n = ingest_document(source_id, title or file.filename, text, "document", path)
    sb.table("kb_sources").update({"status": "ready", "chunk_count": n}).eq("id", source_id).execute()
    return {"source_id": source_id, "chunks": n}


@router.delete("/{source_id}")
async def remove(source_id: str):
    delete_source(source_id)
    return {"deleted": source_id}
