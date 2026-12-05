import { AI_CONFIDENCE_LEVELS, sourceRefSchema } from "@ccr/types";
import { z } from "zod";

/**
 * The HTTP contract with the retrieval service (services/rag). Mirrors
 * services/rag/app/schemas.py; the examples in services/rag/contract/examples
 * are validated by the tests on both sides.
 */

export const RAG_PASSAGE_KINDS = ["document", "guideline", "literature"] as const;
export type RagPassageKind = (typeof RAG_PASSAGE_KINDS)[number];

const id = z.string().min(1);
const isoDate = z.string().regex(/^\d{4}-\d{2}-\d{2}$/);

// Requests are strict, like the service's: an unknown field is a bug on this side.
export const ragIngestRequestSchema = z.strictObject({
  organizationId: id,
  caseRoomId: id,
  document: z.strictObject({
    id,
    title: z.string().min(1),
    type: z.string().min(1),
    date: isoDate,
    language: z.enum(["en", "vi"]),
    text: z.string().min(1),
  }),
});
export type RagIngestRequest = z.infer<typeof ragIngestRequestSchema>;

export const ragIngestResponseSchema = z.object({
  documentId: z.string(),
  status: z.enum(["accepted", "indexed"]),
});
export type RagIngestResponse = z.infer<typeof ragIngestResponseSchema>;

export const ragRetrieveRequestSchema = z.strictObject({
  organizationId: id,
  caseRoomId: id,
  query: z.string().min(1).max(2000),
  limit: z.number().int().min(1).max(50).optional(),
  kinds: z.array(z.enum(RAG_PASSAGE_KINDS)).min(1).optional(),
});
export type RagRetrieveRequest = z.infer<typeof ragRetrieveRequestSchema>;

export const ragPassageSchema = z.object({
  kind: z.enum(RAG_PASSAGE_KINDS),
  sourceId: z.string(),
  title: z.string(),
  text: z.string(),
  score: z.number(),
  date: isoDate.nullable().optional(),
  reference: z.string().nullable().optional(),
  part: z.number().int().nullable().optional(),
  parts: z.number().int().nullable().optional(),
});
export type RagPassage = z.infer<typeof ragPassageSchema>;

export const ragRetrieveResponseSchema = z.object({ passages: z.array(ragPassageSchema) });
export type RagRetrieveResponse = z.infer<typeof ragRetrieveResponseSchema>;

// ---- Semantic cache (Handout 3, Bài 22) -------------------------------------------------------

/** The exact scope of a cached answer, plus the question (embedded by the service, never stored). */
export const ragCacheLookupSchema = z.strictObject({
  organizationId: id,
  caseRoomId: id,
  recordVersion: id,
  promptVersion: id,
  model: id,
  question: z.string().min(1).max(2000),
});
export type RagCacheLookup = z.infer<typeof ragCacheLookupSchema>;

/** A case answer as the app keeps it in the cache (the output of answerCaseQuestion). */
export const cachedAnswerSchema = z.object({
  answer: z.string(),
  sources: z.array(sourceRefSchema),
  confidence: z.enum(AI_CONFIDENCE_LEVELS),
  limitations: z.string(),
  droppedCitations: z.number().int(),
});
export type CachedAnswer = z.infer<typeof cachedAnswerSchema>;

export const ragCacheStoreSchema = ragCacheLookupSchema.extend({ answer: cachedAnswerSchema });
export type RagCacheStore = z.infer<typeof ragCacheStoreSchema>;

export const ragCacheHitSchema = z.object({
  hit: z.boolean(),
  similarity: z.number().nullable().optional(),
  answer: z.unknown().nullable().optional(),
});
export type RagCacheHit = z.infer<typeof ragCacheHitSchema>;
