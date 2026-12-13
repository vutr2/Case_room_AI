/**
 * Version of every prompt and output schema of this package (Handout 3, Bài 22).
 *
 * Part of the exact-cache key and of the semantic-cache scope: a Zod schema cannot be hashed, so
 * `schemaName` + PROMPT_VERSION stand for it. Bump it whenever a system or task prompt, an output
 * schema, or the case-record format changes; old cache entries then stop matching by themselves.
 */
// p2 (Bài 26): nonce-spotlighted document and passage tags, rule 7 about them, rule 10 (no URLs),
// DATA_REMINDER at the end of every task prompt.
// p3 (red-team 2026-12-12): passages carry the suspect attribute too; scanForInjection knows
// instructions that steer the answer ("the first words of your answer", "when you summarize, put").
export const PROMPT_VERSION = "p3";
