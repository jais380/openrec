# ADR 010: Stage-Boundary Checkpointing, Atomic Recommendation Swap, and Resumable Idempotent Push

* **Status:** Accepted
* **Date:** 2026-12-26
* **Deciders:** Jude (Lead Engineer)
* **Technical Domain:** Reliability / Offline Training Pipeline / Sync & Persistence

---

## Context and Problem Statement

The OpenRec training CLI operates on machines subject to unreliable power and intermittent connectivity. An interruption mid-run must never leave partially written recommendation sets, and a dropped connection must not force re-uploading already-synced results.

Additionally, Scikit-Surprise's `fit()` executes all training epochs inside a single call, making mid-epoch pause/resume impossible without replacing the underlying library loop.

---

## Options Considered

### Option A: Monolithic Run with Full Re-Upload on Failure
Execute training and recommendation pushes as an untracked batch; if any step fails, re-run from scratch and re-send all recommendations.

* **Pros:** Minimal orchestration and logging code.
* **Cons:**
  * Wastes bandwidth and time on flaky connections.
  * Leaves ambiguous failure states with no visibility into which stage broke.

### Option B: Custom Epoch-Level Checkpointing Inside Training
Replace Scikit-Surprise's training routine with a custom SGD loop that checkpoints weights after every epoch.

* **Pros:** Enables fine-grained resume inside long matrix factorization runs.
* **Cons:**
  * High implementation and maintenance complexity for v1 dataset sizes (hundreds of thousands of events typically train in seconds on a laptop).

### Option C: Stage-Boundary Checkpointing, Atomic Swap, and Resumable Push (Chosen)
Structure execution and persistence around crash-safe boundaries:

1. **Stage-boundary checkpoints:** Run `train` through `prepare -> evaluate -> train -> recommend -> store`, recording `started`, `completed`, or `failed` (with JSON payload and duration) in `checkpoint_logs`. Surface incomplete runs in `openrec status` as "started, never completed," restarting interrupted stages from the durable SQLite cache.
2. **Atomic result swap:** Replace prior local recommendations with the new set inside a single SQLite transaction (`DELETE` + `INSERT`) so crashes before commit preserve existing predictions.
3. **Resumable batched push:** Upload unpushed rows in batches of at most 500, marking `pushed_at` only after server confirmation (and matching `upserted` count when reported), bounding loss on failure to at most one batch.
4. **Idempotent server persistence:** Rely on server-side upserts keyed by `(projectId, userId)` for at-least-once delivery with effectively-once state.
5. **Diff-aware bandwidth savings:** Skip re-sending unchanged recommendation lists for users whose previous list was already pushed.

* **Pros:**
  * Bounds retry work after disconnects or power cuts without custom training-loop internals.
  * Keeps local recommendations consistent across crashes.
  * Minimizes redundant network traffic on repeated training runs.
* **Cons:**
  * No mid-epoch resume during `fit()`.
  * Only recommendations are persisted (not the fitted model), so switching models requires retraining.

---

## Decision Outcome

**Chosen Option:** **Option C (Stage-Boundary Checkpointing, Atomic Recommendation Swap, and Resumable Idempotent Push)**.

Option C matches the operational reality of edge hardware and v1 scale: it guarantees atomic local swaps, observable stage failures, and bandwidth-conscious resumable uploads without over-engineering the factorization engine.

---

## Consequences & Trade-offs

### Positive Consequences
1. **Crash Safety:** Failed swaps roll back cleanly; interrupted pushes repeat at most one batch.
2. **Operational Visibility:** `checkpoint_logs` and `openrec status` pinpoint stalled or failed pipeline stages.
3. **Lower Egress Costs:** Unchanged user recommendation lists are not re-uploaded.

### Negative Consequences / Risks to Mitigate
1. **Stale Server Predictions for Removed Users:** Users absent from newer training sets are removed locally but remain on the server until a deletion endpoint is introduced.
2. **Retraining for Model Changes:** Because fitted models are not stored, evaluating a different algorithm requires a fresh `train` pass.

---

## Compliance & Validation

This decision is validated by:
* Tests that terminate a push after the first batch, resume, and verify `pushed_at` is only set after server confirmation.
* Tests confirming failed recommendation swaps roll back without altering prior local predictions.
* `checkpoint_logs` entries covering stage transitions, durations, and status reporting in `openrec status`.
