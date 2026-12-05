# Cost routing: decision rule and results (Handout 3, Bài 21)

## Rule (written 2026-12-04, BEFORE any run)

A task moves from `large>small` (fallback only) to `small>large` (routed) only if, on the same synthetic
cases, **both** hold:

1. **Quality:** candidate event F1 against the hand labels ≥ **0.95 ×** the baseline's F1 against the
   same labels. Without labels: candidate F1 against the baseline's output ≥ 0.95.
2. **Cost:** candidate cost ≤ **0.4 ×** baseline cost, measured by the gateway meter. A model with no
   price (NVIDIA catalog) cannot pass this point: a saving that is not measured is not claimed.

Measure per task: `timeline` = event F1, events matched on (date, type) (`scripts/route-eval/compare.ts`).
`case_question` would use the judge of Bài 18 (export answers per tier, `evals/judge.py`); not run here.

    npm run ai:route-eval -- --task timeline --candidate small --baseline large --n 8 \
      --min-quality-ratio 0.95 --max-cost-ratio 0.4 --max-calls 16 --budget-usd 1

Hand labels (at least 15 cases): `evals/routing/timeline-labels.jsonl`, one line per case,
`{"caseTitle": ..., "events": [{"date": "YYYY-MM-DD", "eventType": ..., "title": ...}]}`, written from
the documents without looking at either model's output.

## Results

TODO after the run: cases, calls, F1 table (candidate vs baseline output, both vs labels), cost per tier,
decision per task. The demo database has 8 cases; the handout's 30 needs more synthetic cases.

| task | cases | candidate F1 vs labels | baseline F1 vs labels | candidate F1 vs baseline | cost candidate / baseline | decision |
|---|---|---|---|---|---|---|
| timeline | | | | | | |

## Notes

- The circuit breaker state lives in each process (`packages/ai/src/gateway/router.ts`): with N replicas a
  failing tier is tried up to 5 × N times before every replica skips it.
- `overreach_check` (Bài 26) starts on `small>large`: it is a yes/no classifier, and its false-positive
  rate is measured on its own (`redteam.md`).
