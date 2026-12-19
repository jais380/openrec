# openRec

> **An open-source, offline-first batch recommendation engine engineered for low-bandwidth and resource-constrained environments.**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Status](https://img.shields.io/badge/Status-In_Development-orange.svg)](#project-status)
[![NestJS](https://img.shields.io/badge/Backend-NestJS-E0234E?logo=nestjs)](https://nestjs.com/)
[![Python](https://img.shields.io/badge/CLI_Engine-Python_3.10+-3776AB?logo=python)](https://python.org)
[![uv](https://img.shields.io/badge/Packaging-uv-DE5FE9)](https://docs.astral.sh/uv/)
[![PostgreSQL](https://img.shields.io/badge/Database-PostgreSQL-4169E1?logo=postgresql)](https://www.postgresql.org/)
[![SQLite](https://img.shields.io/badge/Local_Cache-SQLite3-003B57?logo=sqlite)](https://www.sqlite.org/)

> **Status: in active development.** The ingestion API, authentication, delta-sync protocol and the CLI sync engine work end to end. Model training, crash-safe training checkpoints and the recommendation write-back are next. See [Project Status](#project-status) for a precise breakdown of what is built and what is planned.

---

## Overview

**openRec** is a developer-first, cloud-decoupled recommendation engine designed to bring collaborative filtering and personalized recommendations to resource-constrained environments.

Traditional cloud recommendation services require persistent high-bandwidth connectivity, continuously running compute, and direct database coupling. That makes them prohibitive for small and medium businesses and independent developers in regions with high data costs, unreliable connectivity and unstable power.

openRec decouples live interaction logging from heavy model training:

1. **Live ingestion (cloud):** a lightweight NestJS REST API records user interactions to PostgreSQL and exposes authenticated sync endpoints.
2. **Local batch training (edge / dev machine):** a Python CLI pulls only new interaction records (delta sync), caches them in SQLite, and will train collaborative-filtering models offline with Scikit-Surprise before pushing top-N recommendations back to the server.

---

## System Architecture

```text
+-----------------------+              +------------------------+              +-----------------------+
|  Client Applications  | --(POST)-->  |  NestJS Ingestion API  | <----------> | PostgreSQL Production |
|  (Web / Mobile Apps)  |              |   (ingestion-server)   |              |       Database        |
+-----------------------+              +------------------------+              +-----------------------+
                                                       ^
                                                       | (RESTful Delta Sync & Bulk Recommendation Push)
                                                       v
                                           +------------------------+              +-----------------------+
                                           |   Python Training CLI  | <----------> |  Local SQLite3 Cache  |
                                           |     (training-cli)     |              |  & State Checkpoint   |
                                           +------------------------+              +-----------------------+
                                                       |
                                            [ Scikit-Surprise ML ]  (planned)
```

The CLI never touches the production database. All access goes through authenticated NestJS endpoints.

---

## Project Status

### Ingestion server (NestJS)

| Component | Status |
| --- | --- |
| TypeORM entities and PostgreSQL schema | Done |
| Interaction ingestion (`POST /api/events`, Zod-validated) | Done |
| Account registration and API key/secret issuing | Done |
| API key + secret to short-lived JWT exchange | Done |
| Delta sync endpoint (`GET /api/sync/delta`) with limit-based pagination | Done |
| API key/secret regeneration endpoint | Done |
| Recommendation write and read endpoints (`/api/recommendations/*`) | Planned |

### Training CLI (Python)

| Component | Status |
| --- | --- |
| Typer CLI scaffold (`init`, `sync`, `train`, `push`) | Done (`train` and `push` are placeholders) |
| SQLite schema (`interactions`, `sync_state`, `checkpoint_logs`) | Done |
| Delta sync engine: cursor, idempotent upserts, atomic page commits | Done |
| HTTP resilience: retry with exponential backoff and jitter, automatic token refresh | Done |
| First-run registration and credential storage in `.env` | Done |
| Live progress bar (tqdm) | Done |
| Automated tests (pytest, `httpx.MockTransport`) | In progress |
| CLI login and API key/secret regeneration | Planned |
| Data preparation (Pandas) and model training (SVD / KNN) | Planned |
| Crash-safe training checkpoints and resume | Planned (table schema exists) |
| Recommendation write-back (`push`) | Planned |
| MovieLens benchmark and network/power-failure test suite | Planned |

---

## Key Technical Features

**Implemented**

* **Offline-first delta sync:** the CLI requests only records modified since its saved cursor, in bounded pages (up to 500 events), minimizing payload size over unstable connections.
* **Safe to interrupt:** each page's events and the new cursor are written in a single SQLite transaction. Re-running after a crash, a dropped connection or Ctrl+C resumes from the last committed page without duplicates.
* **Resilient HTTP client:** transient failures (network errors, timeouts, 429 and 5xx responses) are retried with exponential backoff and jitter, honouring `Retry-After`. An expired token is refreshed automatically, once per request.
* **Zero production database exposure:** the CLI interacts exclusively through authenticated API endpoints.
* **Domain-agnostic schema:** built around weighted interaction primitives (click, view, purchase, rating), so it fits e-commerce, EdTech, streaming or publishing data.
* **Documented architecture:** trade-offs are recorded as Architecture Decision Records.

**Planned**

* Fault-tolerant training checkpoints that let long batch jobs survive power cuts and resume.
* Offline matrix-factorization training and top-N recommendation write-back.
* Published benchmarks and failure-injection results.

---

## Monorepo Structure

```text
openrec/
├── docs/
│   └── adr/                       # Architecture Decision Records
├── ingestion-server/              # NestJS REST API (TypeORM, PostgreSQL, Zod, Jest)
│   ├── src/
│   └── package.json
├── training-cli/                  # Python CLI (managed with uv)
│   ├── src/openrec_cli_package/
│   │   ├── cli.py                 # Typer commands: init, sync, train, push
│   │   ├── db.py                  # SQLite connection and schema
│   │   ├── http.py                # Auth, token refresh, retry/backoff
│   │   └── sync.py                # Delta sync engine
│   ├── tests/                     # pytest suite
│   ├── pyproject.toml
│   └── uv.lock
├── LICENSE
└── README.md
```

---

## Tech Stack

| Subsystem | Framework / Language | Libraries | Role |
| --- | --- | --- | --- |
| **Ingestion API** | NestJS (TypeScript) | TypeORM, PostgreSQL, Zod, Passport JWT, Jest | Event collection, authentication, CLI sync endpoints, recommendation serving |
| **Training CLI** | Python 3.10+, managed with [uv](https://docs.astral.sh/uv/) | Typer, HTTPX, tqdm, python-dotenv, pytest | Auth, delta sync, local orchestration |
| **Local cache** | SQLite3 (standard library) | none | Interaction cache, sync cursor, checkpoint log |
| **ML (planned)** | Python | Pandas, Scikit-Surprise | Data preparation and matrix-factorization training |

---

## Getting Started

### Prerequisites

* Node.js (v18+) and pnpm
* Python (v3.10+) and [uv](https://docs.astral.sh/uv/getting-started/installation/)
* A PostgreSQL database

### 1. Ingestion server

```bash
cd ingestion-server
pnpm install
cp .env.example .env     # set database credentials, JWT_SECRET, JWT_EXPIRATION_TIME (seconds), PORT
pnpm run start:dev
```

The CLI expects the server at `http://127.0.0.1:4002` by default (override with `OPENREC_SERVER_URL`).

### 2. Training CLI

```bash
cd training-cli
uv sync                          # creates .venv and installs locked dependencies
uv run openrec --help
uv run openrec init              # creates the local SQLite database
uv run openrec sync --project-id <your-project-uuid>
```

On the first sync with no saved credentials, the CLI prompts for a username, email and password, registers an account on the server, and stores the issued API key and secret in `training-cli/.env`. Later runs exchange them for a short-lived token automatically.

### Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `OPENREC_SERVER_URL` | `http://127.0.0.1:4002` | Ingestion server base URL |
| `OPENREC_DB_PATH` | `openrec.db` | Local SQLite file |
| `OPENREC_SYNC_LIMIT` | `500` | Events per page (maximum 500) |
| `OPENREC_API_KEY`, `OPENREC_API_SECRET` | none | Credentials, written to `.env` on first-run registration |

Command-line flags override environment variables, which override defaults. Never commit your `.env` file.

### Running the tests

```bash
cd training-cli && uv run pytest
cd ingestion-server && pnpm run test
```

---

## CLI Usage

| Command | Description |
| --- | --- |
| `openrec init` | Create the local SQLite database and tables |
| `openrec sync --project-id <id> [--limit N] [--server-url URL] [--db-path PATH]` | Pull new interaction events from the server |
| `openrec train --project-id <id>` | Train the model on the local cache (planned) |
| `openrec push --project-id <id>` | Push generated recommendations to the server (planned) |

Example output:

```text
$ uv run openrec sync --project-id 3fa85f64-5717-4562-b3fc-2c963f66afa6
Syncing project 3fa85f64-5717-4562-b3fc-2c963f66afa6 from http://localhost:4002...
Syncing: 142evt [00:00, 3140.24evt/s, new=142]
✔ Synced 142 events (142 new) in 1 pages
```

Running the same command again re-fetches only the few events sitting on the cursor boundary and inserts nothing new (`new=0`), which shows the sync is idempotent.

---

## How Sync Works

1. The CLI reads the saved cursor for the project from `sync_state`.
2. It requests `GET /api/sync/delta?projectId=<id>&modifiedSince=<cursor>&limit=<n>`.
3. The server returns `data`, `count`, `nextCursor` and `hasNextPage`.
4. The page's events are upserted into SQLite (primary key = server UUID, `ON CONFLICT DO NOTHING`), the write is verified, and the cursor advances, all in one transaction.
5. The loop repeats until `hasNextPage` is false.

The cursor always comes from server data, never from the local clock, and queries are inclusive of the cursor, so a boundary event can be re-sent but never skipped. The reasoning behind these choices is in [ADR-005](./docs/adr/adr-005-delta-sync-protocol.md), [ADR-007](./docs/adr/adr-007-sqlite-local-cache.md) and [ADR-008](./docs/adr/adr-008-idempotent-sync-deduplication.md).

| Situation | Behaviour |
| --- | --- |
| Network error, timeout, 429, 5xx | Retried with exponential backoff and jitter (up to 5 attempts) |
| 401 (expired token) | Token refreshed once, request retried |
| Other 4xx | Fails immediately with a clear error |
| Crash or Ctrl+C mid-page | Transaction rolls back; cursor unchanged; re-run resumes |
| Event delivered twice | Ignored by primary key |
| Event belonging to another project | Sync aborts before anything is written |

**Known limitations**

* Because queries are inclusive, many events sharing one timestamp can fill a page without advancing the cursor. The client currently works around this by growing the page size by one until the cursor moves. A compound `(timestamp, id)` cursor on the server is planned as the proper fix.
* `train` and `push` are placeholders until the training pipeline lands.

---

## API Overview

| Method and path | Purpose | Auth |
| --- | --- | --- |
| `POST /api/auth/register` | Create an account and receive an API key and secret | none |
| `POST /api/auth/token` | Exchange `x-api-key` and `x-api-secret` headers for a short-lived JWT | API key and secret |
| `POST /api/events` | Ingest single or batched interaction events | JWT |
| `GET /api/sync/delta` | Incremental interaction logs (`projectId`, `modifiedSince`, `limit`) | JWT |
| `POST /api/recommendations/bulk` | Accept generated recommendations from the CLI (planned) | JWT |
| `GET /api/recommendations/:userId` | Serve recommendations to client apps (planned) | JWT |

---

## Architecture Decision Records

Key engineering decisions are documented in [`docs/adr/`](./docs/adr/):

* [ADR-001: RESTful Hybrid Architecture over Shared Database Access](./docs/adr/adr-001-architecture-choice.md)
* [ADR-002: PostgreSQL over MongoDB](./docs/adr/adr-002-database-choice.md)
* [ADR-003: JSONB Storage for Recommendation Predictions over a Relational Join Table](./docs/adr/adr-003-prediction-storage.md)
* [ADR-004: Polymorphic Batch Ingestion over Single-Event Processing](./docs/adr/adr-004-batch-ingestion.md)
* [ADR-005: Hybrid Time-Bound Cursor-Based Delta Synchronization Protocol](./docs/adr/adr-005-delta-sync-protocol.md)
* [ADR-006: Hybrid API Key/Secret Exchange and Short-Lived JWT Authentication](./docs/adr/adr-006-hybrid-m2m-auth.md)
* [ADR-007: Native SQLite3 (WAL, synchronous=NORMAL) over SQLModel and CSV for the Edge Cache](./docs/adr/adr-007-sqlite-local-cache.md)
* [ADR-008: Idempotent Sync and Local Deduplication via Server UUIDs and UPSERT](./docs/adr/adr-008-idempotent-sync-deduplication.md)

---

## License

Distributed under the **MIT License**. See [`LICENSE`](./LICENSE) for more information.
