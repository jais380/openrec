# openRec Pipeline Guide

How to run the openRec training pipeline, how to read what it prints, what to do when something goes wrong, and how to explain it to someone else.

---

## 1. The 60-second explanation

openRec is a recommendation engine you can run on a laptop with bad internet and unreliable power.

Your app logs what users do (views, clicks, purchases, ratings) to a small server in the cloud. Every so often you run the openRec command-line tool on your own machine. It:

1. **downloads only the new events** since last time,
2. **turns them into a table** of "how much did each user like each item",
3. **trains a model** that spots patterns ("people who liked these also liked those"),
4. **uploads a short top-N list per user** back to the server.

Your app then asks the server "what should I show user X?" and gets the list instantly.

The heavy computing happens on your machine, where you control cost and power. Only small things travel over the network. Every step can be interrupted and re-run safely, which matters when the connection drops or the lights go out.

---

## 2. The whole flow in one picture

```text
  server (cloud)                          your machine
  ──────────────                          ───────────────────────────────────────────────

  events in Postgres ──── sync ─────────► interactions table (SQLite)
                                                   │
                                                   │ prepare   clean events, build one rating per (user, item)
                                                   ▼
                                           ratings table (in memory)
                                                   │
                                                   │ train     evaluate on held-out data, fit model, rank items
                                                   ▼
  recommendation_predictions ◄── push ──── recommendations table (SQLite)
  (served to your app)                     + checkpoint_logs (what ran, when, did it finish)
```

`run` does sync, then train, then push in one command. `prepare` is a read-only preview. `status` tells you where things stand.

---

## 3. Quickstart

Assumes the ingestion server is running and you have a project UUID (the `projectId` your app sends with its events).

```bash
cd training-cli
uv sync                                                   # once: install dependencies

uv run openrec run --project-id <your-project-uuid>       # sync -> train -> push
uv run openrec status --project-id <your-project-uuid>    # check the result
```

**First run only:** the CLI has no credentials yet, so it asks for a username, email and password, registers an account, and saves the API key and secret into `training-cli/.env`. After that it signs in automatically and renews its short-lived token whenever it expires, so everyday commands never ask you to log in. To replace your credentials later (for example if they are lost), see `regenerate-credentials` in section 4, which signs in with your account email and password.

### Try it without a server

You can explore everything except `sync` and `push` using synthetic data:

```bash
uv run python scripts/seed_synthetic.py --project-id demo --users 2000 --items 500 --events 60000
uv run openrec prepare --project-id demo
uv run openrec train   --project-id demo
uv run openrec status  --project-id demo
```

### Step by step instead of `run`

```bash
uv run openrec init                                   # create the local database (other commands also do this)
uv run openrec sync    --project-id <id>              # download new events
uv run openrec prepare --project-id <id>              # preview the ratings table
uv run openrec train   --project-id <id>              # build recommendations locally
uv run openrec push    --project-id <id>              # upload them
uv run openrec status  --project-id <id>
```

Use `--help` on any command (for example `uv run openrec train --help`) to see all its options.

---

## 4. Command reference

Every command accepts `--db-path` (or the `OPENREC_DB_PATH` environment variable) to choose the local SQLite file. The default is `openrec.db` in the folder you run the command from, so run commands from the same folder each time.

### `init`
Creates the local database and tables. Safe to run any number of times. The other commands create what they need on their own, so you rarely need this.

### `sync`: download new events

```bash
uv run openrec sync --project-id <id> [--limit 500] [--server-url URL] [--db-path PATH]
```

```text
Syncing project 3fa85f64-5717-4562-b3fc-2c963f66afa6 from http://localhost:4002...
Syncing: 142evt [00:00, 3140.24evt/s, new=142]
✔ Synced 142 events (142 new) in 1 pages
```

* The bar counts events as they arrive; `new=` is how many were genuinely added to your local cache.
* With small pages you may see the totals differ, for example `✔ Synced 163 events (160 new) in 4 pages`. **fetched (163)** includes a few events the server re-sends on purpose at each page boundary so none can be skipped; **new (160)** is what was actually added. The difference is not a problem.
* Run it again straight away and you will see `new=0`: nothing is duplicated.
* `--limit` is the page size (maximum 500). Smaller pages mean more requests but less lost if a connection drops.

### `prepare`: preview the ratings table (changes nothing)

```bash
uv run openrec prepare --project-id <id> [--min-user N] [--min-item N] [--weights ...] [--sample-out sample.csv]
```

```text
Events loaded:   160  (kept 160, dropped 0)
Events by type:  {'rating': 160}
Ratings:         160 user-item pairs  (20 users x 10 items, density 80.00%)
Mean rating:     3.00
Sample written to sample.csv
```

Use it to check that your data looks sane before training. `--sample-out` writes 20 random rows to a CSV you can open and compare against your raw events by hand. See section 6 for what each number means.

### `train`: evaluate, fit, and store recommendations locally

```bash
uv run openrec train --project-id <id> [options]
```

```text
  - prepare...
  - evaluate...
  - train...
  - recommend...
  - store...
Events loaded:   160  (kept 160, dropped 0)
Ratings:         160 user-item pairs  (20 users x 10 items, density 80.00%)
Evaluation:      RMSE 0.282  MAE 0.218  precision@10 0.722  recall@10 0.722  (train 128, test 32)
OK Recommendations for 20 users (20 to push, 0 unchanged)  run 88b40a538ddb
Next: openrec push --project-id 3fa85f64-…
```

| Option | Default | What it does |
| --- | --- | --- |
| `--algo` | `svd` | `svd` is fast and lean. `knn` is item-based and memory heavy on large catalogs |
| `--top-n` | 10 | Recommendations per user |
| `--n-factors` | 50 | SVD size. Use a small number (3 to 10) for small data |
| `--n-epochs` | 20 | SVD training length. Use 100 or more for small data |
| `--test-size` | 0.2 | Share of ratings held out for evaluation |
| `--seed` | 42 | Same seed and same data give the same result |
| `--weights` | `view=1,click=2,purchase=5` | Event weights. Add your own types, e.g. `add_to_cart=3` |
| `--min-user`, `--min-item` | 1 | Drop users/items with fewer ratings than this |
| `--relevance-threshold` | 3.5 | A held-out rating at or above this counts as "relevant" |
| `--skip-eval` | off | Skip the evaluation step (faster) |

`train` never talks to the server. The result sits in the local `recommendations` table until you `push`.

### `push`: upload recommendations

```bash
uv run openrec push --project-id <id> [--batch-size 500] [--max-payload-kb 80] [--server-url URL]
```

```text
OK Pushed 20 recommendations in 3 batches
```

Run it again and nothing is sent:

```text
Nothing to push: all 20 recommendations are already on the server.
```

If the connection dies halfway, the batches already delivered stay marked. Run `push` again and it sends only the rest.

**Request size:** servers limit how big a JSON request may be (NestJS/Express default: 100 kB). `push` keeps each request under `--max-payload-kb` (default 80 kB), so 2,000 users with 10 scored items each go out in about a dozen requests. If a server still answers `413`, `push` halves the batch, tells you, and carries on. If you raise the server's limit, you can raise `--max-payload-kb` to send fewer, larger requests.

### `status`: where do things stand?

```text
Sync cursor:      2026-03-01T00:02:39.000Z
Cached events:    160
Recommendations:  20 stored, 0 waiting to be pushed
Last run:         run f3fa363df388: last completed stage 'store' at 2026-12-26 17:22:17 UTC
```

* **Sync cursor:** how far the sync has read. "never synced" means you have not run `sync` yet.
* **waiting to be pushed:** recommendations that exist locally but are not on the server yet.
* **Last run:** if it says **INTERRUPTED**, a run started and never finished (power cut, Ctrl+C, crash). Just run the command again. If it says **FAILED**, the message names the stage.

### `run`: the whole pipeline

```bash
uv run openrec run --project-id <id> [--limit 500] [--top-n 10] [--algo svd] [--server-url URL]
```

Does `sync`, then `train`, then `push`. It only exposes a few options; when you are tuning the model, run `train` on its own.

### `regenerate-credentials`: get a new API key and secret

```bash
uv run openrec regenerate-credentials [--server-url URL]
```

```text
email: you@example.com
password:
Done                         ██████████████████████████████████████████████████████ 3/3
✔ <the confirmation message your server returns>
New API key and secret saved to C:\path\to\training-cli\.env
```

Use it when your key or secret leaked, was lost, or you want to rotate it. You sign in with your **account email and password** (the password is not shown as you type). A three-step progress bar then shows *Signing in*, *Requesting new credentials* and *Saving to .env*, and the new `OPENREC_API_KEY` and `OPENREC_API_SECRET` replace the old ones in your `.env`.

Everyday commands do not log in: they use the saved key and secret and renew their short-lived token automatically. This is the one command that uses your account password instead, so it still works when the saved credentials are lost or no longer valid.

Things to know:

* **Run it from the folder that contains your `.env`** (normally `training-cli`). The new credentials go to the `.env` in the current folder, and the last line prints the exact path. From any other folder it creates a new `.env` there.
* **A wrong email or password** prints the server's message (for example `Invalid Credentials`) and changes nothing.
* **Update every other place that stores the old pair** (another machine, a scheduled job, CI).
* The command name uses a hyphen: `regenerate-credentials`.

---

## 5. What each stage does, and why

### Sync
Asks the server for events newer than the saved cursor, one page at a time, and stores each page together with the new cursor **in a single database transaction**. If anything fails mid-page, the page is rolled back and the cursor does not move, so the next run simply repeats it. Events have server-assigned IDs, so receiving one twice changes nothing. (Design: ADR-005, ADR-007, ADR-008.)

### Prepare: turning behaviour into ratings
The model expects one number per (user, item): "how much did this user like this item?". Your data is a list of things users did. The conversion:

| Rule | Example |
| --- | --- |
| A real `rating` always wins over behaviour, and the newest rating wins | User rated an item 2, later clicked it: rating is 2 |
| Behaviour is scored `weight × (1 + ln(count))` per event type | 3 views: `1 × (1 + ln 3) = 2.10` |
| Scores from different event types are added | plus 1 click: `2 × (1 + ln 1) = 2.0`, total **4.10** |
| The total is capped to the scale (default 1 to 5) | A purchase plus lots of views never exceeds 5 |
| Repeats count, with diminishing returns | 3 views is more than 1 view, but not 3× as much |

These weights are **assumptions you can change**, not facts learned from data. Why this approach and what else was considered: ADR-009.

Prepare also **cleans** and tells you what it dropped:

* event types are case-insensitive (`CLICK` equals `click`),
* types it does not know (for example `add_to_cart`) are dropped *and listed in the report* until you give them a weight with `--weights add_to_cart=3`,
* events with missing fields, unreadable timestamps, or an out-of-range rating are dropped and counted.

### Evaluate: how good is the model?
Hides 20% of the ratings, trains on the other 80%, then asks the model to predict the hidden ones. Section 6 explains the numbers. With fewer than 20 ratings it skips this step because the result would be meaningless.

### Train
Fits the final model on **all** the data. **SVD** (matrix factorization) learns a few hidden "taste factors" for users and items and predicts a rating from how well they match. It is fast and uses little memory. **KNN** predicts from similar items; it is slower and needs a lot of memory on big catalogs.

### Recommend
For each user, scores every item they have *not* interacted with and keeps the best N. Each recommendation carries a **score from 0 to 1**: the predicted rating squeezed into that range (0 is the bottom of the rating scale, 1 the top). Treat it as "how strongly the model favours this", not as a probability.

### Store
Replaces the old recommendations with the new ones **in one transaction**, so there is never a half-written set. If a user's list is identical to one already delivered, it keeps its "delivered" mark and is not sent again, which saves bandwidth.

### Push
Sends users in batches of up to 500 in this shape:

```json
{ "recommendations": [
  { "projectId": "…", "userId": "u1",
    "recommendedItemIds": [ { "itemId": "a0", "score": 0.99 }, { "itemId": "b2", "score": 0.01 } ] }
] }
```

A batch is marked "delivered" **only after the server says OK**. The server upserts by (projectId, userId), so re-sending a batch is harmless. Together these mean a crash costs you at most one repeated batch. (Design: ADR-010.)

---

## 6. Reading the numbers

### The cleaning report

| Field | Meaning |
| --- | --- |
| Events loaded / kept / dropped | Rows read from the local cache, how many survived cleaning, how many did not |
| dropped: missing fields / unreadable timestamps / unknown event types / invalid ratings | Why rows were dropped. Anything above zero deserves a look |
| Events by type | How many of each event type survived |
| user-item pairs | How many (user, item) combinations have a rating: the size of the training table |
| users × items | Distinct users and items in that table |
| density | pairs ÷ (users × items). The share of the matrix that is filled in. Real data is often below 1%; very low density means little to learn from |
| Mean rating | Average pseudo-rating. Behaviour-only data sits low (one view = 1.0) |

### The evaluation line

```text
Evaluation: RMSE 0.282  MAE 0.218  precision@10 0.722  recall@10 0.722  (train 128, test 32)
```

| Metric | Plain English | Better is |
| --- | --- | --- |
| **RMSE** | Typical size of the error when predicting a hidden rating, punishing big misses | lower |
| **MAE** | Average absolute error, easier to read: "off by about 0.2 on a 1 to 5 scale" | lower |
| **precision@N** | Of the top N items we would show, what share were things the user liked | higher |
| **recall@N** | Of everything the user liked in the hidden set, what share appeared in our top N | higher |
| **train / test** | Ratings used to learn / ratings used to check | |

What counts as "liked" is `--relevance-threshold` (default 3.5). Because behaviour-derived ratings are low, **a threshold of 3.5 can make precision and recall look terrible on implicit data even when the model is fine**. Try a lower value such as 2.5 and see whether the numbers move. Only compare runs that use the same threshold, seed and data.

The example numbers above come from tiny synthetic data built to have obvious taste groups. They show the pipeline works; they are not a benchmark.

---

## 7. When something goes wrong

### Safe to interrupt: what to do

| What happened | State afterwards | What to do |
| --- | --- | --- |
| Ctrl+C or crash during `sync` | Pages already saved are kept; the current page was rolled back | Run `sync` again |
| Power cut during `train` | Old recommendations are untouched; `status` says INTERRUPTED | Run `train` again |
| Connection lost during `push` | Delivered batches are marked; the rest are not | Run `push` again |
| `push` fails with a validation error (400/422) | Nothing for that batch was marked | Read the server's message in the error, fix the cause (see below), run `push` again |
| Not sure what state you are in | | Run `status` |

### Common messages

**`All N events were dropped during cleaning. Unknown event types: …`**
Your server uses event names openrec does not know. The message names them. Give each one a weight:

```bash
uv run openrec train --project-id <id> --weights add_to_cart=3,like=2
```

**`No usable ratings left after cleaning and filtering`**
Some events survived cleaning but filters (`--min-user`, `--min-item`) removed everything. Lower them, or check `prepare` output.

**`No interactions found for project …`**
Wrong `--project-id`, or you have not synced. Run `sync`, and check you are in the same folder as your `openrec.db` (or pass `--db-path`).

**`400 Bad Request … recommendations.0.projectId: Invalid UUID`**
The server requires the project id to be a UUID, so a made-up id like `demo` is rejected at `push` time. Use a UUID everywhere, including when you seed demo data: `--project-id 3fa85f64-5717-4562-b3fc-2c963f66afa6`. Nothing was marked as pushed, so re-train under the UUID project and push again.

**`413 Payload Too Large`**
A request was bigger than the server's body limit. Current versions shrink the batch automatically. If you see "rejected a single recommendation … (413)", raise the server's limit (in NestJS: `app.useBodyParser('json', { limit: '1mb' })`; behind nginx also raise `client_max_body_size`).

**`No local recommendations. Run 'openrec train' first.`**
`push` has nothing to send yet.

**Asked to register again on a later run**
The CLI did not find your saved key. Run commands from the folder that contains `.env`, or set `OPENREC_API_KEY` and `OPENREC_API_SECRET`.

**`regenerate-credentials` fails with `400 Bad Request … Invalid Credentials`**
The account email or password is wrong. Nothing was changed.

**A new `.env` appeared in the wrong folder**
`regenerate-credentials` saves to the `.env` in the folder where you ran it. Copy the two values into your project's `.env`, delete the stray file, and next time run it from the project folder.

**`Sync failed: … 401`**
Credentials rejected, for example because they were regenerated on another machine. Run the command from the folder that contains your `.env`. Then either copy the current key and secret into this machine's `.env`, or run `uv run openrec regenerate-credentials`, which signs in with your account email and password and saves a fresh pair.

**Precision/recall near zero**
Check `--relevance-threshold` (section 6), whether you have enough data, and that small datasets use more epochs and fewer factors (`--n-factors 5 --n-epochs 100`).

**Synced more events than "new"**
Normal. A few events are re-sent at each page boundary and ignored as duplicates.

---

## 8. Tuning cheat sheet

* **Few events (hundreds):** `--n-factors 5 --n-epochs 100`. The defaults are tuned for much larger data and will underfit.
* **Your own event names:** `--weights name=value,…`. Higher weight means a stronger signal of interest.
* **Too many one-off users and items:** `--min-user 3 --min-item 5` removes the long tail (those users then get no personalised list).
* **Memory pressure:** stay on `svd`; avoid `knn` for catalogs with many thousands of items.
* **Reproducibility:** keep `--seed` fixed when comparing settings.
* **Compare settings fairly:** change one thing at a time and write down the evaluation line each time.

---

## 9. Glossary

* **Cursor:** a bookmark ("I have read events up to this timestamp") saved locally between syncs.
* **Delta sync:** downloading only what changed since the cursor.
* **Idempotent:** doing it twice has the same effect as doing it once.
* **Implicit feedback:** signals from behaviour (views, clicks, purchases) rather than stated ratings.
* **Explicit feedback:** a rating the user gave.
* **Collaborative filtering:** recommending based on patterns across many users' behaviour.
* **Matrix factorization (SVD):** learning a few hidden "taste factors" per user and item and predicting from how well they match.
* **Density:** the share of possible user-item pairs that have a rating.
* **k-core filter:** repeatedly removing users and items with too few interactions.
* **Held-out set:** ratings hidden during training and used only to measure quality.
* **Cold start:** a new user or item with no history, which the model cannot personalise for yet.
* **Upsert:** insert, or update if it already exists.
* **Transaction:** a group of database changes that all happen or none do.
* **API key and secret:** your long-lived credentials, stored in `.env`. The CLI exchanges them for a short-lived token whenever it talks to the server.
* **ADR:** Architecture Decision Record, a short document explaining one design decision and its alternatives.
