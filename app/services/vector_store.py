"""Knowledge-base ingestion + semantic retrieval on top of Supabase pgvector."""
import uuid
from app.services.supabase_client import get_supabase
from app.services.embeddings import embed_batch, embed_text


def _chunk(text: str, size: int = 900, overlap: int = 150) -> list[str]:
    text = " ".join(text.split())
    if not text:
        return []
    chunks, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        chunks.append(text[start:end])
        start += size - overlap
    return chunks


def ingest_document(source_id, title, content, source_type, source_url=None) -> int:
    sb = get_supabase()
    chunks = _chunk(content)
    if not chunks:
        return 0
    vectors = embed_batch(chunks)
    rows = [{
        "id": str(uuid.uuid4()), "source_id": source_id, "title": title,
        "source_type": source_type, "source_url": source_url,
        "chunk_index": i, "content": c, "embedding": v,
    } for i, (c, v) in enumerate(zip(chunks, vectors))]
    sb.table("kb_chunks").insert(rows).execute()
    return len(rows)


def search_kb(query: str, top_k: int = 5) -> list[dict]:
    sb = get_supabase()
    q = embed_text(query)
    r = sb.rpc("match_kb_chunks", {"query_embedding": q, "match_count": top_k}).execute()
    return r.data or []


def delete_source(source_id: str) -> None:
    sb = get_supabase()
    sb.table("kb_chunks").delete().eq("source_id", source_id).execute()
    sb.table("kb_sources").delete().eq("id", source_id).execute()
