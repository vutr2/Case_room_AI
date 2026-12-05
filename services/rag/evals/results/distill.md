# Distillation: student vs teacher extractor (Bài 29)

## Decision rule (written 2026-12-04, before the first run)

Replace the teacher with a student only if **all three** hold on the hand-labelled gold set
(40 chunks of the test split, `data/distill/gold.jsonl`):

1. Entity F1 against gold ≥ 0.9 × the teacher's F1 against gold.
2. Negation accuracy ≥ the teacher's − 2 points. This is the safety metric: "no metastasis" read
   as "metastasis" is the worst error the extractor can make.
3. JSON valid (first answer, before any retry) ≥ 98%.

The check is `distill.eval_extraction.decide`. It is not changed after seeing the numbers.

Even when the rule passes, the replacement is **cancelled** if retrieval drops. To check:
1. Set `EXTRACTION_MODEL=local:default_model`.
2. Rebuild the graph with `scripts/build_graph.py`.
3. Run `evals/run_eval.py --modes graph_hybrid`.
If any metric falls below the Bài 17 baseline by more than the gate's tolerance, keep the teacher.

## Metrics

| Metric | Definition |
| --- | --- |
| F1 vs gold / vs teacher | Micro F1 over chunks. Two entities match when (type, surface_key(name), negated, value without spaces, casefolded) are equal. Scored after `validate_extraction`, as production stores it. |
| Negation accuracy (n) | Over entities that match on type and name: the share whose `negated` flag agrees. n is the number of matched pairs. |
| JSON valid | Share of first answers that parse as an `Extraction` (a code fence is allowed). The teacher uses structured output, so a failed call counts as invalid. |
| Evidence valid | Share of predicted entities kept by `validate_extraction`. For the teacher row this is 1.0 by construction, because exported extractions are already validated. |
| Per 1 000 chunks | Teacher: USD from the meter. Student: 0 USD of API, plus machine minutes (mean latency, one request at a time). It is not free. |

## Results

Not run yet: it needs the gold labels and a trained adapter. Commands, from `services/rag`:

```bash
uv run python -m distill.eval_extraction                         # teacher row only, no model call
uv run --group distill python -m mlx_lm server --model distill/models/extractor-v1 --port 8080 &
uv run python -m distill.eval_extraction --student student-1.5b=http://127.0.0.1:8080/v1 --limit 40
# optional: time the live teacher (40 real calls)
uv run python -m distill.eval_extraction --live-teacher --student student-1.5b=http://127.0.0.1:8080/v1
```

| Model | F1 vs gold | F1 vs teacher | Negation acc. (n) | JSON valid | Evidence valid | p50 / p95 ms | Per 1 000 chunks |
| --- | --- | --- | --- | --- | --- | --- | --- |
| teacher | | 1.000 | | | 1.0 | | |
| student-1.5B | | | | | | | |
| student-3B | | | | | | | |

## Decision

To be filled in after the run, using the rule above, together with the `graph_hybrid` check.
