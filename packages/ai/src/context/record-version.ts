import { createHash } from "node:crypto";
import type { CaseContext } from "@ccr/types";

/**
 * Version of a case record as the model sees it (Handout 3, Bài 22): the semantic-cache scope.
 * Anything new in the record (a document, a decision status, a memory fact, a message) gives a new
 * version, so cached answers of the old version stop matching without being deleted.
 */

/**
 * A JSON string of `value` that does not depend on order: object keys sorted, and arrays of objects
 * with a string `id` sorted by id (documents, decisions, messages...). Other arrays keep their order.
 */
export function canonicalJson(value: unknown): string {
  return JSON.stringify(canonical(value));
}

/** The canonical form of one value (see canonicalJson). */
function canonical(value: unknown): unknown {
  if (Array.isArray(value)) {
    const items = value.map(canonical);
    const byId = items.every((item) => typeof item === "object" && item !== null && typeof (item as { id?: unknown }).id === "string");
    return byId ? [...items].sort((a, b) => ((a as { id: string }).id < (b as { id: string }).id ? -1 : 1)) : items;
  }
  if (typeof value === "object" && value !== null) {
    return Object.fromEntries(
      Object.keys(value)
        .sort()
        .map((key) => [key, canonical((value as Record<string, unknown>)[key])]),
    );
  }
  return value;
}

/**
 * sha256 of everything in `ctx` the model reads: patient, case, documents (id, metadata and a hash
 * of the text), timeline, decisions with their approvals, tasks, memory, discussion messages, team
 * and output language. `now` and `requester` are left out: the same record asked at another time
 * or by another member of the case is the same record.
 */
export function computeRecordVersion(ctx: CaseContext): string {
  const { now: _now, requester: _requester, documents, ...rest } = ctx;
  const record = {
    ...rest,
    documents: documents.map(({ text, ...doc }) => ({ ...doc, textSha256: createHash("sha256").update(text).digest("hex") })),
  };
  return createHash("sha256").update(canonicalJson(record)).digest("hex");
}
