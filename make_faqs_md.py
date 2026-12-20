"""
make_faqs_md.py - turn the FAQ sheet (exported as CSV) into property_docs/faqs.md.

Google Sheets: File > Download > Comma Separated values (.csv). Put the file in this folder as faq.csv, then:
    uv run python make_faqs_md.py            (reads faq.csv)
    uv run python make_faqs_md.py "my file.csv"

Columns needed: category, sawal, jawab. Each row becomes one "## question" piece with a Category line
and a Keywords line (extra words customers may use) so the keyword search finds it more often.
Edit CATEGORY_KEYWORDS below to add your own words.
"""

import csv
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
OUT_FILE = BASE_DIR / "property_docs" / "faqs.md"

CATEGORY_KEYWORDS = {
    "visit": "visit viewing site dekhna office time ghanta guide agent sunday lunch",
    "fees": "fees fee charges commission transfer stamp duty cvt registration service farokht khareed percent",
    "rent": "rent kiraya kiraye advance security deposit agreement 11 mahine muddat tajdeed cnic",
    "buying": "buying khareed khareedna documents cnic token money raseed allotment transfer plot",
    "process": "process bargaining qeemat price offer malik owner negotiation visit",
}


def main() -> None:
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else BASE_DIR / "faq.csv"
    if not src.exists():
        print(f"File not found: {src}. Export the sheet as CSV and save it here as faq.csv.")
        return
    with open(src, encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f)]
    lines = ["# Prime Time Properties - FAQs", ""]
    count = 0
    for r in rows:
        category = (r.get("category") or "").strip()
        question = (r.get("sawal") or "").strip()
        answer = (r.get("jawab") or "").strip()
        if not question or not answer:
            continue
        keywords = CATEGORY_KEYWORDS.get(category.lower(), category)
        lines += [f"## {question}", f"Category: {category}", f"Keywords: {keywords}", answer, ""]
        count += 1
    OUT_FILE.parent.mkdir(exist_ok=True)
    OUT_FILE.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {count} questions to {OUT_FILE}")


if __name__ == "__main__":
    main()
