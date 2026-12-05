"""Entity and relation extraction with LangChain, validated and cached (Handout 2, Bài 12).

Flow for a list of chunks (extract_chunks):
    cache lookup -> one bounded parallel batch to the LLM for the misses
    -> validate_extraction (drop what the chunk does not support) -> put_cached

Why not langchain_experimental's LLMGraphTransformer: it returns no evidence to check, has no
negated/value, and hides the prompt. In medicine, what cannot be checked cannot be used.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, TypedDict, cast

from langchain.chat_models import init_chat_model
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable
from psycopg import Connection
from psycopg.types.json import Jsonb

from .ontology import ALLOWED_PAIRS, ENTITY_TYPES, RELATION_TYPES, Entity, Extraction, Relation

if TYPE_CHECKING:
    from ..resources import Resources
    from ..store.chunks import StoredChunk

logger = logging.getLogger(__name__)

# Bump this whenever the prompt or the ontology changes: it is part of the cache key,
# so old cached extractions stop being used automatically.
PROMPT_VERSION = "v1"

# (sha256 of the chunk text, model name, PROMPT_VERSION)
CacheKey = tuple[str, str, str]


class ExtractInput(TypedDict):
    """What the extractor receives for one chunk."""

    title: str
    text: str


def _pairs_description() -> str:
    """One line per relation type with its allowed source and target entity types, for the prompt."""
    lines = []
    for relation, (sources, targets) in ALLOWED_PAIRS.items():
        lines.append(f"- {relation}: {' or '.join(sorted(sources))} -> {' or '.join(sorted(targets))}")
    return "\n".join(lines)


# No literal braces in this text: ChatPromptTemplate reads {name} as a variable.
SYSTEM_PROMPT = f"""You extract medical entities and relations from one passage of a clinical document.

Rules:
1. Extract only entities of these types: {", ".join(ENTITY_TYPES)}. Ignore everything else
   (people, dates, places, doses on their own).
2. `name` is the entity as written in the passage, without its value: for "HER2 3+" the name
   is "HER2" and the value is "3+".
3. `evidence` is a short quote copied character for character from the passage. Never
   paraphrase, translate, fix spelling or join words from different sentences.
4. When the passage says an entity is absent, ruled out or not given ("không", "không có",
   "chưa", "no", "negative for"), set negated to true.
5. Extract a relation only when the passage states it. Never infer one from medical knowledge.
   Allowed relation types and their entity types (source -> target):
{_pairs_description()}
   Relation types: {", ".join(RELATION_TYPES)}.
6. The passage may be in Vietnamese or English; keep names in the passage's language.
7. If the passage contains no entity of these types, return empty lists."""

USER_PROMPT = "Document title: {title}\n\nPassage:\n{text}"


def build_extractor(
    model_name: str,
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout: float | None = None,
    max_retries: int | None = None,
) -> Runnable[ExtractInput, Extraction]:
    """A runnable that takes {"title": ..., "text": ...} and returns an Extraction.

    model_name is "provider:model" (e.g. "ollama:qwen2.5:7b"), so changing provider is a config
    change. temperature=0 makes the output as repeatable as the provider allows (not a
    guarantee: batching and hardware can still change it). with_structured_output makes the
    model answer in the Extraction schema; validate_extraction still checks the content.

    "local:<model>" (Handout 4, Bài 28) is the distilled student behind a local OpenAI-compatible
    server at `base_url` (settings.local_llm_url): build_local_extractor, which parses and validates
    the answer itself. The cache key holds the model name, so student and teacher results never mix.
    """
    if model_name.startswith("local:"):
        from .local_extractor import DEFAULT_LOCAL_LLM_URL, build_local_extractor

        return build_local_extractor(
            base_url or DEFAULT_LOCAL_LLM_URL,
            model_name.removeprefix("local:"),
            max_retries=1 if max_retries is None else max_retries,
            timeout=timeout,
        )
    # base_url/api_key point an "openai:" model at any OpenAI-compatible API (NVIDIA, a local server).
    options: dict[str, Any] = {}
    if base_url is not None:
        options["base_url"] = base_url
    if api_key is not None:
        options["api_key"] = api_key
    # A stuck call must fail (and be retried) instead of blocking the batch forever.
    if timeout is not None:
        options["timeout"] = timeout
    if max_retries is not None:
        options["max_retries"] = max_retries
    model = init_chat_model(model_name, temperature=0, **options)
    prompt = ChatPromptTemplate.from_messages([("system", SYSTEM_PROMPT), ("human", USER_PROMPT)])
    return cast("Runnable[ExtractInput, Extraction]", prompt | model.with_structured_output(Extraction))


def _squash(text: str) -> str:
    """casefold and collapse whitespace, so evidence checks ignore case, line breaks and spacing."""
    return " ".join(text.casefold().split())


def validate_extraction(raw: Extraction, chunk_text: str) -> tuple[Extraction, list[str]]:
    """Keep only what the chunk supports; return the cleaned Extraction and the reason for each drop.

    1. An entity whose evidence is empty or not in the chunk is dropped: the LLM made it up.
    2. Duplicate entities (same name, type, value, negated) are merged into one.
    3. A relation is dropped when its evidence is not in the chunk, when its source or target
       names no remaining entity, when no source/target entity pair has types allowed by
       ALLOWED_PAIRS, or when every allowed pair has a negated end ("không dùng trastuzumab"
       must not become a TREATS edge).
    Names are matched to entities ignoring case and spacing.
    """
    chunk = _squash(chunk_text)
    reasons: list[str] = []

    entities: list[Entity] = []
    seen: set[tuple[str, str, str | None, bool]] = set()
    for entity in raw.entities:
        evidence = _squash(entity.evidence)
        if not evidence or evidence not in chunk:
            reasons.append(f"entity {entity.name!r} ({entity.type}): evidence not in chunk: {entity.evidence!r}")
            continue
        key = (_squash(entity.name), entity.type, entity.value, entity.negated)
        if key in seen:
            reasons.append(f"entity {entity.name!r} ({entity.type}): duplicate")
            continue
        seen.add(key)
        entities.append(entity)

    by_name: dict[str, list[Entity]] = {}
    for entity in entities:
        by_name.setdefault(_squash(entity.name), []).append(entity)

    relations: list[Relation] = []
    seen_relations: set[tuple[str, str, str]] = set()
    for relation in raw.relations:
        label = f"relation {relation.source!r} -{relation.type}-> {relation.target!r}"
        evidence = _squash(relation.evidence)
        if not evidence or evidence not in chunk:
            reasons.append(f"{label}: evidence not in chunk: {relation.evidence!r}")
            continue
        sources = by_name.get(_squash(relation.source), [])
        targets = by_name.get(_squash(relation.target), [])
        if not sources or not targets:
            reasons.append(f"{label}: an end is not one of the kept entities")
            continue
        allowed_sources, allowed_targets = ALLOWED_PAIRS[relation.type]
        pairs = [(s, t) for s in sources for t in targets if s.type in allowed_sources and t.type in allowed_targets]
        if not pairs:
            types = f"{sources[0].type} -> {targets[0].type}"
            reasons.append(f"{label}: type pair {types} is not allowed for {relation.type}")
            continue
        if all(s.negated or t.negated for s, t in pairs):
            reasons.append(f"{label}: an end is negated")
            continue
        relation_key = (_squash(relation.source), relation.type, _squash(relation.target))
        if relation_key in seen_relations:
            reasons.append(f"{label}: duplicate")
            continue
        seen_relations.add(relation_key)
        relations.append(relation)

    return Extraction(entities=entities, relations=relations), reasons


def cache_key(chunk_text: str, model_name: str) -> CacheKey:
    """(sha256 hex of the chunk text, model_name, PROMPT_VERSION).

    Model and prompt version are in the key because the same chunk gives a different
    extraction with another model or another prompt: changing either must not reuse old results.
    """
    return (hashlib.sha256(chunk_text.encode("utf-8")).hexdigest(), model_name, PROMPT_VERSION)


def get_cached(conn: Connection, key: CacheKey) -> Extraction | None:
    """The cached (already validated) Extraction for this key, or None."""
    row = conn.execute(
        "SELECT payload FROM extraction_cache WHERE chunk_sha256 = %s AND model = %s AND prompt_version = %s",
        key,
    ).fetchone()
    return None if row is None else Extraction.model_validate(row[0])


def put_cached(conn: Connection, key: CacheKey, extraction: Extraction) -> None:
    """Store a validated Extraction. ON CONFLICT DO NOTHING: two workers may extract the same chunk."""
    conn.execute(
        """INSERT INTO extraction_cache (chunk_sha256, model, prompt_version, payload)
           VALUES (%s, %s, %s, %s)
           ON CONFLICT DO NOTHING""",
        (*key, Jsonb(extraction.model_dump(mode="json"))),
    )


def extract_chunks(res: Resources, chunks: Sequence[StoredChunk]) -> dict[int, Extraction]:
    """chunk_id -> validated Extraction, for every chunk that could be extracted.

    1. Look every chunk up in the cache.
    2. Send the misses to the extractor in ONE batch, at most extraction_concurrency at a time.
       Chunks with the same text are sent once. return_exceptions=True: one failed call does
       not stop the others.
    3. A failure is logged and skipped: it is not cached, so the next run tries it again.
    4. A result is validated, its drop reasons logged, then the VALIDATED version is cached.
    The connection is not held while the LLM runs: extraction can take minutes.
    """
    settings = res.settings
    keys = {chunk.id: cache_key(chunk.text, settings.extraction_model) for chunk in chunks}
    results: dict[int, Extraction] = {}

    with res.pool().connection() as conn:
        for chunk in chunks:
            cached = get_cached(conn, keys[chunk.id])
            if cached is not None:
                results[chunk.id] = cached

    misses: dict[CacheKey, StoredChunk] = {}
    for chunk in chunks:
        if chunk.id not in results:
            misses.setdefault(keys[chunk.id], chunk)
    if not misses:
        return results

    to_extract = list(misses.values())
    inputs: list[ExtractInput] = [{"title": chunk.title, "text": chunk.text} for chunk in to_extract]
    outputs = res.extractor().batch(
        inputs, config={"max_concurrency": settings.extraction_concurrency}, return_exceptions=True
    )

    extracted: dict[CacheKey, Extraction] = {}
    with res.pool().connection() as conn:
        for chunk, output in zip(to_extract, outputs, strict=True):
            if isinstance(output, Exception):
                logger.warning("extraction failed for chunk %s (%s): %r", chunk.id, chunk.source_id, output)
                continue
            validated, reasons = validate_extraction(output, chunk.text)
            for reason in reasons:
                logger.info("chunk %s: dropped %s", chunk.id, reason)
            put_cached(conn, keys[chunk.id], validated)
            extracted[keys[chunk.id]] = validated

    for chunk in chunks:
        if chunk.id not in results and keys[chunk.id] in extracted:
            results[chunk.id] = extracted[keys[chunk.id]]
    return results
