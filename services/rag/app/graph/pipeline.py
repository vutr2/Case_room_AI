"""Assemble the retrieval pipeline as a LangGraph state graph (Handout 2, Bài 15).

    START -> route -> (vector | vector + graph, in parallel) -> fuse -> rerank -> grade
          grade -> rewrite -> route        (at most max_rewrites times)
          grade -> check -> END

Why LangGraph rather than if/else: the state is a typed object and each node returns only what it
changes, so nodes are tested one by one; parallel branches and the loop are declared, not
hand-managed threads; and the same model is reused for the agent in Handout 3. Without branches,
loops or a trace to keep, a plain function would be simpler.

The trap: vector and graph join fuse through TWO plain edges, not add_edge(["vector", "graph"],
"fuse"). That join form waits for both and would hang when route picks vector alone. With two
plain edges, when both run in the same step, fuse still runs only once, in the next step.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from ..telemetry import traced_node
from . import nodes
from .state import RetrievalState

if TYPE_CHECKING:
    from ..resources import Resources


# Supersteps of one pass: route, vector|graph, fuse, rerank, grade, rewrite (plus check at the end).
STEPS_PER_PASS = 6


def pipeline_config(max_rewrites: int) -> RunnableConfig:
    """The invoke config: a recursion limit just above what max_rewrites allows.

    LangGraph's default limit (10 000 steps here) would let a looping bug run thousands of
    searches before failing; this one fails after one pass too many.
    """
    return {"recursion_limit": STEPS_PER_PASS * (max_rewrites + 1) + 2}


def build_pipeline(res: Resources) -> CompiledStateGraph[RetrievalState, None, RetrievalState, RetrievalState]:
    """Add every node with `res` bound by functools.partial, wire the edges above, and compile.

    Each node runs inside a `rag.<node>` span (Handout 3, Bài 24; a no-op without tracing).

    The thresholds of the grade decision come from the settings once, at build time.
    """
    settings = res.settings
    graph = StateGraph(RetrievalState)
    graph.add_node("route", traced_node("route", partial(nodes.route, res=res)))
    graph.add_node("vector", traced_node("vector", partial(nodes.vector, res=res)))
    graph.add_node("graph", traced_node("graph", partial(nodes.graph, res=res)))
    graph.add_node("fuse", traced_node("fuse", partial(nodes.fuse, res=res)))
    graph.add_node("rerank", traced_node("rerank", partial(nodes.rerank_node, res=res)))
    graph.add_node("grade", traced_node("grade", partial(nodes.grade, res=res)))
    graph.add_node("rewrite", traced_node("rewrite", partial(nodes.rewrite, res=res)))
    graph.add_node("check", traced_node("check", partial(nodes.check, res=res)))

    graph.add_edge(START, "route")
    graph.add_conditional_edges("route", nodes.pick_branches, ["vector", "graph"])
    graph.add_edge("vector", "fuse")
    graph.add_edge("graph", "fuse")
    graph.add_edge("fuse", "rerank")
    graph.add_edge("rerank", "grade")
    graph.add_conditional_edges(
        "grade",
        partial(nodes.after_grade, threshold=settings.grade_threshold, max_rewrites=settings.max_rewrites),
        ["rewrite", "check"],
    )
    graph.add_edge("rewrite", "route")
    graph.add_edge("check", END)
    return graph.compile()
