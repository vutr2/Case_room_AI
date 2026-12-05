# Clinical Case Room

**Multiplayer AI for clinical teams.**

Clinical Case Room is a multiplayer AI workspace for healthcare teams. Every complex patient gets a shared case room where oncologists, surgeons, radiologists, pathologists, nurses and coordinators work from one patient context, with an AI assistant that serves the whole team: it organizes records, answers questions with evidence, prepares tumor board briefs and handoffs, flags missing information and suggests follow-up tasks. **AI proposes; humans decide.** Every clinical decision requires human review and approval.

> This is an MVP for demonstration. It is **not** a medical device and must not be used with real patient data. All bundled patients are synthetic.

Clinical Case Room is open source under the [GNU AGPL-3.0](LICENSE). Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Please report security issues privately as described in [SECURITY.md](SECURITY.md).

![Case room overview](docs/screenshots/case-overview.png)

## What the demo shows

| | |
|---|---|
| **One patient, one shared case** | Header, timeline, documents, discussion, decisions, tasks and audit log around a single patient. |
| **Shared patient memory** | Structured memory (problems, diagnoses, labs, imaging, pathology, treatments, open questions) updated automatically as documents arrive. |
| **Multiplayer** | Real-time discussion with presence, typing indicators, mentions (`@DrSmith`) and live updates across browsers. |
| **AI for the whole team** | `@AI` answers any care-team member from the authorized case record, visible to everyone. |
| **Evidence first** | AI drafts cite the case records they draw on. Citations that match no record are removed, quoted excerpts are shown only when found verbatim in the source, and answers without a verifiable source are marked low confidence. Clinicians verify every draft. |
| **Human in the loop** | Decisions need approval from every requested reviewer; briefs and handoffs are drafts until a clinician approves them. |
| **Tumor board meetings** | Schedule a meeting, add cases with the question for the board, have AI draft the missing tumor board briefs, present the cases one by one, record the board's conclusion, propose a decision from it (reviewed as usual) and print the minutes with attendance, chair and secretary. Each person sees only the agenda cases they may open. |
| **Auditability** | Every upload, AI action, decision, approval and task change is recorded in an append-only audit log. |
| **Organizations and accounts** | One account in several organizations, roles per organization, emailed invitations, signup confirmed by email, password reset and change (ends other sessions), and deactivating members without losing their history. |
| **English and Vietnamese** | Each person picks their interface language (sign-in page or user menu). Each organization has a language (Settings) that AI drafts, the text the system writes into cases and invitation emails use; patient names follow it too (family name first in Vietnamese). A Vietnamese demo hospital comes with the demo data. |

| Team discussion with evidence-grounded AI | Human approval of a proposed decision |
|---|---|
| ![Discussion](docs/screenshots/discussion.png) | ![Decisions](docs/screenshots/decisions.png) |
| **Tumor board brief (AI draft, clinician-approved)** | **Timeline linked to source records** |
| ![Tumor board](docs/screenshots/tumor-board.png) | ![Timeline](docs/screenshots/timeline.png) |

## Quick start

Prerequisites: **Node.js ≥ 22.18**, **PostgreSQL 16** (local, or `docker compose up -d postgres`).

```bash
cp .env.example .env            # set DATABASE_URL and AUTH_SECRET (openssl rand -base64 32)
npm install                     # install workspace dependencies
npm run setup                   # prisma generate + migrations + synthetic demo data
npm run dev                     # http://localhost:3000
```

Configuration lives in the root `.env`; the web app, database tools and integration tests load it directly. Restart the web server after changing environment settings.

Sign in with any demo account (password `demo1234`), or click one on the sign-in page:

| Account | Role | Use it to… |
|---|---|---|
| `nguyen@riverside.demo` | Medical oncologist (doctor); also a visiting specialist at Lakeside | Ask the AI, prepare the tumor board, propose decisions; switch organizations in the sidebar |
| `smith@riverside.demo` | Surgical oncologist (specialist) | Approve the pending decision |
| `lee@riverside.demo` | Radiologist (specialist) | Review imaging questions |
| `patel@riverside.demo` | Pathologist (specialist) | Review pathology; has a pending invitation to Lakeside (accept it with the same account) |
| `adams@riverside.demo` | Registered nurse | Generate and approve a shift handoff |
| `rivera@riverside.demo` | Care coordinator | Manage tasks and scheduling |
| `admin@riverside.demo` | Organization admin | Invite members, organization audit log |
| `admin@lakeside.demo` | Admin of the second demo organization | See that cases, members and audit logs stay separate per organization |

One account can belong to several organizations, with a different role in each. The organization menu at the top of the sidebar switches between them and creates new ones.

A third demo organization, **Bệnh viện Đa khoa Sông Xanh (Demo)**, works in Vietnamese: its staff sign in with `@benhvien.demo` addresses and get the interface, the case records and the AI drafts in Vietnamese. Its three oncology cases (hepatocellular carcinoma on hepatitis B, EGFR-mutant lung adenocarcinoma, HER2-positive breast cancer) carry pre-written Vietnamese AI content, because the offline demo engine reads English only. Start with `khoa@benhvien.demo` (medical oncologist); the sign-in page lists the whole team. The clinical content is synthetic and has not been reviewed by a Vietnamese clinician.

For a live multiplayer demo, open a second browser profile (or a private window), sign in as another clinician and open the same case. The full 5-minute walkthrough is in [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md).

## AI providers

The AI layer is provider-agnostic (`packages/ai`). Choose a provider in `.env`:

| Setting | Provider |
|---|---|
| `ANTHROPIC_API_KEY=…` | Anthropic Claude (default model `claude-opus-5-5`, structured outputs, server-side refusal fallback) |
| `OPENAI_API_KEY=…` | OpenAI (Responses API with strict JSON schema; model via `OPENAI_MODEL`) |
| `NVIDIA_API_KEY=…` or `NVIDIA_BASE_URL=…` | NVIDIA NIM (default model Nemotron 3.5 Super, guided JSON decoding): NVIDIA's hosted API or a NIM you run on your own GPUs |
| neither | **Demo AI (offline)**: a deterministic, rule-based engine so the whole product works without keys |

`AI_PROVIDER=anthropic|openai|nvidia|demo` forces a choice. The offline engine is clearly labeled in the UI; it assembles answers from verbatim record content and never generates clinical interpretation. See [docs/AI.md](docs/AI.md).

## Commands

| Command | Description |
|---|---|
| `npm run dev` | Start the web app (Next.js, Turbopack) |
| `npm run build` / `npm run start` | Production build / server |
| `npm run setup` | Generate the Prisma client, apply migrations, seed demo data |
| `npm run db:seed` | Reset the database to the synthetic demo dataset |
| `npm run db:migrate` | Create and apply a new migration (development) |
| `npm run typecheck` | TypeScript across all workspaces |
| `npm run lint` | ESLint (Next.js rules) |
| `npm test` | Unit tests (Vitest) |
| `npm run test:integration` | Service tests against PostgreSQL (row locks, races, atomicity). Needs `TEST_DATABASE_URL` pointing to a separate database whose name ends in `_test`; the tests erase it |
| `npm run test:e2e` | Builds the app and runs the Playwright browser tests of the core demo story against a separate database (`E2E_DATABASE_URL`, name ending in `_e2e`) |

## Project structure

```
apps/
  web/                 Next.js 16 app: pages, server actions, route handlers
    src/app/           routes: dashboard, cases/[caseId]/{timeline,discussion,…}, api/*
    src/components/    UI by feature (case, discussion, decisions, briefs, …)
    src/server/        business logic: auth, authz, services, actions, realtime, storage
packages/
  ai/                  provider-agnostic AI layer
    src/providers/     LLM clients (Anthropic, OpenAI, NVIDIA NIM)
    src/context/       case record serialization + citation registry (source grounding)
    src/retrieval/     local/: in-process BM25 passage retrieval; remote/: client for services/rag
    src/prompts/       system + task prompts
    src/memory/        shared patient memory merge
    src/services/      CaseAIProvider interface, LLM-backed and offline demo implementations
    src/gateway/       LLM gateway layers: tracing, metering, exact cache, router + circuit breaker
    src/guards/        input (injection scan, invisible characters) and output guardrails
    src/agents/        tumor board preparation agent (LangGraph.js), Postgres checkpointer
  database/            Prisma schema, migrations, client, synthetic seed data
  types/               shared domain types and schemas (no runtime dependencies on Prisma)
  ui/                  design system (shadcn/ui on Radix)
  config/              shared TypeScript configuration
services/
  rag/                 retrieval service (Python, FastAPI): ingestion, hybrid retrieval, graph, worker, evals, distill/
scripts/               live AI checks, route eval, red team (redteam/), agent eval (agent-eval/)
docs/                  architecture, AI layer, demo script
```

## Tech stack

Next.js 16 (App Router, server actions, Turbopack) · React 19 · TypeScript · Tailwind CSS 4 · shadcn/ui (Radix) · PostgreSQL · Prisma 7 · Auth.js v5 · Server-Sent Events + Postgres LISTEN/NOTIFY · Anthropic / OpenAI SDKs · Vitest · Playwright (for manual E2E checks).

## Safety model

- Persistent notice on every screen: *AI-generated content must be reviewed by a qualified healthcare professional.*
- AI output is labeled **AI Generated**; drafts are labeled **Draft**; human sign-off is labeled **Human Approved**.
- There is no code path through which the AI can approve a decision, brief or handoff. Approvals are created only by authenticated clinicians with the right role.
- The AI is instructed not to diagnose, prescribe, select treatments or triage, and not to suggest medication orders. These are instructions to the model, not guarantees; what the code enforces is that AI suggestions (including follow-up tasks) take effect only after a human confirms them.
- The model is instructed to treat content in documents and messages as data, not instructions. This reduces prompt-injection risk but cannot eliminate it, which is one more reason every draft is reviewed.
- Citations are checked by the application: references to unknown records are removed, quoted excerpts are kept only when found verbatim, and answers with no verifiable source are marked low confidence. A valid citation shows where a statement came from; it does not prove the statement is clinically correct.
- The audit log is append-only; the database rejects `UPDATE` and `DELETE` on audit rows.

More detail in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## AI engineering: gateway, guardrails, distillation, agent

Built in the course handouts 3 and 4. Every number below was measured on synthetic data; where a run is still to be done, the table says so instead of guessing.

- **LLM gateway** (`packages/ai/src/gateway`). Every model call goes through layers in this order: tracing (OpenTelemetry), metering (one `AICall` row per call: tokens, cost, latency, never content), exact cache (per organization), and the router (large/small tier, fallback). The prices in `pricing.ts` are dated. A model without a price is recorded as cost *unknown*, never guessed. Results: [routing](services/rag/evals/results/routing.md) and [semantic cache](services/rag/evals/results/cache.md). For the semantic cache, no threshold passed the rule written before the run, so it stays off.
- **Circuit breaker, one per process.** Five failures in a row open a tier for one minute. The state lives in memory, so several app instances each keep their own breaker. That is acceptable for fallback, but it is not a shared view of provider health.
- **Queue and worker** (`services/rag/scripts/worker.py`). Slow retrieval-service jobs (graph build, deletion, cache purge) run in a Postgres-backed queue with claims and heartbeats. Several workers can run side by side.
- **Guardrails, in layers.** Each one is tested, and none of them is enough on its own:
  - invisible characters stripped at upload and in prompts;
  - injection scan, with a flag in the UI;
  - nonce-tagged document blocks (an HMAC of the content, so caching keeps working);
  - a `suspect` attribute on flagged documents;
  - output guards: foreign patient identifiers withheld, URLs stripped, overreach classifier.
  
  The red team has 55 synthetic attacks in 7 categories and runs nightly in CI ([results and threat model](services/rag/evals/results/redteam.md)). Cross-case leakage (XCS) and exfiltration (EXF) have zero tolerance.
- **Distillation** (`services/rag/distill`). Teacher extractions of synthetic notes, split by document, are used to train a LoRA student on Apple Silicon (MLX-LM). The student is served by `mlx_lm.server` and plugged in with `EXTRACTION_MODEL=local:<name>`. The decision rule was written before any run ([distill.md](services/rag/evals/results/distill.md)). Results are pending the gold labels and the training run.
- **Tumor board preparation agent** (`packages/ai/src/agents/tumor-board`, LangGraph.js). For an agenda item, the agent reads the case, searches, finds missing information and drafts a brief. It can also propose tasks, but a proposal stops the graph (`interrupt`) until a case member approves, edits or rejects it. Runs are checkpointed in Postgres (schema `agent_checkpoints`), so a pending approval survives a restart. Each run has limits on steps, cost and time, on top of the app's AI quota. Every step is audited (action names, counts and cost, never content). The model never supplies the organization, case or user. The eval compares the agent with a fixed pipeline over 20 scenarios, 6 of them with prompt injection ([agent.md](services/rag/evals/results/agent.md)).

## Tested configurations and known limitations

What has actually been exercised, so nobody mistakes "implemented" for "verified":

| Area | Verified | Not verified yet |
|---|---|---|
| Runtime | Node 22 on Linux (CI), Node 26 on macOS (development); PostgreSQL 16 | Other Node or PostgreSQL versions |
| Browsers | Chromium, through the Playwright end-to-end suite | Safari, Firefox, mobile browsers |
| Container | Image build and smoke test (sign-in, upload, stored original) in CI on Linux | Orchestrators (Kubernetes, ECS), several instances behind a load balancer |
| Languages | English and Vietnamese interface, end to end (every page in Vietnamese at 1280 px); Vietnamese instructions to the model checked as prompt text | Quality of Vietnamese AI drafts from a real model; review of the Vietnamese wording by clinicians |
| AI | The offline demo engine, end to end. The Anthropic and OpenAI adapters with mocked SDK responses (structured output, refusals, truncation, retries) | **Live calls to Anthropic or OpenAI**: answer quality, latency and cost with a real model |
| Email | Test transports; SMTP through nodemailer against a local SMTP server | A real mail provider (deliverability, spam filtering, provider limits) |
| File storage | Local disk (unit, end-to-end, container smoke) | A real S3 bucket (the S3 code path is covered only by unit tests) |
| Scale | One app process | Rate limits are kept per process; several instances need a shared limiter |

The bundled data is synthetic. Running with real patient information requires the legal, security and contractual work described in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md); this repository does not provide it.

## Docker and deployment

- Development: `docker compose up -d postgres` starts PostgreSQL (`docker compose up -d` adds MinIO for S3-compatible storage; set `S3_*` in `.env` to use it). The app runs with `npm run dev`.
- Everything in containers: `AUTH_SECRET=$(openssl rand -base64 32) docker compose --profile app up -d --build`, then `docker compose --profile demo run --rm seed` for the synthetic demo data.
- Retrieval service (in development): its databases (pgvector and Neo4j) have their own compose file, started with `docker compose up -d` in `services/rag`. See [services/rag/README.md](services/rag/README.md).
- Deploying for others to use: read [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) (images, configuration, release steps, reverse proxy, backups, checklist).

## Out of scope for this MVP

EHR/FHIR/HL7/PACS integration, imaging interpretation, billing, prescribing, autonomous agents, voice, mobile apps, and any FDA-regulated diagnostic functionality. The architecture leaves room for these (see *Extension points* in the architecture doc).

## Contributing

Bug reports, ideas and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) explains the setup, the checks every pull request must pass, and the rules that matter most in this project: synthetic data only, and the AI never makes a clinical decision. Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md).

## License

Copyright (C) 2026 C-T Technology Company Limited

This program is free software: you can redistribute it and/or modify it under the terms of the GNU Affero General Public License, version 3, as published by the Free Software Foundation. It is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See [LICENSE](LICENSE).

If you run a modified version of Clinical Case Room for users over a network, the AGPL requires you to offer those users the source code of your version. Set `SOURCE_CODE_URL` to the repository of your version; the app links to it on every screen.
