"""A small fixed corpus and question set for retrieval regression tests (Handout 2, Bài 15).

tests/snapshots/retrieve_before_pipeline.json holds what retrieve() returned for these questions
BEFORE it was split into hybrid_candidates / rerank / finalize; test_pipeline.py checks that the
old modes still return exactly that.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import psycopg

from app.schemas import RetrieveRequest

from .fakes import fake_embed

SNAPSHOT_PATH = Path(__file__).parent / "snapshots" / "retrieve_before_pipeline.json"
ORG, CASE = "org-snap", "case-snap"

CASE_TEXTS = [
    ("pathology", "HER2 dương tính (3+). ER âm tính (0%). Ki-67: 45%. Ung thư biểu mô thể ống xâm nhập."),
    ("pathology", "Không ghi nhận di căn hạch nách trên mẫu sinh thiết."),
    ("echo", "Siêu âm tim: LVEF 62%, không rối loạn vận động vùng."),
    ("echo", "Siêu âm tim kiểm soát: LVEF 48%, giảm 14 điểm so với ban đầu."),
    ("plan", "Kế hoạch: hóa trị tân bổ trợ TCHP 6 chu kỳ gồm docetaxel, carboplatin, trastuzumab, pertuzumab."),
    ("plan", "Tạm ngưng trastuzumab, hội chẩn tim mạch, đánh giá lại LVEF sau 3 tuần."),
]
KNOWLEDGE_TEXTS = [
    ("gl-her2-cardio", "guideline", "Hold trastuzumab when LVEF falls 10 points or more and below 50 percent."),
    ("gl-her2-cardio", "guideline", "Repeat echocardiogram every 3 months during anti-HER2 therapy."),
    ("lit-cardio", "literature", "Cardiotoxicity occurred in 7.5 percent of patients treated with trastuzumab."),
]
QUESTIONS = [
    ("LVEF giảm có tạm ngưng trastuzumab không?", ["document", "guideline", "literature"]),
    ("HER2 và ER của bệnh nhân?", ["document"]),
    ("kế hoạch hóa trị", ["document", "guideline"]),
    ("di căn hạch", ["document"]),
    ("echocardiogram schedule", ["guideline", "literature"]),
]
MODES = ("bm25", "dense", "hybrid", "hybrid_rerank")


def seed(conn: psycopg.Connection) -> None:
    """Insert the fixed case chunks and knowledge chunks (vectors from fake_embed, so dense is deterministic)."""
    rows: list[tuple[Any, ...]] = []
    for part, (source, text) in enumerate(CASE_TEXTS, start=1):
        rows.append(("document", ORG, CASE, source, f"Report {source}", part, text, None))
    for part, (source, kind, text) in enumerate(KNOWLEDGE_TEXTS, start=1):
        rows.append((kind, None, None, source, f"Title {source}", part, text, f"Ref {source}"))
    for kind, org, case, source, title, part, text, reference in rows:
        conn.execute(
            """INSERT INTO chunks (kind, organization_id, case_room_id, source_id, title, language, strategy,
                   part, parts, char_start, char_end, text, reference, embedding)
               VALUES (%s, %s, %s, %s, %s, 'vi', 'section', %s, %s, 0, %s, %s, %s, %s)""",
            (
                kind,
                org,
                case,
                source,
                title,
                part,
                part,
                len(text),
                text,
                reference,
                fake_embed([f"{title}\n{text}"])[0],
            ),
        )


def requests() -> list[RetrieveRequest]:
    """The question set as RetrieveRequest objects, limit 5."""
    return [
        RetrieveRequest.model_validate(
            {"organizationId": ORG, "caseRoomId": CASE, "query": query, "limit": 5, "kinds": kinds}
        )
        for query, kinds in QUESTIONS
    ]


def load_snapshot() -> dict[str, list[list[list[Any]]]]:
    """mode -> one list per question of [source_id, part, kind, score rounded to 9 digits]."""
    data: dict[str, list[list[list[Any]]]] = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    return data
