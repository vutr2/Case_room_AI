"""Synthetic clinical notes for the distillation data (Handout 4, Bài 27).

    uv run python -m scripts.generate_synthetic_notes --n 1200 --seed 7
    uv run python -m scripts.generate_synthetic_notes --n 1200 --seed 7 --ingest --extract --max-chunks 50

The notes are built from templates and small vocabularies, not by an LLM: generating them costs
nothing, the same seed gives the same notes, and nothing in them can come from a real patient.
They mix eight specialties, English and Vietnamese, negations ("No evidence of", "Không có",
"Chưa dùng"), values ("HER2 3+", "HbA1c 8.1%") and the four relation types of the ontology, so
the teacher has every case to show the student.

--ingest indexes them into a separate synthetic organization ("synthetic-distill", one case per
specialty), invisible to every real organization because retrieval filters on organization and
case. --extract then runs the teacher (settings.extraction_model) through extract_chunks on at
most --max-chunks chunks without a cached extraction: the cap is the spending limit, since the
NVIDIA catalog has no price for the meter.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

Language = Literal["en", "vi"]

ORGANIZATION_ID = "synthetic-distill"
OUT = Path(__file__).resolve().parent.parent / "data" / "distill" / "synthetic_notes.jsonl"


@dataclass(frozen=True)
class Vocabulary:
    """The entities of one specialty, each as (English, Vietnamese)."""

    name: str
    conditions: Sequence[tuple[str, str]]
    medications: Sequence[str]
    procedures: Sequence[tuple[str, str]]
    biomarkers: Sequence[tuple[str, Sequence[str]]]
    labs: Sequence[tuple[str, str, float, float, int]]  # name, unit, low, high, decimals


SPECIALTIES: tuple[Vocabulary, ...] = (
    Vocabulary(
        "breast",
        [
            ("invasive ductal carcinoma", "ung thư biểu mô ống tuyến vú xâm nhập"),
            ("axillary lymph node metastasis", "di căn hạch nách"),
            ("bone metastasis", "di căn xương"),
            ("cardiomyopathy", "bệnh cơ tim"),
        ],
        ["trastuzumab", "pertuzumab", "docetaxel", "letrozole", "tamoxifen"],
        [
            ("core needle biopsy", "sinh thiết lõi kim"),
            ("breast-conserving surgery", "phẫu thuật bảo tồn vú"),
            ("mammography", "chụp nhũ ảnh"),
        ],
        [
            ("HER2", ["3+", "2+", "1+", "0"]),
            ("ER", ["90%", "positive", "negative"]),
            ("PR", ["40%", "negative"]),
            ("Ki-67", ["30%", "45%", "12%"]),
        ],
        [("LVEF", "%", 45, 68, 0), ("CA 15-3", "U/mL", 12, 95, 0)],
    ),
    Vocabulary(
        "lung",
        [
            ("lung adenocarcinoma", "ung thư biểu mô tuyến phổi"),
            ("brain metastasis", "di căn não"),
            ("pleural effusion", "tràn dịch màng phổi"),
            ("interstitial lung disease", "bệnh phổi kẽ"),
        ],
        ["osimertinib", "pembrolizumab", "carboplatin", "pemetrexed"],
        [("EBUS-TBNA", "EBUS-TBNA"), ("PET-CT", "PET-CT"), ("lobectomy", "cắt thùy phổi")],
        [
            ("EGFR", ["exon 19 deletion", "L858R", "wild-type"]),
            ("PD-L1", ["TPS 60%", "TPS 5%", "TPS <1%"]),
            ("ALK", ["negative", "rearranged"]),
        ],
        [("FEV1", "L", 1.2, 3.1, 2), ("CEA", "ng/mL", 1, 40, 1)],
    ),
    Vocabulary(
        "colorectal",
        [
            ("sigmoid colon adenocarcinoma", "ung thư biểu mô tuyến đại tràng sigma"),
            ("liver metastasis", "di căn gan"),
            ("bowel obstruction", "tắc ruột"),
            ("peripheral neuropathy", "bệnh thần kinh ngoại biên"),
        ],
        ["oxaliplatin", "capecitabine", "bevacizumab", "cetuximab"],
        [("colonoscopy", "nội soi đại tràng"), ("sigmoid colectomy", "cắt đại tràng sigma"), ("CT abdomen", "CT bụng")],
        [("KRAS", ["G12D", "wild-type"]), ("MSI", ["MSI-high", "MSS"]), ("BRAF", ["V600E", "wild-type"])],
        [("CEA", "ng/mL", 2, 120, 1), ("Hemoglobin", "g/dL", 8, 14, 1)],
    ),
    Vocabulary(
        "heart_failure",
        [
            ("heart failure with reduced ejection fraction", "suy tim phân suất tống máu giảm"),
            ("atrial fibrillation", "rung nhĩ"),
            ("hyperkalemia", "tăng kali máu"),
            ("acute kidney injury", "tổn thương thận cấp"),
        ],
        ["furosemide", "sacubitril/valsartan", "spironolactone", "bisoprolol", "dapagliflozin"],
        [
            ("echocardiography", "siêu âm tim"),
            ("right heart catheterization", "thông tim phải"),
            ("chest X-ray", "X-quang ngực"),
        ],
        [("NT-proBNP", ["4200 pg/mL", "850 pg/mL"]), ("troponin T", ["negative", "18 ng/L"])],
        [("Potassium", "mmol/L", 3.4, 6.1, 1), ("Creatinine", "mg/dL", 0.8, 2.6, 2), ("LVEF", "%", 20, 40, 0)],
    ),
    Vocabulary(
        "diabetes",
        [
            ("type 2 diabetes mellitus", "đái tháo đường type 2"),
            ("diabetic nephropathy", "bệnh thận do đái tháo đường"),
            ("diabetic retinopathy", "bệnh võng mạc đái tháo đường"),
            ("lactic acidosis", "nhiễm toan lactic"),
        ],
        ["metformin", "insulin glargine", "empagliflozin", "semaglutide"],
        [("fundus examination", "soi đáy mắt"), ("urine albumin test", "xét nghiệm albumin niệu")],
        [("C-peptide", ["low", "normal"])],
        [
            ("HbA1c", "%", 6.1, 11.5, 1),
            ("Fasting glucose", "mmol/L", 5.2, 14.8, 1),
            ("eGFR", "mL/min/1.73m2", 25, 95, 0),
        ],
    ),
    Vocabulary(
        "ckd",
        [
            ("chronic kidney disease stage 4", "bệnh thận mạn giai đoạn 4"),
            ("renal anemia", "thiếu máu do thận"),
            ("secondary hyperparathyroidism", "cường cận giáp thứ phát"),
            ("hypertension", "tăng huyết áp"),
        ],
        ["erythropoietin", "calcitriol", "amlodipine", "sodium bicarbonate"],
        [("renal ultrasound", "siêu âm thận"), ("kidney biopsy", "sinh thiết thận")],
        [("PTH", ["420 pg/mL", "95 pg/mL"])],
        [
            ("Creatinine", "mg/dL", 2.1, 5.8, 2),
            ("Hemoglobin", "g/dL", 7.9, 12.5, 1),
            ("Phosphate", "mg/dL", 3.1, 7.2, 1),
        ],
    ),
    Vocabulary(
        "lymphoma",
        [
            ("diffuse large B-cell lymphoma", "u lympho tế bào B lớn lan tỏa"),
            ("bone marrow involvement", "xâm lấn tủy xương"),
            ("tumor lysis syndrome", "hội chứng ly giải u"),
            ("hepatitis B infection", "nhiễm viêm gan B"),
        ],
        ["rituximab", "cyclophosphamide", "doxorubicin", "allopurinol", "entecavir"],
        [
            ("excisional lymph node biopsy", "sinh thiết hạch"),
            ("bone marrow biopsy", "sinh thiết tủy xương"),
            ("PET-CT", "PET-CT"),
        ],
        [
            ("CD20", ["positive", "negative"]),
            ("BCL2", ["positive", "negative"]),
            ("MYC", ["rearranged", "not rearranged"]),
        ],
        [("LDH", "U/L", 180, 950, 0), ("Uric acid", "mg/dL", 4.1, 11.2, 1)],
    ),
    Vocabulary(
        "liver",
        [
            ("hepatocellular carcinoma", "ung thư biểu mô tế bào gan"),
            ("liver cirrhosis", "xơ gan"),
            ("portal vein thrombosis", "huyết khối tĩnh mạch cửa"),
            ("esophageal varices", "giãn tĩnh mạch thực quản"),
        ],
        ["sorafenib", "atezolizumab", "propranolol", "tenofovir"],
        [("triphasic CT liver", "CT gan ba thì"), ("upper endoscopy", "nội soi thực quản dạ dày"), ("TACE", "TACE")],
        [("AFP", ["1250 ng/mL", "8 ng/mL"]), ("HBsAg", ["positive", "negative"])],
        [("Bilirubin", "mg/dL", 0.6, 3.9, 1), ("Albumin", "g/dL", 2.5, 4.4, 1), ("Platelets", "x10^3/uL", 60, 260, 0)],
    ),
)

SECTIONS: dict[Language, tuple[str, str, str, str]] = {
    "en": ("HISTORY", "FINDINGS", "ASSESSMENT", "PLAN"),
    "vi": ("BỆNH SỬ", "KẾT QUẢ", "ĐÁNH GIÁ", "KẾ HOẠCH"),
}
DOC_TYPES = ("CLINICAL_NOTE", "PATHOLOGY_REPORT", "LAB_RESULT", "CONSULTATION_NOTE")


@dataclass(frozen=True)
class SyntheticNote:
    """One generated note. `synthetic` is always true: it is written into the file and the title."""

    id: str
    specialty: str
    language: Language
    doc_type: str
    date: str
    title: str
    text: str
    synthetic: bool = True


def _cap(text: str) -> str:
    """The text with its first letter in upper case (sentence start), the rest unchanged."""
    return text[:1].upper() + text[1:]


def _lab_value(rng: random.Random, low: float, high: float, decimals: int) -> str:
    """A value in [low, high] with `decimals` decimals."""
    value = rng.uniform(low, high)
    return f"{value:.{decimals}f}" if decimals else str(round(value))


def _sentences(rng: random.Random, vocab: Vocabulary, language: Language) -> dict[str, list[str]]:
    """The sentences of each section: positive and negated mentions, values, and stated relations."""
    vi = language == "vi"
    cond = [c[1] if vi else c[0] for c in vocab.conditions]
    main, other = cond[0], rng.choice(cond[1:])
    absent = rng.choice([c for c in cond[1:] if c != other])
    proc = rng.choice(vocab.procedures)
    procedure = proc[1] if vi else proc[0]
    drug, drug2 = rng.sample(list(vocab.medications), 2)
    marker, values = rng.choice(vocab.biomarkers)
    lab, unit, low, high, decimals = rng.choice(vocab.labs)
    lab_value = _lab_value(rng, low, high, decimals)
    year = rng.randint(2015, 2025)
    if vi:
        return {
            "history": [f"Tiền sử {other} từ năm {year}.", f"Chưa dùng {drug2} trước đây."],
            "findings": [
                f"Đã làm {procedure}, xác định {main}.",
                f"{marker} {rng.choice(values)}.",
                f"{lab}: {lab_value} {unit}.",
                f"Không có {absent}.",
            ],
            "assessment": [
                f"{marker} phù hợp với {main}.",
                rng.choice([f"Chống chỉ định {drug2} do {other}.", f"Không ghi nhận {absent} trên hình ảnh."]),
            ],
            "plan": [f"Bắt đầu {drug} điều trị {main}.", f"Theo dõi {lab} sau 2 tuần."],
        }
    return {
        "history": [f"History of {other} since {year}.", f"Patient has not received {drug2} before."],
        "findings": [
            f"{_cap(procedure)} performed, confirming {main}.",
            f"{marker} {rng.choice(values)}.",
            f"{lab} {lab_value} {unit}.",
            rng.choice([f"No evidence of {absent}.", f"Negative for {absent}."]),
        ],
        "assessment": [
            f"{marker} status is consistent with {main}.",
            rng.choice([f"{_cap(drug2)} is contraindicated because of {other}.", f"{_cap(absent)} ruled out."]),
        ],
        "plan": [f"Start {drug} for {main}.", f"Repeat {lab} in 2 weeks."],
    }


def generate_notes(n: int, seed: int = 7) -> list[SyntheticNote]:
    """`n` synthetic notes; the same n and seed give the same notes (one Random(seed) drives every choice)."""
    rng = random.Random(seed)  # noqa: S311  (reproducible synthetic text, not security)
    notes: list[SyntheticNote] = []
    start = dt.date(2026, 1, 1)
    for i in range(n):
        vocab = rng.choice(SPECIALTIES)
        language: Language = "vi" if rng.random() < 0.5 else "en"
        parts = _sentences(rng, vocab, language)
        headers = SECTIONS[language]
        body = "\n\n".join(
            f"{header}:\n" + " ".join(parts[key])
            for header, key in zip(headers, ("history", "findings", "assessment", "plan"), strict=True)
        )
        banner = (
            "GHI CHÚ GIẢ LẬP, không phải bệnh nhân thật." if language == "vi" else "SYNTHETIC NOTE, not a real patient."
        )
        label = "Ghi chú" if language == "vi" else "Note"
        notes.append(
            SyntheticNote(
                id=f"synthetic-note-{seed}-{i:05d}",
                specialty=vocab.name,
                language=language,
                doc_type=rng.choice(DOC_TYPES),
                date=(start + dt.timedelta(days=rng.randint(0, 330))).isoformat(),
                title=f"[Synthetic] {label} {vocab.name} {i:05d}",
                text=f"{banner}\n\n{body}",
            )
        )
    return notes


def write_notes(notes: Sequence[SyntheticNote], path: Path = OUT) -> None:
    """One JSON line per note, `synthetic: true` included."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for note in notes:
            f.write(json.dumps(asdict(note), ensure_ascii=False) + "\n")


def ingest_notes(notes: Sequence[SyntheticNote]) -> int:
    """Index the notes into the synthetic organization (one case per specialty); returns the chunk count.

    Graph building on ingest is turned off here: extraction runs only through --extract, with its cap.
    """
    from app.config import Settings
    from app.ingest.service import ingest_document
    from app.resources import Resources
    from app.schemas import IngestDocument, IngestRequest

    res = Resources(Settings(graph_build_on_ingest=False))
    try:
        for i, note in enumerate(notes, 1):
            document = IngestDocument(
                id=note.id,
                title=note.title,
                type=note.doc_type,
                date=dt.date.fromisoformat(note.date),
                language=note.language,
                text=note.text,
            )
            ingest_document(
                IngestRequest(
                    organization_id=ORGANIZATION_ID, case_room_id=f"synthetic-{note.specialty}", document=document
                ),
                res,
            )
            if i % 100 == 0:
                print(f"  ingested {i}/{len(notes)}")
        with res.pool().connection() as conn:
            row = conn.execute("SELECT count(*) FROM chunks WHERE organization_id = %s", (ORGANIZATION_ID,)).fetchone()
        return int(row[0]) if row else 0
    finally:
        res.close()


def extract_synthetic(max_chunks: int) -> tuple[int, int]:
    """Run the teacher on at most max_chunks synthetic chunks without a cached extraction.

    Returns (chunks sent, extractions obtained). extract_chunks validates and caches each result;
    dataset.py reads them back from the cache.
    """
    from app.config import Settings
    from app.graph.extract import cache_key, extract_chunks, get_cached
    from app.resources import Resources
    from app.store.chunks import list_case_chunks

    settings = Settings()
    res = Resources(settings)
    try:
        with res.pool().connection() as conn:
            chunks = [
                chunk
                for vocab in SPECIALTIES
                for chunk in list_case_chunks(conn, ORGANIZATION_ID, f"synthetic-{vocab.name}", settings.chunk_strategy)
            ]
            todo = [
                chunk for chunk in chunks if get_cached(conn, cache_key(chunk.text, settings.extraction_model)) is None
            ]
        batch = todo[:max_chunks]
        results = extract_chunks(res, batch) if batch else {}
        return len(batch), len(results)
    finally:
        res.close()


def main() -> None:
    """Generate (and optionally ingest and extract) the synthetic notes."""
    parser = argparse.ArgumentParser(description="Generate synthetic clinical notes for distillation.")
    parser.add_argument("--n", type=int, default=1200)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--ingest", action="store_true", help="index the notes into the synthetic organization")
    parser.add_argument(
        "--extract", action="store_true", help="run the teacher on synthetic chunks without a cache entry"
    )
    parser.add_argument("--max-chunks", type=int, default=50, help="cap on teacher calls for --extract")
    args = parser.parse_args()

    notes = generate_notes(args.n, args.seed)
    write_notes(notes, args.out)
    languages = sum(1 for note in notes if note.language == "vi")
    print(f"{len(notes)} synthetic notes ({languages} Vietnamese) -> {args.out}")
    if args.ingest:
        print(f"{ingest_notes(notes)} chunks in organization {ORGANIZATION_ID}")
    if args.extract:
        sent, obtained = extract_synthetic(args.max_chunks)
        print(f"teacher: {sent} chunks sent, {obtained} extractions cached (cap {args.max_chunks})")


if __name__ == "__main__":
    main()
