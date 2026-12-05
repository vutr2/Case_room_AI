import { describe, expect, it } from "vitest";
import { syntheticCase } from "../test/fixtures";
import { canonicalJson, computeRecordVersion } from "./record-version";

/** Record version, the semantic-cache scope (Handout 3, Bài 22). */

describe("computeRecordVersion", () => {
  it("does not change when the documents are listed in another order", () => {
    const ctx = syntheticCase();
    const reordered = { ...ctx, documents: [...ctx.documents].reverse() };
    expect(computeRecordVersion(reordered)).toBe(computeRecordVersion(ctx));
  });

  it("changes when a message is added", () => {
    const ctx = syntheticCase();
    const message = { id: "m-new", type: "USER" as const, author: "Dr. A", authorSpecialty: null, content: "New note", createdAt: "2026-12-01T10:00:00Z" };
    expect(computeRecordVersion({ ...ctx, messages: [...ctx.messages, message] })).not.toBe(computeRecordVersion(ctx));
  });

  it("changes when a document's text changes, but not with the time or the requester", () => {
    const ctx = syntheticCase();
    const edited = { ...ctx, documents: ctx.documents.map((doc, i) => (i === 0 ? { ...doc, text: `${doc.text} ` } : doc)) };
    expect(computeRecordVersion(edited)).not.toBe(computeRecordVersion(ctx));
    expect(computeRecordVersion({ ...ctx, now: "2030-01-01T00:00:00Z", requester: null })).toBe(computeRecordVersion(ctx));
  });
});

describe("canonicalJson", () => {
  it("sorts keys and id-carrying arrays, keeps other arrays in order", () => {
    expect(canonicalJson({ b: 1, a: [{ id: "2" }, { id: "1" }], c: [3, 1] })).toBe('{"a":[{"id":"1"},{"id":"2"}],"b":1,"c":[3,1]}');
  });
});
