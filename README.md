# openRec

> **An open-source, offline-first batch recommendation engine engineered for low-bandwidth and resource-constrained environments.**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Status](https://img.shields.io/badge/Status-Early_Release-orange.svg)](#project-status)
[![NestJS](https://img.shields.io/badge/Backend-NestJS-E0234E?logo=nestjs)](https://nestjs.com/)
[![Python](https://img.shields.io/badge/CLI_Engine-Python_3.10+-3776AB?logo=python)](https://python.org)
[![uv](https://img.shields.io/badge/Packaging-uv-DE5FE9)](https://docs.astral.sh/uv/)
[![PostgreSQL](https://img.shields.io/badge/Database-PostgreSQL-4169E1?logo=postgresql)](https://www.postgresql.org/)
[![SQLite](https://img.shields.io/badge/Local_Cache-SQLite3-003B57?logo=sqlite)](https://www.sqlite.org/)

> **Status: early release.** The full pipeline works end to end: live event ingestion, authenticated delta sync, data preparation, model training with evaluation, and a resumable push of recommendations back to the server. Per-epoch training checkpoints and a published benchmark are still to come. See [Project Status](#project-status).
>
> **New here?** Read the [Pipeline Guide](./docs/pipeline-guide.md): a plain-language walkthrough of every command, what it prints, and what to do when something goes wrong.

---

## Overview

**openRec** is a developer-first, cloud-decoupled recommendation engine designed to bring collaborative filtering and personalized recommendations to resource-constrained environments.

Traditional cloud recommendation services require persistent high-bandwidth connectivity, continuously running compute, and direct database coupling. That makes them prohibitive for small and medium businesses and independent developers in regions with high data costs, unreliable connectivity and unstable power.

openRec decouples live interaction logging from heavy model training:

1. **Live ingestion (cloud):** a lightweight NestJS REST API records user interactions to PostgreSQL, exposes authenticated sync endpoints, and serves finished recommendations.
2. **Local batch training (edge / dev machine):** a Python CLI pulls only new interaction records (delta sync), caches them in SQLite, turns them into a ratings table, trains a collaborative-filtering model offline with Scikit-Surprise, and pushes small top-N lists back to the server in resumable batches.

Only compact data crosses the network: new events down, short recommendation lists up.

---

## System Architecture

```text
+-----------------------+              +------------------------+              +-----------------------+
|  Client Applications  | --(POST)-->  |  NestJS Ingestion API  | <----------> | PostgreSQL Production |
|  (Web / Mobile Apps)  | <--(GET)---  |   (ingestion-server)   |              |       Database        |
+-----------------------+              +------------------------+              +-----------------------+
                                                       ^
                                                       | (RESTful Delta Sync down, Bulk Recommendation Push up)
                                                       v
                                           +------------------------+              +-----------------------+
                                           |   Python Training CLI  | <----------> |  Local SQLite3 Cache  |
                                           |     (training-cli)     |              |  & Stage Checkpoints  |
                                           +------------------------+              +-----------------------+
                                                       |
                                            [ Pandas + Scikit-Surprise ]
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
| Recommendation write and read endpoints (`/api/recommendations/*`) | Done |

### Training CLI (Python)

| Component | Status |
| --- | --- |
| Typer CLI: `init`, `sync`, `prepare`, `train`, `push`, `status`, `run`, `regenerate-credentials` | Done |
| SQLite schema (`interactions`, `sync_state`, `recommendations`, `checkpoint_logs`) | Done |
| Delta sync engine: cursor, idempotent upserts, atomic page commits | Done |
| HTTP resilience: retry with exponential backoff and jitter, automatic token refresh | Done |
| First-run registration and credential storage in `.env` | Done |
| Live progress bars (tqdm) | Done |
| Data preparation: cleaning report, implicit-to-rating mapping, explicit-rating precedence, k-core filter | Done |
| Model training and evaluation: SVD / KNN, RMSE, MAE, precision@N, recall@N | Done |
| Top-N recommendation generation with 0-1 scores | Done |
| Atomic result swap, stage checkpoints, interrupted-run detection | Done |
| Resumable, idempotent push that skips unchanged lists | Done |
| Automated tests (pytest, `httpx.MockTransport`) | Done |
| API key/secret regeneration from the CLI (`regenerate-credentials`, signs in with your account email and password) | Done |
| Per-epoch training checkpoints | Planned |
| MovieLens benchmark and network/power-failure test report | In progress (data loaders included) |

---

## Key Technical Features

* **Offline-first delta sync:** the CLI requests only records modified since its saved cursor, in bounded pages (up to 500 events), minimizing payload size over unstable connections.
* **Safe to interrupt, everywhere:** sync writes each page and its cursor in one SQLite transaction. Training swaps in its results atomically. Push marks a batch as delivered only after the server confirmed it. Re-running any command after a crash, a dropped connection or Ctrl+C resumes without duplicates.
* **Resilient HTTP client:** transient failures (network errors, timeouts, 429 and 5xx responses) are retried with exponential backoff and jitter, honouring `Retry-After`. An expired token is refreshed automatically, once per request.
* **Implicit feedback made explicit:** views, clicks and purchases are mapped to ratings with configurable weights and diminishing returns, and explicit ratings always take precedence ([ADR-009](./docs/adr/adr-009-implicit-feedback-mapping.md)).
* **Honest evaluation:** every training run reports held-out error and ranking metrics, and a cleaning report that says exactly how many events were dropped and why.
* **Bandwidth-aware push:** users whose recommendations did not change since the last successful push are not sent again.
* **Zero production database exposure:** the CLI interacts exclusively through authenticated API endpoints.
* **Domain-agnostic schema:** built around interaction primitives (click, view, purchase, rating) plus your own event types via `--weights`, so it fits e-commerce, EdTech, streaming or publishing data.
* **Documented architecture:** trade-offs are recorded as Architecture Decision Records.

---

## Monorepo Structure

```text
openrec/
├── docs/
│   ├── pipeline-guide.md          # How to use and understand the pipeline
│   └── adr/                       # Architecture Decision Records
├── ingestion-server/              # NestJS REST API (TypeORM, PostgreSQL, Zod, Jest)
│   ├── src/
│   └── package.json
├── training-cli/                  # Python CLI (managed with uv)
│   ├── src/openrec_cli_package/
│   │   ├── cli.py                 # Typer app: init, sync, regenerate-credentials (+ registers the commands below)
│   │   ├── ml_commands.py         # prepare, train, push, status, run
│   │   ├── db.py                  # SQLite connection and core schema
│   │   ├── http.py                # Auth, credential regeneration, token refresh, retry/backoff
│   │   ├── sync.py                # Delta sync engine
│   │   ├── prepare.py             # Events -> cleaned user-item ratings
│   │   ├── train.py               # Evaluation, SVD/KNN training, top-N recommendations
│   │   ├── store.py               # Local recommendations table and stage checkpoints
│   │   └── push.py                # Resumable batch push to the server
│   ├── scripts/                   # seed_synthetic.py, load_movielens.py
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
| **Ingestion API** | NestJS (TypeScript) | TypeORM, PostgreSQL, Zod, Passport JWT, Jest | Event collection, authentication, sync endpoints, recommendation storage and serving |
| **Training CLI** | Python 3.10+, managed with [uv](https://docs.astral.sh/uv/) | Typer, HTTPX, tqdm, python-dotenv, pytest | Auth, delta sync, orchestration, push |
| **Data and ML** | Python | Pandas, NumPy, Scikit-Surprise | Data preparation, matrix-factorization training, evaluation |
| **Local cache** | SQLite3 (standard library) | none | Interaction cache, sync cursor, recommendations, stage log |

---

## Getting Started

### Prerequisites

* Node.js (v18+) and pnpm
* Python (v3.10+) and [uv](https://docs.astral.sh/uv/getting-started/installation/)
* A PostgreSQL database
* Scikit-Surprise is compiled on install. If `uv sync` fails on your platform, install the C/C++ build tools for your OS and retry.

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
uv run openrec run --project-id <your-project-uuid>      # sync -> train -> push in one go
```

On the first run with no saved credentials, the CLI prompts for a username, email and password, registers an account on the server, and stores the issued API key and secret in `training-cli/.env`. Later runs exchange them for a short-lived token automatically, so everyday commands never ask you to log in. If you lose or leak your credentials, run `uv run openrec regenerate-credentials`, which signs in with your account email and password and saves a new pair (see [Managing your credentials](#managing-your-credentials)).

Prefer to go step by step, or want to try it without a server? See the [Pipeline Guide](./docs/pipeline-guide.md).

### Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `OPENREC_SERVER_URL` | `http://127.0.0.1:4002` | Ingestion server base URL |
| `OPENREC_DB_PATH` | `openrec.db` | Local SQLite file |
| `OPENREC_SYNC_LIMIT` | `500` | Events per page (maximum 500) |
| `OPENREC_API_KEY`, `OPENREC_API_SECRET` | none | Credentials, written to `.env` on first-run registration and by `regenerate-credentials` |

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
| `openrec sync --project-id <id>` | Pull new interaction events from the server |
| `openrec prepare --project-id <id>` | Show how the cached events become a ratings table (nothing is changed) |
| `openrec train --project-id <id>` | Prepare, evaluate, train, and store top-N recommendations locally |
| `openrec push --project-id <id>` | Send stored recommendations to the server in resumable batches |
| `openrec status --project-id <id>` | Show sync position, stored recommendations, and the last pipeline run |
| `openrec run --project-id <id>` | `sync`, then `train`, then `push` |
| `openrec regenerate-credentials` | Sign in with your account email and password, get a new API key and secret, and save them to your `.env` |

Useful options (run any command with `--help` for the full list):

| Option | Commands | Meaning |
| --- | --- | --- |
| `--limit N` | `sync`, `run` | Events per page (max 500) |
| `--algo svd\|knn` | `train`, `run` | Model (default `svd`, lean; `knn` is item-based and memory heavy) |
| `--top-n N` | `train`, `run` | Recommendations per user (default 10) |
| `--weights view=1,click=2,add_to_cart=3` | `prepare`, `train` | Event weights; add your own event types here |
| `--min-user N`, `--min-item N` | `prepare`, `train` | Drop users/items with fewer ratings than N |
| `--n-factors N`, `--n-epochs N` | `train` | SVD size and training length (use more epochs on small data) |
| `--relevance-threshold X` | `train` | Rating a held-out item needs to count as "relevant" for precision/recall |
| `--batch-size N` | `push` | Max users per request (max 500) |
| `--max-payload-kb N` | `push` | Max request size in kB (default 80; servers often cap JSON bodies at 100 kB) |

Example session (output shortened):

```text
$ uv run openrec sync --project-id 3fa85f64-5717-4562-b3fc-2c963f66afa6
Syncing: 142evt [00:00, 3140.24evt/s, new=142]
✔ Synced 142 events (142 new) in 1 pages

$ uv run openrec train --project-id 3fa85f64-5717-4562-b3fc-2c963f66afa6
Events loaded:   160  (kept 160, dropped 0)
Ratings:         160 user-item pairs  (20 users x 10 items, density 80.00%)
Evaluation:      RMSE 0.282  MAE 0.218  precision@10 0.722  recall@10 0.722  (train 128, test 32)
OK Recommendations for 20 users (20 to push, 0 unchanged)

$ uv run openrec push --project-id 3fa85f64-5717-4562-b3fc-2c963f66afa6
OK Pushed 20 recommendations in 3 batches

$ uv run openrec push --project-id 3fa85f64-5717-4562-b3fc-2c963f66afa6
Nothing to push: all 20 recommendations are already on the server.
```

Running `sync` again re-fetches only the few events sitting on the cursor boundary and inserts nothing new (`new=0`), and running `push` again sends nothing: both commands are idempotent.

### Managing your credentials

Everyday commands (`sync`, `train`, `push`, `run`) authenticate with an **API key and secret** saved in `.env`. The CLI exchanges them for a short-lived token whenever it needs one and renews that token itself, so you never log in to run them.

To replace the key and secret, for example because they leaked or were lost:

```bash
uv run openrec regenerate-credentials
```

The command asks for your **account email and password** (the password is not echoed), signs in, requests a new key and secret from the server, and saves them to `.env`, with a short progress bar along the way.

* Because it signs in with your account, it works even if the old key and secret are lost or no longer valid.
* A wrong email or password prints the server's message and changes nothing.
* The new credentials are written to the `.env` in the folder you run the command from, and the last line prints the exact path. Run it from your `training-cli` folder; from anywhere else it creates a new `.env` there.
* Update any other machine, script or CI job that stores the old credentials.
* Never commit `.env`.

---

## How It Works

### 1. Sync

1. The CLI reads the saved cursor for the project from `sync_state`.
2. It requests `GET /api/sync/delta?projectId=<id>&modifiedSince=<cursor>&limit=<n>`.
3. The server returns `data`, `count`, `nextCursor` and `hasNextPage`.
4. The page's events are upserted into SQLite (primary key = server UUID, `ON CONFLICT DO NOTHING`), the write is verified, and the cursor advances, all in one transaction.
5. The loop repeats until `hasNextPage` is false.

The cursor always comes from server data, never from the local clock, and queries are inclusive of the cursor, so a boundary event can be re-sent but never skipped. See [ADR-005](./docs/adr/adr-005-delta-sync-protocol.md), [ADR-007](./docs/adr/adr-007-sqlite-local-cache.md) and [ADR-008](./docs/adr/adr-008-idempotent-sync-deduplication.md).

### 2. Prepare: events to ratings

The model needs one rating per (user, item). openRec builds it like this:

* **Explicit wins.** A `rating` event is used as is; the most recent one wins. Implicit signals for that pair are ignored.
* **Implicit signals** are scored per event type as `weight x (1 + ln(n))`, where `n` is how many such events the user produced for the item. Defaults: `view = 1`, `click = 2`, `purchase = 5`. Repeats count, with diminishing returns.
* Scores from different types are summed and clipped to the rating scale (default 1-5).
* Event types are case-insensitive. Types the defaults don't know (for example `add_to_cart`) are accepted once you give them a weight with `--weights`.
* Rows that cannot be used (unknown type, missing field, unreadable timestamp, out-of-range rating) are dropped, **counted, and reported**, never silently lost.

Rationale and alternatives: [ADR-009](./docs/adr/adr-009-implicit-feedback-mapping.md).

### 3. Train: evaluate, fit, recommend

1. **Evaluate:** hold out 20% of the ratings, train on the rest, and report RMSE, MAE, precision@N and recall@N. Skipped automatically when there are fewer than 20 ratings.
2. **Fit:** train the final model (SVD by default) on all ratings.
3. **Recommend:** for every user, rank the items they have not interacted with and keep the top N, each with a 0-1 score (the predicted rating, normalised to the rating scale).
4. **Store:** replace the previous recommendation set in a single transaction. A crash earlier leaves the previous set untouched.

### 4. Push: resumable delivery

Recommendations are sent in batches of up to 500 users (and at most 80 kB per request by default, because servers commonly cap JSON bodies at 100 kB) to `POST /api/recommendations/bulk`. A batch is marked as delivered only after the server confirmed it, and the server upserts on `(projectId, userId)`, so a repeated batch is harmless. Users whose list did not change since the last successful push are skipped. See [ADR-010](./docs/adr/adr-010-stage-checkpointing-and-resumable-push.md).

### What happens when things go wrong

| Situation | Behaviour |
| --- | --- |
| Network error, timeout, 429, 5xx | Retried with exponential backoff and jitter (up to 5 attempts) |
| 401 (expired token) | Token refreshed once, request retried |
| Other 4xx | Fails immediately with a clear error |
| Crash or Ctrl+C during sync | The current page rolls back; the cursor is unchanged; re-run resumes |
| Crash or power cut during training | Previous recommendations stay intact; `openrec status` reports the run as interrupted; re-run `train` |
| Connection lost during push | Delivered batches stay marked; re-run `push` sends only the rest |
| Server answers 413 (request too large) | `push` halves its batch size and carries on; requests are also capped by size up front |
| Event delivered twice | Ignored by primary key |
| Event belonging to another project | Sync aborts before anything is written |

### Known limitations

* **Same-timestamp pages (sync):** because queries are inclusive, many events sharing one timestamp can fill a page without advancing the cursor. The client works around this by growing the page size by one until the cursor moves. A compound `(timestamp, id)` cursor on the server is planned as the proper fix.
* **No mid-epoch resume:** checkpoints are at stage boundaries, because Surprise's `fit()` cannot be interrupted. An interrupted training run restarts from the cached data.
* **Weights are assumptions, not learned:** the event weights are configurable defaults. Implicit ratings cluster low (one view maps to 1.0), so tune `--relevance-threshold` and read precision/recall in that light.
* **Cold start:** users or items with no interactions get no personalised recommendations; there is no popularity fallback yet.
* **Only recommendations are persisted:** the fitted model is not saved. Users who disappear from the training data keep their last recommendations on the server.
* **KNN is memory heavy:** item-based KNN builds an item-by-item similarity matrix. Use SVD (the default) on large catalogs.

---

## API Overview

| Method and path | Purpose | Auth |
| --- | --- | --- |
| `POST /api/auth/register` | Create an account and receive an API key and secret | none |
| `POST /api/auth/login` | Exchange account email and password for a short-lived JWT | none |
| `POST /api/auth/token` | Exchange `x-api-key` and `x-api-secret` headers for a short-lived JWT | API key and secret |
| `POST /api/auth/keys/regenerate` | Issue a new API key and secret for the account | JWT |
| `POST /api/events` | Ingest single or batched interaction events | JWT |
| `GET /api/sync/delta` | Incremental interaction logs (`projectId`, `modifiedSince`, `limit`) | JWT |
| `POST /api/recommendations/bulk` | Store generated recommendations (up to 500 users per request) | JWT |
| `GET /api/recommendations/:userId` | Serve recommendations to client apps | JWT |

`projectId` must be a valid UUID. Bulk recommendation body:

```json
{
  "recommendations": [
    {
      "projectId": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
      "userId": "user-1",
      "recommendedItemIds": [ { "itemId": "234489", "score": 0.95 }, { "itemId": "338", "score": 0.81 } ]
    }
  ]
}
```

Interactive API documentation is available through Swagger on the running server.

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
* [ADR-009: Mapping Implicit Events to Pseudo-Ratings with Weighted, Diminishing-Returns Scoring](./docs/adr/adr-009-implicit-feedback-mapping.md)
* [ADR-010: Stage-Boundary Checkpointing, Atomic Recommendation Swap, and Resumable Idempotent Push](./docs/adr/adr-010-stage-checkpointing-and-resumable-push.md)

---

## License

Distributed under the **MIT License**. See [`LICENSE`](./LICENSE) for more information.
