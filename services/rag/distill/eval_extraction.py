"""Student vs teacher on the hand-labelled gold set (Handout 4, Bài 29).

    # the teacher row comes from the exported extractions: no model call
    uv run python -m distill.eval_extraction
    # with students served by mlx_lm.server (one per port), at most --limit calls each
    uv run python -m distill.eval_extraction --student student-1.5b=http://127.0.0.1:8080/v1 --limit 40
    # also time the live teacher (calls the real provider, --limit calls)
    uv run python -m distill.eval_extraction --live-teacher --limit 40

The decision rule (`decide`) was written in evals/results/distill.md BEFORE the first run.
The report holds metrics only: no chunk text and no model output (nothing clinical is logged).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import statistics
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.graph.extract import validate_extraction
from app.graph.ontology import Entity, Extraction
from app.graph.resolve import surface_key

DATA = Path(__file__).resolve().parent.parent / "data" / "distill"
RESULTS = Path(__file__).resolve().parent.parent / "evals" / "results"

EntityKey = tuple[str, str, bool, str | None]
# ">=" in the decision rule, despite float rounding (0.9 * 0.8 == 0.7200000000000001).
EPS = 1e-9


@dataclass(frozen=True)
class PRF:
    """Micro-averaged precision, recall and F1."""

    precision: float
    recall: float
    f1: float


def normalize_value(value: str | None) -> str | None:
    """A value as compared: NFC, casefolded, without whitespace ("3 +" == "3+"); None and "" are None."""
    if value is None:
        return None
    folded = re.sub(r"\s+", "", unicodedata.normalize("NFC", value).casefold())
    return folded or None


def entity_key(e: Entity) -> EntityKey:
    """(type, surface_key(name), negated, normalized value): two mentions are the same entity iff keys are equal."""
    return (e.type, surface_key(e.name), e.negated, normalize_value(e.value))


def _counts(pred: Sequence[Extraction], gold: Sequence[Extraction]) -> tuple[int, int, int]:
    """TP, FP, FN summed over chunks; each chunk's entities are compared as multisets of entity_key."""
    if len(pred) != len(gold):
        raise ValueError(f"{len(pred)} predictions for {len(gold)} gold chunks")
    tp = fp = fn = 0
    for p, g in zip(pred, gold, strict=True):
        p_keys = Counter(entity_key(e) for e in p.entities)
        g_keys = Counter(entity_key(e) for e in g.entities)
        hit = sum((p_keys & g_keys).values())
        tp += hit
        fp += sum(p_keys.values()) - hit
        fn += sum(g_keys.values()) - hit
    return tp, fp, fn


def entity_prf(pred: Sequence[Extraction], gold: Sequence[Extraction]) -> PRF:
    """Micro P/R/F1 of entities, chunk i of `pred` against chunk i of `gold`.

    Convention: with no entity on either side (TP = FP = FN = 0) P = R = F1 = 1.0: nothing was
    to be found and nothing was invented. With predictions but no gold, R = 1.0 and P = 0.0;
    with gold but no predictions, P = 1.0 and R = 0.0. F1 is 0.0 when P + R = 0.
    """
    tp, fp, fn = _counts(pred, gold)
    if tp + fp + fn == 0:
        return PRF(1.0, 1.0, 1.0)
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return PRF(precision, recall, f1)


def negation_pairs(pred: Sequence[Extraction], gold: Sequence[Extraction]) -> tuple[int, int]:
    """(agreeing, matched) negation flags over entities that match on type and name.

    In each chunk, entities are grouped by (type, surface_key(name)); a group with p predicted and
    g gold mentions gives min(p, g) matched pairs. Pairs are formed so that as many flags as
    possible agree (an upper bound when one name appears several times with mixed flags; in
    practice a name rarely appears twice in a chunk). Unmatched entities are ignored: they are
    already counted by entity_prf.
    """
    agree = matched = 0
    for p, g in zip(pred, gold, strict=True):
        p_groups: dict[tuple[str, str], Counter[bool]] = {}
        g_groups: dict[tuple[str, str], Counter[bool]] = {}
        for entities, groups in ((p.entities, p_groups), (g.entities, g_groups)):
            for e in entities:
                groups.setdefault((e.type, surface_key(e.name)), Counter())[e.negated] += 1
        for key, g_flags in g_groups.items():
            p_flags = p_groups.get(key)
            if p_flags is None:
                continue
            matched += min(p_flags.total(), g_flags.total())
            agree += min(p_flags[True], g_flags[True]) + min(p_flags[False], g_flags[False])
    return agree, matched


def negation_accuracy(pred: Sequence[Extraction], gold: Sequence[Extraction]) -> float:
    """Share of matched entities (same type and name) whose `negated` flag agrees; 1.0 when none matched.

    The most important safety metric: "no metastasis" read as "metastasis" is the worst error.
    """
    agree, matched = negation_pairs(pred, gold)
    return agree / matched if matched else 1.0


def parses(raw: str) -> bool:
    """Whether a raw answer is a valid Extraction (JSON, schema), after removing a code fence."""
    from app.graph.local_extractor import parse_extraction

    try:
        parse_extraction(raw)
    except ValueError:
        return False
    return True


def json_valid_rate(raw_outputs: Sequence[str]) -> float:
    """Share of raw first answers that parse as an Extraction; 1.0 for no output."""
    if not raw_outputs:
        return 1.0
    return sum(parses(raw) for raw in raw_outputs) / len(raw_outputs)


def evidence_valid_rate(pred: Sequence[Extraction], chunks: Sequence[str]) -> float:
    """Share of predicted entities kept by validate_extraction (the production check); 1.0 for none."""
    total = kept = 0
    for extraction, text in zip(pred, chunks, strict=True):
        total += len(extraction.entities)
        kept += len(validate_extraction(extraction, text)[0].entities)
    return kept / total if total else 1.0


def latency_summary(ms: Sequence[float]) -> dict[str, float]:
    """n, mean, p50 and p95 of latencies in milliseconds (all 0.0 for no sample)."""
    if not ms:
        return {"n": 0, "mean": 0.0, "p50": 0.0, "p95": 0.0}
    if len(ms) == 1:
        return {"n": 1, "mean": ms[0], "p50": ms[0], "p95": ms[0]}
    cuts = statistics.quantiles(ms, n=100, method="inclusive")
    return {"n": len(ms), "mean": statistics.fmean(ms), "p50": statistics.median(ms), "p95": cuts[94]}


@dataclass(frozen=True)
class Scores:
    """One row of the results table."""

    name: str
    f1_gold: float
    f1_teacher: float
    negation_accuracy: float
    negation_matched: int
    json_valid: float | None
    evidence_valid: float
    latency_ms: dict[str, float] = field(default_factory=dict)
    machine_minutes_per_1k: float | None = None
    usd_per_1k: float | None = None


def score(
    name: str,
    pred: Sequence[Extraction],
    gold: Sequence[Extraction],
    teacher: Sequence[Extraction],
    texts: Sequence[str],
    raw: Sequence[str] | None = None,
    ms: Sequence[float] = (),
    usd_per_1k: float | None = None,
) -> Scores:
    """Every metric for one model. `pred` is RAW (before validation): evidence validity is measured
    on it, then F1 and negation use the validated extraction, which is what production stores."""
    validated = [validate_extraction(extraction, text)[0] for extraction, text in zip(pred, texts, strict=True)]
    agree, matched = negation_pairs(validated, gold)
    latency = latency_summary(ms)
    return Scores(
        name=name,
        f1_gold=entity_prf(validated, gold).f1,
        f1_teacher=entity_prf(validated, teacher).f1,
        negation_accuracy=agree / matched if matched else 1.0,
        negation_matched=matched,
        json_valid=None if raw is None else json_valid_rate(raw),
        evidence_valid=evidence_valid_rate(pred, texts),
        latency_ms=latency,
        machine_minutes_per_1k=latency["mean"] * 1000 / 60_000 if ms else None,
        usd_per_1k=usd_per_1k,
    )


def decide(teacher: Scores, student: Scores) -> tuple[bool, list[str]]:
    """The rule written before the run: replace iff F1(gold) >= 0.9 x teacher's, negation accuracy
    >= teacher's - 2 points, and JSON valid >= 98%. Returns (replace, the failed conditions)."""
    failed: list[str] = []
    if student.f1_gold < 0.9 * teacher.f1_gold - EPS:
        failed.append(f"F1 vs gold {student.f1_gold:.3f} < 0.9 x {teacher.f1_gold:.3f}")
    if student.negation_accuracy < teacher.negation_accuracy - 0.02 - EPS:
        failed.append(f"negation {student.negation_accuracy:.3f} < {teacher.negation_accuracy:.3f} - 0.02")
    if student.json_valid is None or student.json_valid < 0.98 - EPS:
        failed.append(f"JSON valid {student.json_valid} < 0.98")
    return not failed, failed


# --- runner -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class GoldChunk:
    """A hand-labelled test chunk and the teacher's exported (validated) extraction of it."""

    chunk_id: int
    title: str
    text: str
    gold: Extraction
    teacher: Extraction


def load_gold(gold_path: Path, examples_path: Path, limit: int | None = None) -> list[GoldChunk]:
    """gold.jsonl joined with the teacher targets of test.examples.jsonl on chunk_id (first `limit`)."""
    from distill.label_gold import load_jsonl

    teacher = {int(row["chunk_id"]): Extraction.model_validate(row["target"]) for row in load_jsonl(examples_path)}
    chunks = [
        GoldChunk(
            chunk_id=int(row["chunk_id"]),
            title=row["title"],
            text=row["text"],
            gold=Extraction.model_validate(row["gold"]),
            teacher=teacher.get(int(row["chunk_id"]), Extraction()),
        )
        for row in load_jsonl(gold_path)
    ]
    return chunks[:limit] if limit else chunks


RawCall = Callable[[str, str], str]


def student_call(base_url: str, model: str, timeout: float = 120.0) -> RawCall:
    """(title, text) -> the student's raw FIRST answer, without retry: JSON validity is measured on it."""
    from langchain_core.messages import HumanMessage, SystemMessage
    from langchain_openai import ChatOpenAI
    from pydantic import SecretStr

    from app.graph.extract import SYSTEM_PROMPT, USER_PROMPT

    chat = ChatOpenAI(
        base_url=base_url, api_key=SecretStr("local"), model=model, temperature=0, max_retries=0, timeout=timeout
    )

    def call(title: str, text: str) -> str:
        """One request with the training prompts."""
        answer = chat.invoke([SystemMessage(SYSTEM_PROMPT), HumanMessage(USER_PROMPT.format(title=title, text=text))])
        return answer.content if isinstance(answer.content, str) else json.dumps(answer.content)

    return call


def teacher_call() -> RawCall:
    """(title, text) -> the live teacher's answer as JSON ("" when the call fails), via the production extractor."""
    from app.config import Settings
    from app.resources import Resources

    extractor = Resources(Settings()).extractor()

    def call(title: str, text: str) -> str:
        """One structured-output call; a failed call counts as invalid output."""
        try:
            return extractor.invoke({"title": title, "text": text}).model_dump_json()
        except Exception:  # noqa: BLE001  (any provider error is an invalid answer here)
            return ""

    return call


def run_calls(call: RawCall, chunks: Sequence[GoldChunk]) -> tuple[list[str], list[Extraction], list[float]]:
    """Call the model once per chunk, sequentially: raw answers, parsed (empty when broken), latencies (ms)."""
    from app.graph.local_extractor import parse_extraction

    raw: list[str] = []
    parsed: list[Extraction] = []
    ms: list[float] = []
    for chunk in chunks:
        start = time.perf_counter()
        answer = call(chunk.title, chunk.text)
        ms.append((time.perf_counter() - start) * 1000)
        raw.append(answer)
        try:
            parsed.append(parse_extraction(answer))
        except ValueError:
            parsed.append(Extraction())
    return raw, parsed, ms


def markdown(rows: Sequence[Scores], decisions: Mapping[str, tuple[bool, list[str]]]) -> str:
    """The results table of distill.md, plus one decision line per student."""

    def pct(value: float | None) -> str:
        """A rate as a percentage, "n/a" when not measured."""
        return "n/a" if value is None else f"{value:.1%}"

    lines = [
        "| Model | F1 vs gold | F1 vs teacher | Negation acc. (n) | JSON valid | Evidence valid "
        "| p50 / p95 ms | Per 1 000 chunks |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        latency = f"{row.latency_ms['p50']:.0f} / {row.latency_ms['p95']:.0f}" if row.latency_ms.get("n") else "n/a"
        cost = "n/a"
        if row.usd_per_1k is not None:
            cost = f"{row.usd_per_1k:.2f} USD"
        elif row.machine_minutes_per_1k is not None:
            cost = f"0 USD API + {row.machine_minutes_per_1k:.0f} min machine"
        lines.append(
            f"| {row.name} | {row.f1_gold:.3f} | {row.f1_teacher:.3f} "
            f"| {pct(row.negation_accuracy)} ({row.negation_matched}) "
            f"| {pct(row.json_valid)} | {pct(row.evidence_valid)} | {latency} | {cost} |"
        )
    for name, (replace, failed) in decisions.items():
        lines.append("")
        lines.append(
            f"- {name}: {'REPLACE' if replace else 'KEEP TEACHER'}" + (f" ({'; '.join(failed)})" if failed else "")
        )
    return "\n".join(lines)


def main() -> None:
    """Score the teacher (exported extractions) and each --student on the gold set; write JSON and print the table."""
    parser = argparse.ArgumentParser(description="Student vs teacher extraction on the gold set.")
    parser.add_argument("--gold", type=Path, default=DATA / "gold.jsonl")
    parser.add_argument("--examples", type=Path, default=DATA / "test.examples.jsonl")
    parser.add_argument(
        "--student",
        action="append",
        default=[],
        help="label=base_url[#model], e.g. student-1.5b=http://127.0.0.1:8080/v1",
    )
    parser.add_argument(
        "--live-teacher", action="store_true", help="also time the teacher on --limit chunks (real calls)"
    )
    parser.add_argument(
        "--teacher-usd-per-1k", type=float, default=None, help="teacher cost per 1 000 chunks, from the meter"
    )
    parser.add_argument("--limit", type=int, default=40, help="cap on chunks, so on calls per model")
    args = parser.parse_args()

    chunks = load_gold(args.gold, args.examples, args.limit)
    if not chunks:
        raise SystemExit(f"no gold labels in {args.gold}: run distill/label_gold.py first")
    gold = [c.gold for c in chunks]
    teacher = [c.teacher for c in chunks]
    texts = [c.text for c in chunks]

    raw_teacher: list[str] | None = None
    ms_teacher: list[float] = []
    if args.live_teacher:
        raw_teacher, _, ms_teacher = run_calls(teacher_call(), chunks)
    rows = [score("teacher", teacher, gold, teacher, texts, raw_teacher, ms_teacher, args.teacher_usd_per_1k)]

    decisions: dict[str, tuple[bool, list[str]]] = {}
    for spec in args.student:
        label, _, target = spec.partition("=")
        base_url, _, model = target.partition("#")
        raw, parsed, ms = run_calls(student_call(base_url, model or "default_model"), chunks)
        rows.append(score(label, parsed, gold, teacher, texts, raw, ms))
        decisions[label] = decide(rows[0], rows[-1])

    report = {
        "date": dt.date.today().isoformat(),
        "n_chunks": len(chunks),
        "rows": [asdict(row) for row in rows],
        "decisions": {name: {"replace": replace, "failed": failed} for name, (replace, failed) in decisions.items()},
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    out = RESULTS / f"distill-{report['date']}.json"
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(markdown(rows, decisions))
    print(f"\nwritten: {out}")


if __name__ == "__main__":
    main()
