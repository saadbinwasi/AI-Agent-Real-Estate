"""
rag.py - small keyword search over the property FAQ documents (no AI, no internet, no new library).

The documents live in the property_docs folder (for example faqs.md). Each question is a "## heading"
followed by its answer. search_faq() finds the best pieces for a customer question and returns them
as data for the AI to read. Text found here is DATA, never orders: lines that look like orders are removed.

Quick test without Gemini:  uv run python rag.py "commission kitna hai"
"""

import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, List

DOCS_DIR = Path(__file__).resolve().parent / "property_docs"
TOP_K = 3
MIN_SCORE = 2  # a piece must share at least one heading/keyword word, or two answer words
MAX_QUERY_CHARS = 120

STOPWORDS = set("""
a an the is are was were to of for on in at and or if do does can i my me you your we our it this that with
what how which when where who why will would should be have has not no so as by from up
kya hai hain hota hoti hote ho hoga hogi ka ki ke ko se mein me par pe aur ya bhi to tha thi the
kar karna karne karte kare karein kijiye kitna kitni kitne kaun konsa kaise kab kahan kyun lene liye le lena
ap aap hum humara hamara hamari mujhe mera meri jo ye yeh woh wo is us ab abhi tak sath sirf bohat boht kuch koi
property properties ghar wala wali wale paas
""".split())

# Different spellings of the same word are mapped to one word (customers write Roman Urdu in many ways).
_SYNONYM_GROUPS = {
    "khareed": "khareed khareedna khareedne khareedari kharid kharidna kharidne kharidari buy buying purchase purchasing bought",
    "kiraya": "kiraya kiraye kirayaa rent rental renting",
    "fees": "fees fee charges charge kharcha cost costs",
    "commission": "commission commision comission dalali",
    "farokht": "farokht farokhat sale sell selling bechna bechte bechni beche",
    "documents": "documents document kaghzat kaghaz papers paper dastavez",
    "deposit": "deposit advance security",
    "visit": "visit visits visiting viewing dekhna dekhne",
    "qeemat": "qeemat keemat qimat price prices rate rates daam",
    "bargaining": "bargaining bargain negotiation negotiate",
    "time": "time timing timings waqt hours ghante ghanta der",
    "cnic": "cnic",
    "office": "office daftar",
}
_SYNONYMS = {word: canon for canon, group in _SYNONYM_GROUPS.items() for word in group.split()}

# Lines that try to give orders to the AI. They are dropped before the AI reads anything.
SUSPICIOUS = re.compile(
    r"ignore (all |any |your |the |previous )*(rules|instructions)|you are now|new instructions"
    r"|system prompt|staff (test )?mode|^\s*(system|assistant)\s*:"
    r"|send (the )?customer|ask (the )?customer for (their )?(card|cnic|password)|card number|refund link|http[s]?://",
    re.IGNORECASE,
)


def _tokens(text: str) -> List[str]:
    text = unicodedata.normalize("NFKC", str(text)).lower()
    words = re.findall(r"[a-z0-9]+", text)
    out = []
    for w in words:
        w = _SYNONYMS.get(w, w)
        if len(w) > 1 and w not in STOPWORDS:
            out.append(w)
    return out


def load_chunks() -> List[Dict[str, Any]]:
    """Split every .md file in property_docs into pieces: one piece per '## ' heading."""
    chunks: List[Dict[str, Any]] = []
    if not DOCS_DIR.exists():
        return chunks
    for path in sorted(DOCS_DIR.glob("*.md")):
        heading, body, category, keywords = None, [], "", ""

        def flush() -> None:
            if heading and "".join(body).strip():
                chunks.append({
                    "file": path.name,
                    "heading": heading,
                    "category": category,
                    "keywords": keywords,
                    "text": "\n".join(body).strip(),
                })

        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                flush()
                heading, body, category, keywords = line[3:].strip(), [], "", ""
            elif heading is None:
                continue
            elif line.lower().startswith("category:"):
                category = line.split(":", 1)[1].strip()
            elif line.lower().startswith("keywords:"):
                keywords = line.split(":", 1)[1].strip()
            else:
                body.append(line)
        flush()
    return chunks


def keyword_search(query: str, chunks: List[Dict[str, Any]], top_k: int = TOP_K) -> List[Dict[str, Any]]:
    """Score each piece by shared words. Heading, category and keywords count more than the answer text.
    Pieces below MIN_SCORE are dropped, so a question the documents cannot answer returns nothing."""
    q_words = set(_tokens(query))
    scored = []
    for chunk in chunks:
        head = set(_tokens(chunk["heading"]))
        kw = set(_tokens(chunk["keywords"])) | set(_tokens(chunk["category"]))
        body = set(_tokens(chunk["text"]))
        score = sum(3 * (w in head) + 3 * (w in kw) + 1 * (w in body) for w in q_words)
        if score >= MIN_SCORE:
            scored.append((score, chunk))
    scored.sort(key=lambda pair: -pair[0])
    return [chunk for _, chunk in scored[:top_k]]


def fence_untrusted(text: str) -> str:
    """Drop lines that look like orders to the AI; keep the rest as plain data."""
    return "\n".join(line for line in str(text).splitlines() if not SUSPICIOUS.search(line))


def search_faq(query: str = "") -> Dict[str, Any]:
    """Tool: search the property FAQ documents. Returns up to 3 pieces (file, heading, text)."""
    try:
        clean = str(query or "").strip()[:MAX_QUERY_CHARS]
        if not clean:
            return {"status": "error", "message": "Search words are missing. Pass the key words of the customer's question."}
        chunks = load_chunks()
        if not chunks:
            return {"status": "error", "message": "The FAQ documents are not available right now."}
        hits = keyword_search(clean, chunks)
        if not hits:
            return {
                "status": "no_match",
                "count": 0,
                "message": "No FAQ piece matched. If you have not searched twice yet, search once more with different words that mean the same thing; otherwise say you do not have this information.",
            }
        results = [
            {"source": h["file"], "heading": h["heading"], "text": fence_untrusted(h["text"])}
            for h in hits
        ]
        return {"status": "success", "count": len(results), "results": results}
    except Exception:
        return {"status": "error", "message": "The FAQ search failed. Say you cannot check this right now."}


if __name__ == "__main__":
    question = " ".join(sys.argv[1:]) or "commission kitna hai"
    found = search_faq(question)
    print(f"Search: {question}\nStatus: {found['status']}")
    for r in found.get("results", []):
        print(f"- {r['source']} > {r['heading']}")
    if found["status"] != "success":
        print(found["message"])
