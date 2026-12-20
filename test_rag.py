"""
test_rag.py - checks the FAQ search without Gemini (free, offline).
Run:  uv run python test_rag.py
Each line asks a question the way a customer might, and checks which FAQ heading comes first.
The last two questions are NOT in the FAQ: the search must return no match (Homework part D).
"""

from rag import search_faq, load_chunks

CASES = [
    ("commission kitna hai", "commission"),
    ("Aap ka commission kitna hai?", "commission"),
    ("visit pe kya le kar aaun", "visit pe kya"),
    ("kitne ghante ki visit hoti hai office time", "kitni der"),
    ("rent agreement kitne waqt ka hota hai", "rent agreement"),
    ("kiraye par lene ke liye security deposit", "kiraye par lene"),
    ("plot khareedne ke documents", "khareedne ke liye kaunse documents"),
    ("transfer fees kitni hoti hai", "transfer ki fees"),
    ("qeemat par bargaining", "bargaining"),
]
NOT_IN_FAQ = ["home loan mortgage kaise milta hai", "swimming pool wala ghar hai kya"]


def main() -> None:
    print(f"FAQ pieces loaded: {len(load_chunks())}")
    failed = 0
    for query, expected in CASES:
        res = search_faq(query)
        top = res["results"][0]["heading"] if res.get("results") else "(no match)"
        ok = expected.lower() in top.lower()
        failed += (not ok)
        print(f"[{'PASS' if ok else 'FAIL'}] {query!r} -> {top}")
    for query in NOT_IN_FAQ:
        res = search_faq(query)
        ok = res["status"] == "no_match"
        failed += (not ok)
        print(f"[{'PASS' if ok else 'FAIL'}] not in FAQ: {query!r} -> {res['status']}")
    print("\nAll good." if not failed else f"\n{failed} check(s) failed: tell me which ones.")


if __name__ == "__main__":
    main()
