import "server-only";
import type { CacheStore, StructuredResponse } from "@ccr/ai";
import { Prisma, prisma } from "@ccr/database";

/**
 * Exact-cache storage of the AI gateway in the app database (Handout 3, Bài 22). Every entry is
 * keyed by (organizationId, key); an expired entry is never returned, and is removed by
 * purgeExpiredLLMCache.
 */
export const prismaCacheStore: CacheStore = {
  /** The live entry of the organization for `key`, counting the hit; null when absent or expired. */
  async get(key, organizationId) {
    const entry = await prisma.lLMCacheEntry.findUnique({ where: { organizationId_key: { organizationId, key } } });
    if (!entry || entry.expiresAt.getTime() <= Date.now()) return null;
    await prisma.lLMCacheEntry.update({ where: { organizationId_key: { organizationId, key } }, data: { hitCount: { increment: 1 } } });
    return entry.value as unknown as StructuredResponse<unknown>;
  },

  /** Create or replace the entry, valid for `ttlMs` from now. */
  async set(key, organizationId, task, value, ttlMs) {
    const json = value as unknown as Prisma.InputJsonValue;
    const expiresAt = new Date(Date.now() + ttlMs);
    await prisma.lLMCacheEntry.upsert({
      where: { organizationId_key: { organizationId, key } },
      create: { organizationId, key, task, value: json, expiresAt },
      update: { task, value: json, expiresAt, hitCount: 0 },
    });
  },
};

/** Delete every expired entry; returns how many. */
export async function purgeExpiredLLMCache(): Promise<number> {
  const { count } = await prisma.lLMCacheEntry.deleteMany({ where: { expiresAt: { lte: new Date() } } });
  return count;
}
