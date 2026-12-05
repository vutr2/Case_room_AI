# Entity resolution: choosing resolve_threshold (Handout 2, Bài 13)

`uv run python -m evals.run_resolution`, embedder BAAI/bge-m3, 100 vocabulary entries
(`data/vocab/entities.csv`), 85 gold rows (`data/vocab/resolution_gold.csv`) taken from the names the
real extraction model produced on the demo cases (Bài 12 cache); 28 of them should stay `new`.

| threshold | correct | wrong_merge | missed | exact | synonym | embedding | new |
|---|---|---|---|---|---|---|---|
| 0.70 | 76 | 3 | 6 | 26 | 15 | 13 | 31 |
| 0.75 | 76 | 2 | 7 | 26 | 15 | 11 | 33 |
| **0.80** | **74** | **0** | 11 | 26 | 15 | 5 | 39 |
| 0.85 | 70 | 0 | 15 | 26 | 15 | 1 | 43 |
| 0.90 | 69 | 0 | 16 | 26 | 15 | 0 | 44 |
| 0.95 | 69 | 0 | 16 | 26 | 15 | 0 | 44 |

## Choice: 0.80

It is the lowest threshold with no wrong merge. In medicine a wrong merge is worse than a miss: a miss
only leaves a separate node (the graph is sparser), a wrong merge creates false relations. Below 0.80
the embedding step merges entities that must stay apart:

- 0.70: `BRCA1/2` -> BRCA1 (0.741)
- 0.75 and 0.70: `ovarian cancer` -> **breast cancer** (0.788), `pulmonary metastases` -> **brain metastases** (0.790)

Compared with the handout's starting value 0.85, 0.80 recovers 4 more correct matches (e.g.
`pancreatic ductal adenocarcinoma` -> pancreatic cancer) at no wrong merge.

## What is still missed at 0.80 (11 rows)

Names with extra words that pull the embedding away from the short canonical name:
`left breast cancer` (0.767), `pancreatic head adenocarcinoma` (0.782), `ultrasound-guided core biopsy`
(0.765), `PD-L1 (22C3)` (0.751), `đột biến EGFR exon 19` (0.703), `Troponin I` (0.643), `right upper lobe
adenocarcinoma` (0.682), `Acute decompensated heart failure with reduced ejection fraction` (0.676),
`Phân suất tống máu thất trái (LVEF)` (0.548), and the two MSI phrasings (0.437, 0.576).

Lowering the threshold to catch them would bring the wrong merges back. The safer fix is the vocabulary:
add these frequent phrasings as synonyms (exact, no embedding), and review the `new` nodes the graph
build creates (see the Bài 13 self-check question 3).

Type safety works as designed: `LVEF`, `creatinine`, `NT-proBNP` and `Troponin` extracted as BIOMARKER
stay `new` even though the vocabulary has them as LAB_TEST; the type must match.
