import type { BaseCheckpointSaver } from "@langchain/langgraph";
import { PostgresSaver } from "@langchain/langgraph-checkpoint-postgres";
import pg from "pg";

/**
 * Durable agent checkpoints in Postgres (Handout 4, Bài 31): a run waiting for approval survives a
 * restart, and any server can resume it.
 *
 * The tables live in their own schema (default "agent_checkpoints"), so they never mix with the
 * app's Prisma tables and Prisma migrations never see them. PostgresSaver.setup() creates only
 * its tables (checkpoints, checkpoint_blobs, checkpoint_writes, checkpoint_migrations) with
 * CREATE TABLE IF NOT EXISTS; the schema is created here first.
 */

export const DEFAULT_CHECKPOINT_SCHEMA = "agent_checkpoints";

/** Create the schema if needed, run the saver's migrations once, and return the saver. */
export async function createCheckpointer(connectionString: string, schema = DEFAULT_CHECKPOINT_SCHEMA): Promise<BaseCheckpointSaver> {
  if (!/^[a-z_][a-z0-9_]*$/.test(schema)) throw new Error(`invalid checkpoint schema name: ${schema}`);
  const pool = new pg.Pool({ connectionString, max: 4 });
  await pool.query(`CREATE SCHEMA IF NOT EXISTS ${schema}`);
  const saver = new PostgresSaver(pool, undefined, { schema });
  await saver.setup();
  return saver;
}
