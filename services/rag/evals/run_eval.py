"""Run the golden set v2 under every retrieval mode and report by question type (Handout 2, Bài 17).

Calls retrieve() directly (no HTTP), so the latency measured is retrieval's own. The models are
loaded once and shared by every mode through Resources.with_settings.

    uv run python -m evals.run_eval                                    # all five modes
    uv run python -m evals.run_eval --modes hybrid_rerank graph_hybrid

Writes evals/results/<date>.json (for gate.py and threshold_sweep.py) and <date>.md (for people).
Answerable questions are scored with hit@5, recall@10 (snippet recall), MRR and nDCG@10;
negative questions only with rejection (threshold_sweep.py).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
import time
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, TypedDict

from app.config import Settings
from app.resources import Resources
from app.retrieval.service import retrieve
from app.schemas import RetrieveRequest
from evals.fixtures import case_ids, read_jsonl
from evals.metrics import RelevantSnippet, hit_at_k, is_relevant, ndcg_at_k, reciprocal_rank, snippet_recall

EVALS = Path(__file__).resolve().parent
GOLDEN = EVALS / "golden" / "v2.jsonl"
RESULTS = EVALS / "results"
MODES = ("bm25", "dense", "hybrid", "hybrid_rerank", "graph_hybrid")
METRICS = ("hit@5", "recall@10", "mrr", "ndcg@10")
TYPES = ("exact", "paraphrase", "crosslingual", "knowledge", "relational", "multihop", "negative")
K = 10


class GoldenQuestion(TypedDict):
    """One line of v2.jsonl."""

    id: str
    type: str
    case: str
    query: str
    kinds: list[str]
    relevant: list[RelevantSnippet]
    notes: str


@dataclass
class QueryResult:
    """How one mode did on one question: the metrics, the best rerank score and the latency."""

    qid: str
    type: str
    mode: str
    top_score: float | None
    latency_ms: float
    metrics: dict[str, float]


def load_questions(path: Path) -> list[GoldenQuestion]:
    """Every question of the golden set, in file order."""
    questions: list[GoldenQuestion] = [row for row in read_jsonl(path)]  # type: ignore[misc]
    return questions


def score_question(question: GoldenQuestion, passages: Sequence[str]) -> dict[str, float]:
    """The four ranking metrics of one answerable question (empty for a negative one)."""
    relevant = question["relevant"]
    if not relevant:
        return {}
    snippets = [item["snippet"] for item in relevant]
    relevance = [is_relevant(p, snippets) for p in passages]
    return {
        "hit@5": hit_at_k(relevance, 5),
        "recall@10": snippet_recall(passages, relevant, K) or 0.0,
        "mrr": reciprocal_rank(relevance),
        "ndcg@10": ndcg_at_k(passages, relevant, K) or 0.0,
    }


def run_mode(res: Resources, questions: Sequence[GoldenQuestion], ids: dict[str, tuple[str, str]]) -> list[QueryResult]:
    """Ask every question once in this Resources' mode; time each retrieve() call."""
    results: list[QueryResult] = []
    for question in questions:
        organization_id, case_room_id = ids[question["case"]]
        request = RetrieveRequest.model_validate(
            {
                "organizationId": organization_id,
                "caseRoomId": case_room_id,
                "query": question["query"],
                "limit": K,
                "kinds": question["kinds"],
            }
        )
        started = time.perf_counter()
        passages = retrieve(request, res).passages
        latency_ms = (time.perf_counter() - started) * 1000
        results.append(
            QueryResult(
                qid=question["id"],
                type=question["type"],
                mode=res.settings.retrieval_mode,
                top_score=passages[0].score if passages else None,
                latency_ms=latency_ms,
                metrics=score_question(question, [p.text for p in passages]),
            )
        )
    return results


def summarize(results: Sequence[QueryResult]) -> dict[str, Any]:
    """{mode: {type: {metric: mean}}, "latency": {mode: {p50, p95}}} from the per-question results."""
    sums: defaultdict[tuple[str, str, str], list[float]] = defaultdict(list)
    latencies: defaultdict[str, list[float]] = defaultdict(list)
    for r in results:
        latencies[r.mode].append(r.latency_ms)
        for metric, value in r.metrics.items():
            sums[(r.mode, r.type, metric)].append(value)
            sums[(r.mode, "all answerable", metric)].append(value)
    summary: dict[str, Any] = {}
    for (mode, kind, metric), values in sums.items():
        summary.setdefault(mode, {}).setdefault(kind, {})[metric] = round(statistics.fmean(values), 4)
    summary["latency"] = {
        mode: {
            "p50": round(statistics.median(values), 1),
            "p95": round(statistics.quantiles(values, n=20)[18], 1) if len(values) >= 2 else round(values[0], 1),
        }
        for mode, values in latencies.items()
    }
    return summary


def run(golden_path: Path, modes: Sequence[str], k: int = K) -> dict[str, Any]:
    """Run every mode on the golden set; return the summary plus every per-question result.

    k is fixed at 10 by the metrics (hit@5, recall@10, nDCG@10); it is a parameter so a reader of
    the results knows which cut they used.
    """
    questions = load_questions(golden_path)
    ids = case_ids()
    base = Resources(Settings())
    try:
        base.pool()
        base.embedder()
        if any(mode in ("hybrid_rerank", "graph_hybrid") for mode in modes):
            base.reranker()
        results: list[QueryResult] = []
        for mode in modes:
            res = base.with_settings(base.settings.model_copy(update={"retrieval_mode": mode}))
            mode_results = run_mode(res, questions, ids)
            results += mode_results
            p50 = statistics.median(r.latency_ms for r in mode_results)
            print(f"  {mode:14} {len(mode_results)} questions, p50 {p50:.0f} ms")
    finally:
        base.close()
    return {"k": k, "golden": golden_path.name, "summary": summarize(results), "queries": [asdict(r) for r in results]}


def markdown(report: dict[str, Any]) -> str:
    """One table per mode (rows: question types, columns: metrics), then the latency table."""
    summary = report["summary"]
    lines = [f"# Retrieval eval, golden set {report['golden']} ({dt.date.today().isoformat()})", ""]
    for mode in [m for m in MODES if m in summary]:
        lines += [f"## {mode}", "", "| type | " + " | ".join(METRICS) + " |", "|---" * (len(METRICS) + 1) + "|"]
        for kind in [*TYPES, "all answerable"]:
            row = summary[mode].get(kind)
            if row:
                lines.append(f"| {kind} | " + " | ".join(f"{row[m]:.3f}" for m in METRICS) + " |")
        lines.append("")
    lines += ["## Latency (ms per retrieve call)", "", "| mode | p50 | p95 |", "|---|---|---|"]
    for mode, values in summary["latency"].items():
        lines.append(f"| {mode} | {values['p50']:.0f} | {values['p95']:.0f} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    """Parse --modes and --golden, run, write <date>.json and <date>.md in evals/results."""
    parser = argparse.ArgumentParser(description="Run the golden set under several retrieval modes.")
    parser.add_argument("--modes", nargs="+", default=list(MODES), choices=MODES)
    parser.add_argument("--golden", type=Path, default=GOLDEN)
    parser.add_argument("--out", type=Path, default=None, help="output path without suffix (default: results/<date>)")
    args = parser.parse_args()
    report = run(args.golden, args.modes)
    out = args.out or RESULTS / dt.date.today().isoformat()
    out.with_name(f"{out.name}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    out.with_name(f"{out.name}.md").write_text(markdown(report), encoding="utf-8")
    print(f"Wrote {out.name}.json and {out.name}.md in {out.parent}")


if __name__ == "__main__":
    main()
