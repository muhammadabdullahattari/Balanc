# Railway Cost & Hosting Optimization Guide

## Current 5-Service Production Topology
| Service | Role | Typical Idle RAM | Notes |
| :--- | :--- | :--- | :--- |
| **`Balanc`** | FastAPI Web API | ~140–220 MiB | Serves Vercel frontend + signed webhooks |
| **`balanc-worker`** | Unified Worker + Scheduler + Embedded Loopback OCR | ~160–240 MiB | Single container saves 2 separate services |
| **`Postgres-1I3L`** | PostgreSQL 16 (RLS `ledgerpilot_app`) | ~80–120 MiB | Persistent volume (`postgres-volume-p3uZ`) |
| **`Redis`** | Rate-limit & Report cache | ~25–40 MiB | Persistent volume (`redis-volume`) |
| **`balanc-storage`** | Railway S3-compatible Bucket | Usage-based | Stores encrypted receipts & archives |

---

## Recommended Low-Cost Railway Hobby Tuning (\$5/mo Included Credit)
Set these environment variables on **`Balanc`** and **`balanc-worker`** to minimize RAM & CPU consumption without sacrificing reliability:

| Variable | Recommended Pilot Value | Why |
| :--- | :--- | :--- |
| `WEB_CONCURRENCY` | `1` | Single Uvicorn worker keeps API RAM under ~200 MiB for pilot traffic |
| `DB_POOL_SIZE` | `3` | Keeps total Postgres connections low across API + worker |
| `DB_MAX_OVERFLOW` | `2` | Prevents connection spikes while staying well under Railway Postgres limits |
| `JOBS_WORKER_CONCURRENCY` | `2` | Adequate for OCR, email outbox, and scheduled jobs in one container |
| `JOBS_POLL_INTERVAL_SECONDS` | `3.0` | Cuts idle DB polling CPU by 3x vs. 1s interval |
| `REPORT_CACHE_TTL_SECONDS` | `30` | Reduces repeat report queries on Dashboard & Firm Portfolio |

---

## Zero-Fixed-Cost Fallback Topology (If You Ever Want \$0/mo Pre-Revenue)
If you want \$0 recurring infrastructure before closing paying clients, Balanc already supports standard env-var portability with zero code changes:
1. **Frontend:** Keep on **Vercel Hobby** (\$0/mo).
2. **Database:** **Neon** or **Supabase Free** PostgreSQL (500 MiB, supports custom `ledgerpilot_app` / `ledgerpilot_migrator` roles + RLS).
3. **Redis:** **Upstash Free** Redis (10k commands/day) — wire `RATE_REDIS_URL` and `REPORT_CACHE_REDIS_URL`.
4. **Object Storage:** **Cloudflare R2 Free** (10 GB/mo, zero egress) — wire `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`.
5. **Email / AI / Malware:** Already on \$0 tiers (**Brevo/Resend**, **Groq `openai/gpt-oss-120b`**, **Cloudmersive VirusScan**, **Open ER API FX**).
6. **Compute:** **Railway Hobby (\$5/mo)** remains the simplest always-on home for `Balanc` + `balanc-worker` (no cold starts, native private networking, zero webhook timeouts).
