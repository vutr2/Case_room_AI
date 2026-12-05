-- CreateTable
CREATE TABLE "AICall" (
    "id" TEXT NOT NULL,
    "organizationId" TEXT NOT NULL,
    "caseRoomId" TEXT,
    "aiRunId" TEXT,
    "task" TEXT NOT NULL,
    "provider" TEXT NOT NULL,
    "model" TEXT NOT NULL,
    "route" TEXT NOT NULL,
    "attempt" INTEGER NOT NULL,
    "status" TEXT NOT NULL,
    "errorKind" TEXT,
    "inputTokens" INTEGER,
    "outputTokens" INTEGER,
    "cacheReadTokens" INTEGER,
    "cacheWriteTokens" INTEGER,
    "costUsd" DECIMAL(12,6),
    "latencyMs" INTEGER NOT NULL,
    "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT "AICall_pkey" PRIMARY KEY ("id")
);

-- CreateIndex
CREATE INDEX "AICall_organizationId_createdAt_idx" ON "AICall"("organizationId", "createdAt");

-- CreateIndex
CREATE INDEX "AICall_task_createdAt_idx" ON "AICall"("task", "createdAt");

