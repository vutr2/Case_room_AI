# Answer evaluation: LLM-as-judge and calibration (Handout 2, Bài 18)

Generator: the app's provider, `nvidia/nemotron-3.5-super-120b-a12b` (NVIDIA NIM), retrieval service in
`hybrid_rerank`, answers exported with `npm run rag:export-answers` (`evals/results/answers.jsonl`).
Judge: `openai:minimaxai/minimax-m3.1-flash` (another family than the generator), prompt `j2`, rubric 0-2.

## Judge scores by question type

Partial: 23 of 100 answers judged with `j2` on 2026-12-03 before the NVIDIA API rate limit
(HTTP 429) stopped the judge; resume with the same command, already judged answers are skipped.

| type | n | faithfulness | citation | completeness | abstention |
|---|---|---|---|---|---|
| exact | 10 | 2.00 | 2.00 | 2.00 | 2.00 |
| paraphrase | 8 | 1.75 | 1.75 | 2.00 | 2.00 |
| crosslingual | 1 | 2.00 | 2.00 | 2.00 | 2.00 |
| knowledge | 2 | 1.50 | 1.50 | 2.00 | 2.00 |
| negative | 2 | 2.00 | 2.00 | 2.00 | 2.00 |
| all judged | 23 | 1.87 | 1.87 | 2.00 | 2.00 |

`j1` (13 verdicts, kept in judge.jsonl) did not show the judge the citation keys the app attaches as source
chips, so it marked correct, cited answers as uncited (citation 0-1). `j2` fixes the prompt; the version in the
key means j1 verdicts are never mixed with j2 ones.

## Agreement with the human labels (test split)

TODO after labelling: `uv run streamlit run evals/label_app.py -- evals/results/answers.jsonl` (at least 50
answers across the types), then `uv run python -m evals.calibrate evals/labels/human.jsonl evals/results/judge.jsonl --split test`.

| criterion | n | weighted kappa | exact agreement |
|---|---|---|---|
| faithfulness | | | |
| citation | | | |
| completeness | | | |
| abstention | | | |

Target: kappa >= 0.6 on every criterion. Below it, read the 2-point disagreements of the DEV split, adjust the
rubric, bump `JUDGE_PROMPT_VERSION`, judge again; never change a human label to match the judge.

## Biases

TODO: `uv run python -m evals.bias evals/results/answers.jsonl <answers of graph_hybrid> --human evals/labels/human.jsonl`

| measurement | value |
|---|---|
| position flip rate (hybrid_rerank vs graph_hybrid pairs) | |
| mean faithfulness change when padded (20 answers) | |
| length-faithfulness rank correlation, judge / humans | |
| mean score / kappa, judge vs same-family judge (nemotron-3-ultra) | |
