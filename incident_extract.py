"""
Pull structured fields out of AI incident reports with Claude, then check
every field against the source text.

Usage:
  python incident_extract.py extract reports/ results.csv
  python incident_extract.py score handcheck.csv
  python incident_extract.py verify reports/ extractions/ results.csv

`extract`: reads every .txt file in reports/, asks Claude for each field
plus a verbatim supporting quote, then checks each quote against the source.
Writes one row per (report, field) to results.csv and a sample of rows to
handcheck.csv for you to grade by hand.

`verify`: same checks as `extract`, but reads extractions already saved as
extractions/<report name>.json instead of calling the API.

`score`: after you fill the `correct` column (y/n) in handcheck.csv, prints
how often the automatic check agreed with you.
"""

import csv
import difflib
import json
import random
import re
import sys
from pathlib import Path

FIELDS = {
    "incident_date": "When the incident happened (not when it was reported).",
    "developer": "Organization that built the AI model or system.",
    "deployer": "Organization or person that used the system when harm occurred.",
    "ai_system": "Name of the AI model, product, or tool involved.",
    "harm_category": (
        "One of: death_or_health, critical_infrastructure, fundamental_rights, "
        "property_or_environment, none_reported, unclear. These follow the "
        "serious-incident categories in Article 3(49) of the EU AI Act."
    ),
    "harm_description": "What harm happened, in one sentence.",
    "affected_parties": "Who was harmed.",
    "location": "Country or region where the harm occurred.",
}

NOT_STATED = "NOT STATED"

SYSTEM_PROMPT = f"""You extract facts about AI incidents from a single source document.
For each field, give a short value and a quote copied exactly, character for
character, from the document that supports the value. Copy the quote; do not
paraphrase, fix typos, or join sentences from different places.
If the document does not state a field, set value to "{NOT_STATED}" and quote to "".
Do not use outside knowledge. Only what this document says counts."""


def build_schema():
    field_schema = {
        "type": "object",
        "properties": {
            "value": {"type": "string"},
            "quote": {"type": "string"},
        },
        "required": ["value", "quote"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {name: field_schema for name in FIELDS},
        "required": list(FIELDS),
        "additionalProperties": False,
    }


def extract_one(client, text):
    field_list = "\n".join(f"- {k}: {v}" for k, v in FIELDS.items())
    response = client.beta.messages.create(
        model="claude-opus-5-5",
        max_tokens=16000,
        system=SYSTEM_PROMPT,
        output_config={
            "effort": "medium",
            "format": {"type": "json_schema", "schema": build_schema()},
        },
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{
            "role": "user",
            "content": f"Fields:\n{field_list}\n\n<document>\n{text}\n</document>",
        }],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError(f"Model declined: {response.stop_details}")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("Output cut off at max_tokens")
    body = "".join(b.text for b in response.content if b.type == "text")
    return json.loads(body)


def normalize(s):
    s = s.replace("’", "'").replace("‘", "'")
    s = s.replace("“", '"').replace("”", '"')
    s = s.replace("—", "-").replace("–", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


def best_fuzzy_ratio(quote, source):
    """Highest similarity between the quote and any same-length window of the source."""
    q, src = normalize(quote), normalize(source)
    n = len(q)
    if n == 0 or n > len(src):
        return 0.0
    best = 0.0
    step = max(1, n // 4)
    for i in range(0, len(src) - n + 1, step):
        r = difflib.SequenceMatcher(None, q, src[i:i + n]).ratio()
        if r > best:
            best = r
    return best


def check_field(field, value, quote, source):
    """Return (status, detail). Status is one of:
    NOT_STATED, VERIFIED, VALUE_NOT_IN_QUOTE, NEAR_MATCH, QUOTE_NOT_FOUND."""
    if value.strip().upper() == NOT_STATED:
        return "NOT_STATED", ""
    if not quote.strip():
        return "QUOTE_NOT_FOUND", "no quote given"
    if normalize(quote) in normalize(source):
        # harm_category and harm_description are judgments, so only the quote is checked.
        if field in ("harm_category", "harm_description"):
            return "VERIFIED", "quote found; category is a judgment, grade by hand"
        # Whole-word match, and keep numbers of any length ("30" matters).
        # v1 used substring matching on words of 3+ letters, so "air" matched
        # "airline" and "30" was ignored.
        words = [w for w in re.findall(r"[a-z0-9]+", normalize(value))
                 if len(w) > 2 or w.isdigit()]
        quote_words = set(re.findall(r"[a-z0-9]+", normalize(quote)))
        missing = [w for w in words if w not in quote_words]
        missing_numbers = [w for w in missing if w.isdigit()]
        if missing_numbers:
            return "VALUE_NOT_IN_QUOTE", "number not in quote: " + " ".join(missing_numbers)
        if words and len(missing) > len(words) / 2:
            return "VALUE_NOT_IN_QUOTE", "missing: " + " ".join(missing)
        return "VERIFIED", ""
    ratio = best_fuzzy_ratio(quote, source)
    if ratio >= 0.9:
        return "NEAR_MATCH", f"similarity {ratio:.2f}"
    return "QUOTE_NOT_FOUND", f"best similarity {ratio:.2f}"


def run_extract(reports_dir, out_csv, sample_size=25):
    import anthropic  # imported here so other modes work without the SDK

    client = anthropic.Anthropic()

    def get(path, source):
        return extract_one(client, source)

    _run(reports_dir, out_csv, get, sample_size)


def run_verify(reports_dir, extractions_dir, out_csv, sample_size=25):
    def get(path, source):
        return json.loads((Path(extractions_dir) / (path.stem + ".json")).read_text(encoding="utf-8"))

    _run(reports_dir, out_csv, get, sample_size)


def _run(reports_dir, out_csv, get_extraction, sample_size):
    rows = []
    for path in sorted(Path(reports_dir).glob("*.txt")):
        source = path.read_text(encoding="utf-8", errors="replace")
        print(f"Processing {path.name} ...", flush=True)
        try:
            data = get_extraction(path, source)
        except Exception as e:  # keep going; record the failure
            print(f"  failed: {e}")
            rows.append({"report": path.name, "field": "ALL", "value": "",
                         "quote": "", "status": "EXTRACTION_FAILED", "detail": str(e)})
            continue
        for field in FIELDS:
            item = data.get(field, {"value": "", "quote": ""})
            status, detail = check_field(field, item["value"], item["quote"], source)
            rows.append({"report": path.name, "field": field, "value": item["value"],
                         "quote": item["quote"], "status": status, "detail": detail})

    cols = ["report", "field", "value", "quote", "status", "detail"]
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)

    stated = [r for r in rows if r["status"] not in ("NOT_STATED", "EXTRACTION_FAILED")]
    random.seed(0)
    sample = random.sample(stated, min(sample_size, len(stated)))
    with open(Path(out_csv).with_name("handcheck.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols + ["correct"])
        w.writeheader()
        for r in sample:
            w.writerow({**r, "correct": ""})

    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print("\nStatus counts:")
    for k, v in sorted(counts.items()):
        print(f"  {k}: {v}")
    print(f"\nWrote {out_csv} and handcheck.csv ({len(sample)} rows to grade).")


def run_score(handcheck_csv):
    rows = list(csv.DictReader(open(handcheck_csv, encoding="utf-8")))
    graded = [r for r in rows if r["correct"].strip().lower() in ("y", "n")]
    if not graded:
        print("No rows graded yet. Fill the `correct` column with y or n.")
        return
    correct = sum(r["correct"].strip().lower() == "y" for r in graded)
    auto_ok = [r for r in graded if r["status"] == "VERIFIED"]
    auto_bad = [r for r in graded if r["status"] != "VERIFIED"]
    print(f"Graded: {len(graded)}")
    print(f"Correct by your judgment: {correct}/{len(graded)}")
    if auto_ok:
        wrong_but_passed = sum(r["correct"].strip().lower() == "n" for r in auto_ok)
        print(f"Auto-check passed but you marked wrong: {wrong_but_passed}/{len(auto_ok)}")
    if auto_bad:
        right_but_flagged = sum(r["correct"].strip().lower() == "y" for r in auto_bad)
        print(f"Auto-check flagged but you marked right: {right_but_flagged}/{len(auto_bad)}")


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "extract":
        run_extract(sys.argv[2], sys.argv[3])
    elif len(sys.argv) >= 5 and sys.argv[1] == "verify":
        run_verify(sys.argv[2], sys.argv[3], sys.argv[4])
    elif len(sys.argv) >= 3 and sys.argv[1] == "score":
        run_score(sys.argv[2])
    else:
        print(__doc__)
