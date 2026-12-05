import { existsSync } from "node:fs";
import path from "node:path";
import type { NextConfig } from "next";

// Commands run from apps/web (npm workspace scripts); the monorepo root is two levels up.
const monorepoRoot = path.resolve(process.cwd(), "../..");
// Share the root .env with Prisma and tests; deployment environment variables take precedence.
const rootEnvPath = path.join(monorepoRoot, ".env");
if (existsSync(rootEnvPath)) process.loadEnvFile(rootEnvPath);

const nextConfig: NextConfig = {
  // Internal packages export TypeScript source and are compiled by Next.
  transpilePackages: ["@ccr/ui", "@ccr/ai", "@ccr/types", "@ccr/database"],
  // Native / heavy server-only packages are loaded from node_modules at runtime.
  serverExternalPackages: [
    "pg",
    "@prisma/adapter-pg",
    // Agent checkpoints (Handout 4, Bài 31): a pg pool, loaded at runtime like the database driver.
    "@langchain/langgraph-checkpoint-postgres",
    "unpdf",
    "@aws-sdk/client-s3",
    // Tracing (instrumentation.node.ts) patches modules at load time: never bundle it.
    "@opentelemetry/sdk-node",
    "@opentelemetry/auto-instrumentations-node",
  ],
  turbopack: { root: monorepoRoot },
  outputFileTracingRoot: monorepoRoot,
  // Container builds (Dockerfile) set NEXT_OUTPUT=standalone: a self-contained server in .next/standalone.
  output: process.env.NEXT_OUTPUT === "standalone" ? "standalone" : undefined,
  // Runtime data and secrets never belong in a build artifact, whichever bundler traces the files.
  outputFileTracingExcludes: {
    "**": [".storage/**/*", ".env", ".env.*", "test-results/**/*", "playwright-report/**/*"],
  },
  poweredByHeader: false,
  devIndicators: { position: "bottom-right" },
  experimental: {
    serverActions: { bodySizeLimit: "2mb" },
  },
};

export default nextConfig;
