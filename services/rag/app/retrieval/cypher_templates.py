"""Every Cypher query retrieval runs, in one place to review (Handout 2, Bài 14).

They are fixed strings with parameters $keys, $org, $case, $limit. The LLM never writes Cypher
(no text-to-Cypher): a generated query can forget the case_room_id condition, and that is a
data leak between cases. Each template filters the organization and case on the Chunk or on the
REL edge, because Entity nodes are shared by every case.
"""

# Chunks of the case that mention at least one of $keys: which keys they mention, and whether any
# of those mentions is negated ("không có di căn" is still evidence, so it is kept and flagged).
ENTITY_CHUNKS = """
MATCH (c:Chunk {organization_id: $org, case_room_id: $case})-[m:MENTIONS]->(e:Entity)
WHERE e.key IN $keys
WITH c, collect(DISTINCT e.key) AS keys, collect(m.negated) AS negations
RETURN c.id AS chunk_id, keys, any(n IN negations WHERE n) AS negated
ORDER BY size(keys) DESC, chunk_id
LIMIT $limit
"""

# REL edges of the case with at least one end in $keys: the chunk that states the relation, the two
# ends, the relation type, and whether BOTH ends are in the question (the strongest evidence).
RELATION_EVIDENCE = """
MATCH (s:Entity)-[r:REL {organization_id: $org, case_room_id: $case}]->(t:Entity)
WHERE s.key IN $keys OR t.key IN $keys
RETURN r.chunk_id AS chunk_id, s.canonical AS source, t.canonical AS target, r.type AS type,
       (s.key IN $keys AND t.key IN $keys) AS both_ends
ORDER BY both_ends DESC, chunk_id
LIMIT $limit
"""

# Entities one REL edge away from $keys in this case, for questions like "what is HER2 related to
# in this record?"; the chunk_id is the evidence of each edge.
ENTITY_NEIGHBORS = """
MATCH (s:Entity)-[r:REL {organization_id: $org, case_room_id: $case}]-(n:Entity)
WHERE s.key IN $keys AND NOT n.key IN $keys
RETURN DISTINCT n.key AS key, n.canonical AS canonical, r.type AS type, r.chunk_id AS chunk_id
ORDER BY key, chunk_id
LIMIT $limit
"""
