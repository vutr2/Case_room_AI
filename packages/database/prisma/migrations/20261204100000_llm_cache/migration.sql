-- CreateTable
CREATE TABLE "LLMCacheEntry" (
    "organizationId" TEXT NOT NULL,
    "key" TEXT NOT NULL,
    "task" TEXT NOT NULL,
    "value" JSONB NOT NULL,
    "expiresAt" TIMESTAMP(3) NOT NULL,
    "hitCount" INTEGER NOT NULL DEFAULT 0,
    "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT "LLMCacheEntry_pkey" PRIMARY KEY ("organizationId","key")
);

-- CreateIndex
CREATE INDEX "LLMCacheEntry_expiresAt_idx" ON "LLMCacheEntry"("expiresAt");

