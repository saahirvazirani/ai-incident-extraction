# AI incident extraction with quote verification

An LLM pulls eight fields from AI incident reports. Each field has to come with a verbatim quote from the source. A script then checks every quote against the source text.

Fields: incident date, developer, deployer, AI system, harm category, harm description, affected parties, and location. Harm category uses the serious-incident categories in Article 3(49) of the EU AI Act: death or health, critical infrastructure, fundamental rights, and property or environment, plus `none_reported` and `unclear`.

## Checks

For each field, `check_field` assigns one status:

| Status | Meaning |
|---|---|
| `VERIFIED` | The quote appears in the source, and the value's words appear in the quote. |
| `NEAR_MATCH` | The quote is at least 90% similar to some passage. It was likely paraphrased. |
| `QUOTE_NOT_FOUND` | The quote is not in the source. |
| `VALUE_NOT_IN_QUOTE` | The quote is real but doesn't support the value. Any number in the value must appear in the quote. |
| `NOT_STATED` | The model said the source doesn't give this field. |

Harm category and harm description are judgments, so only their quotes are checked automatically. A random sample of rows goes to `handcheck.csv` for grading by hand, and `score` compares those grades with the automatic check.

## Usage

```
pip install -r requirements.txt
ant auth login          # or set ANTHROPIC_API_KEY
python incident_extract.py extract reports/ results.csv      # calls Claude
python incident_extract.py verify reports/ extractions/ results.csv   # checks saved extractions
python incident_extract.py score handcheck.csv
```

`reports/` holds one `.txt` file per source. Source texts aren't included because they are copyrighted articles. `SOURCES.md` lists the URLs and file names.

## First run (December 2026)

The run covered four sources: three on GTG-1002, the espionage campaign Anthropic reported in November 2025 (The Register, BleepingComputer, and Ars Technica via the AI Incident Database), and one legal analysis of Moffatt v. Air Canada.

Claude did the extraction in a Claude Code session, with the same prompt and schema as `extract_one`. The outputs are in `extractions/`. The checks ran through `verify`.

- **run1 (first checker):** 25 `VERIFIED`, 1 `VALUE_NOT_IN_QUOTE`, 6 `NOT_STATED`.
- **Hand check of 25 sampled rows:** 23 correct. Both errors were harm-category calls. GTG-1002 was labelled property harm from two sources and `unclear` from a third.
- **Bugs found in the first checker:** substring matching, so "air" matched "airline", and numbers under three characters were ignored, so "30" was never checked.
- **run2 (fixed checker):** whole-word matching, and numbers must appear in the quote. Result: 23 `VERIFIED`, 3 `VALUE_NOT_IN_QUOTE`, 6 `NOT_STATED`. In each flagged field, the value is true elsewhere in the document but not in the cited quote.

## Next

- A cross-source consistency check, so the same incident gets the same harm category no matter which source is read.
- A larger sample, with the hand grading done blind to the automatic status.
