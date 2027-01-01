"""
rag_hybrid.py - hybrid search over the property documents: KEYWORD + MEANING, merged.

  keyword  (rag.py)    finds the same words: "DHA Phase 6", "stamp duty", "11 mahine", property codes
  meaning  (embeddings) finds the same idea: "kitna paisa lagega" -> the fees piece
  merge    (RRF)       a piece found by both rises to the top

Meaning search uses Gemini embeddings (gemini-embedding-001, same GEMINI_API_KEY, no new library).
The vectors are saved in property_docs/.embeddings.json, so only NEW or CHANGED pieces are embedded.
If embeddings are not available (no key, quota, internet), it quietly falls back to keyword-only, so the bot never breaks.

search_faq(query) has the same name and result shape as rag.search_faq, so brain.py can use either.

Try it (prints scores so you can tune VECTOR_MIN):
    uv run python rag_hybrid.py "kitna paisa lagega"
    uv run python rag_hybrid.py --build        (embed all pieces now)
"""

import hashlib
import json
import math
import os
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from rag import DOCS_DIR, MAX_QUERY_CHARS, TOP_K, fence_untrusted, keyword_search, load_chunks
import ai_usage

EMBED_MODEL = os.getenv("RAG_EMBED_MODEL", "gemini-embedding-001")
EMBED_DIMS = 768                                    # smaller vectors: faster and smaller file, almost the same quality
VECTOR_MIN = float(os.getenv("RAG_VECTOR_MIN", "0.62"))  # a piece must be at least this similar (0 to 1) to count
CANDIDATES = 10                                     # how many pieces each search lists before merging
RRF_K = 60                                          # standard value for Reciprocal Rank Fusion
INDEX_FILE = DOCS_DIR / ".embeddings.json"

_lock = threading.Lock()


# ------------------------------------------------------------------ embeddings
def _gemini_embed(texts: List[str], task_type: str) -> List[List[float]]:
    """Real embedder: one batch call to Gemini. Tests replace EMBEDDER with a fake one."""
    from dotenv import load_dotenv
    from google import genai
    from google.genai import types

    load_dotenv()
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set")
    client = genai.Client(api_key=api_key)
    out: List[List[float]] = []
    for i in range(0, len(texts), 100):
        resp = client.models.embed_content(
            model=EMBED_MODEL,
            contents=texts[i:i + 100],
            config=types.EmbedContentConfig(task_type=task_type, output_dimensionality=EMBED_DIMS),
        )
        ai_usage.log_gemini_usage(
            model=EMBED_MODEL,
            response=resp,
            source="rag_embed",
            is_embedding=True,
        )
        out.extend(list(e.values) for e in resp.embeddings)
    return out


EMBEDDER: Callable[[List[str], str], List[List[float]]] = _gemini_embed


def _normalize(vec: List[float]) -> List[float]:
    length = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / length for x in vec]


def _dot(a: List[float], b: List[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _key(chunk: Dict[str, Any]) -> str:
    return f"{chunk['file']}::{chunk['heading']}"


def _embed_text(chunk: Dict[str, Any]) -> str:
    return f"{chunk['heading']}\n{chunk['keywords']}\n{chunk['text']}"


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _load_index() -> Dict[str, Any]:
    try:
        data = json.loads(INDEX_FILE.read_text(encoding="utf-8"))
        if data.get("model") == EMBED_MODEL and data.get("dims") == EMBED_DIMS:
            return data
    except Exception:
        pass
    return {"model": EMBED_MODEL, "dims": EMBED_DIMS, "items": {}}


def build_index(chunks: Optional[List[Dict[str, Any]]] = None) -> Dict[str, List[float]]:
    """Make sure every piece has a vector. Only new or changed pieces are sent to the embedder."""
    chunks = chunks if chunks is not None else load_chunks()
    with _lock:
        index = _load_index()
        items = index["items"]
        wanted = {_key(c): (c, _hash(_embed_text(c))) for c in chunks}
        todo = [k for k, (c, h) in wanted.items() if k not in items or items[k]["hash"] != h]
        if todo:
            vectors = EMBEDDER([_embed_text(wanted[k][0]) for k in todo], "RETRIEVAL_DOCUMENT")
            for k, vec in zip(todo, vectors):
                items[k] = {"hash": wanted[k][1], "vector": _normalize(vec)}
        stale = [k for k in items if k not in wanted]
        for k in stale:
            del items[k]
        if todo or stale:
            INDEX_FILE.parent.mkdir(exist_ok=True)
            tmp = INDEX_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(index), encoding="utf-8")
            tmp.replace(INDEX_FILE)
        return {k: v["vector"] for k, v in items.items()}


# ---------------------------------------------------------------------- search
def vector_scores(query: str, chunks: List[Dict[str, Any]]) -> Dict[str, float]:
    """Cosine similarity of the question with each piece (needs embeddings)."""
    vectors = build_index(chunks)
    q = _normalize(EMBEDDER([query], "RETRIEVAL_QUERY")[0])
    return {_key(c): _dot(q, vectors[_key(c)]) for c in chunks if _key(c) in vectors}


def _rrf(rankings: List[List[str]]) -> Dict[str, float]:
    """Reciprocal Rank Fusion: a piece near the top of several lists wins."""
    fused: Dict[str, float] = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking, start=1):
            fused[key] = fused.get(key, 0.0) + 1.0 / (RRF_K + rank)
    return fused


def hybrid_search(query: str, chunks: List[Dict[str, Any]], top_k: int = TOP_K) -> Tuple[List[Dict[str, Any]], str]:
    """Returns (pieces, mode). mode is 'hybrid' or 'keyword' (fallback)."""
    by_key = {_key(c): c for c in chunks}
    kw_hits = keyword_search(query, chunks, top_k=CANDIDATES)
    rankings = [[_key(c) for c in kw_hits]]
    mode = "keyword"
    try:
        scores = vector_scores(query, chunks)
        ranked = sorted((k for k, s in scores.items() if s >= VECTOR_MIN), key=lambda k: -scores[k])
        rankings.append(ranked[:CANDIDATES])
        mode = "hybrid"
    except Exception:
        pass  # no key / quota / internet: keyword-only still works
    fused = _rrf(rankings)
    best = sorted(fused, key=lambda k: -fused[k])[:top_k]
    return [by_key[k] for k in best], mode


def search_faq(query: str = "") -> Dict[str, Any]:
    """Tool: search the property documents. Same result shape as rag.search_faq."""
    try:
        clean = str(query or "").strip()[:MAX_QUERY_CHARS]
        if not clean:
            return {"status": "error", "message": "Search words are missing. Pass the key words of the customer's question."}
        chunks = load_chunks()
        if not chunks:
            return {"status": "error", "message": "The FAQ documents are not available right now."}
        hits, mode = hybrid_search(clean, chunks)
        if not hits:
            return {
                "status": "no_match",
                "count": 0,
                "search_mode": mode,
                "message": "No FAQ piece matched. If you have not searched twice yet, search once more with different words that mean the same thing; otherwise say you do not have this information.",
            }
        results = [{"source": h["file"], "heading": h["heading"], "text": fence_untrusted(h["text"])} for h in hits]
        return {"status": "success", "count": len(results), "search_mode": mode, "results": results}
    except Exception:
        return {"status": "error", "message": "The FAQ search failed. Say you cannot check this right now."}


if __name__ == "__main__":
    if "--build" in sys.argv:
        n = len(build_index())
        print(f"Embedded and saved {n} pieces in {INDEX_FILE}")
        sys.exit(0)
    question = " ".join(a for a in sys.argv[1:] if not a.startswith("--")) or "kitna paisa lagega"
    chunks = load_chunks()
    print(f"Question: {question}   (VECTOR_MIN={VECTOR_MIN})")
    try:
        scores = vector_scores(question, chunks)
        print("Meaning scores (cosine, highest first):")
        for k, s in sorted(scores.items(), key=lambda kv: -kv[1])[:5]:
            print(f"  {s:.2f}  {k.split('::', 1)[1]}")
    except Exception as exc:
        print(f"Meaning search not available ({type(exc).__name__}): keyword-only")
    res = search_faq(question)
    print(f"Result: {res['status']} ({res.get('search_mode', '-')})")
    for r in res.get("results", []):
        print(f"  - {r['source']} > {r['heading']}")
