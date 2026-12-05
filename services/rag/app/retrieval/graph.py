"""Graph search: from the entities a question names to the chunks that are evidence (Handout 2, Bài 14).

The graph only FINDS chunks. The text given to the LLM is still the chunk's own text from
Postgres (get_chunks_by_ids), so the API contract does not change and every passage can be cited.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..graph.resolve import link_query
from . import cypher_templates as cy

if TYPE_CHECKING:
    from ..resources import Resources


@dataclass
class GraphHit:
    """A chunk found through the graph, its score, and readable paths explaining why (for traces)."""

    chunk_id: int
    score: float
    paths: list[str] = field(default_factory=list)


def graph_search(res: Resources, organization_id: str, case_room_id: str, query: str, limit: int) -> list[GraphHit]:
    """The chunks of one case that are graph evidence for the entities a question names, best first.

    1. link_query finds the vocabulary entities in the question, without an LLM. None found:
       return [] at once, without touching Neo4j.
    2. ENTITY_CHUNKS: +1 per question entity the chunk mentions. A negated mention is kept
       ("không có di căn" is important evidence) but written in `paths`.
    3. RELATION_EVIDENCE: +1 when the chunk states an edge whose BOTH ends are in the question,
       so "trastuzumab -TREATS-> breast cancer" ranks above a chunk naming only one of them.
    4. Sort by score (ties: smaller chunk id first), keep `limit`.
    Both queries filter organization and case, because Entity nodes are shared by every case.
    """
    keys = link_query(query, res.vocab())
    if not keys:
        return []

    params = {"keys": keys, "org": organization_id, "case": case_room_id, "limit": limit * 5}
    scores: defaultdict[int, float] = defaultdict(float)
    paths: defaultdict[int, list[str]] = defaultdict(list)
    driver = res.graph_driver()

    records, _, _ = driver.execute_query(cy.ENTITY_CHUNKS, params)
    for record in records:
        chunk_id: int = record["chunk_id"]
        matched: list[str] = record["keys"]
        scores[chunk_id] += len(matched)
        note = " (negated mention)" if record["negated"] else ""
        paths[chunk_id].append(f"mentions {', '.join(matched)}{note}")

    records, _, _ = driver.execute_query(cy.RELATION_EVIDENCE, params)
    for record in records:
        chunk_id = record["chunk_id"]
        path = f"{record['source']} —{record['type']}→ {record['target']}"
        if record["both_ends"]:
            scores[chunk_id] += 1
        if path not in paths[chunk_id]:
            paths[chunk_id].append(path)

    ranked = sorted(scores, key=lambda chunk_id: (-scores[chunk_id], chunk_id))
    return [GraphHit(chunk_id, scores[chunk_id], paths[chunk_id]) for chunk_id in ranked[:limit]]
