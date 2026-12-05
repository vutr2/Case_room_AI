# Extraction check with a real model (Handout 2, Bài 12, test 7)

Manual run, not in CI: a real model on 10 synthetic chunks, with `uv run python -m evals.run_extraction`.

| Item | Value |
|---|---|
| Model (`extraction_model`) | `openai:nvidia/nemotron-3.5-super-vl-120b-a12b` (NVIDIA API, OpenAI-compatible endpoint) |
| `PROMPT_VERSION` | `v1` |
| Chunks | 10 (first chunk of 10 case documents, `section` strategy) |
| Wall time | 136.6 s, `extraction_concurrency` = 4 |
| Entities returned by the model | 61 |
| Dropped: evidence not in the chunk | 0 (0.0 %) |
| Dropped: other reasons (duplicates, wrong type pair, negated end) | 0 |
| Relations kept / dropped | 7 / 0 |

## Notes

- No entity was dropped for invented evidence on these 10 chunks: the model copied its quotes verbatim.
  Ten chunks is a small sample; rerun on more chunks (`--limit 50`) before trusting the rate.
- Choosing the model (2026-12-02): most models in the `langchain-nvidia-ai-endpoints` 1.5.0 catalog
  answer `410 Gone` or `404`. The live ones reject that library's structured output (`unknown field
  guided_json`), so the extractor calls NVIDIA through its OpenAI-compatible endpoint with
  `langchain-openai` (`EXTRACTION_MODEL="openai:<model id>"`, `EXTRACTION_BASE_URL`).
- On a one-chunk probe, `nemotron-3.5-super-vl-120b-a12b` was the fastest model (about 20 s) that kept
  every entity and marked "Không ghi nhận di căn hạch" as negated; `nemotron-3.5-bolt-e4b` was much
  faster (2 s) but missed the negation.
