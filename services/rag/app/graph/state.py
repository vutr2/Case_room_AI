"""The state that flows through the LangGraph retrieval pipeline (Handout 2, Bài 15).

LangGraph reads the state's shape from this TypedDict. total=False: a node returns only the
fields it changes, and LangGraph merges them into the state.

Who writes each field:
    request, query         the caller (rewrite overwrites query)
    entity_keys, branches  route
    vector_hits            vector
    graph_hits             graph (route clears it when the graph branch does not run)
    candidates             fuse, then rerank
    rewrites               the caller (0), then rewrite
    passages               check, and only check: every way out goes through the guard
    trace                  every node

Only `trace` has a reducer (operator.add): vector and graph may run in the same step and both
append to it, so LangGraph concatenates the two lists instead of reporting a conflict. The two
branches write their hits to separate fields, so those need no reducer.
"""

import operator
from typing import Annotated, Any, TypedDict

# Real imports, not under TYPE_CHECKING: LangGraph reads these annotations at runtime to build
# the state schema, so the names must exist when the module is imported.
from ..retrieval.service import Candidate
from ..schemas import Passage, RetrieveRequest


class RetrievalState(TypedDict, total=False):
    """Everything the pipeline nodes read and write for one question."""

    request: RetrieveRequest
    query: str
    entity_keys: list[str]
    branches: list[str]
    vector_hits: list[Candidate]
    graph_hits: list[Candidate]
    candidates: list[Candidate]
    rewrites: int
    passages: list[Passage]
    trace: Annotated[list[dict[str, Any]], operator.add]
