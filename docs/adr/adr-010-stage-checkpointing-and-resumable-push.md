# ADR 010: Stage-Boundary Checkpointing, Atomic Recommendation Swap, and Resumable Idempotent Push

- **Status:** Accepted
- **Date:** 2026-12-26

## Context

The training CLI runs on machines with unreliable power and connectivity. A run that is interrupted must never leave half-written results, and a lost connection must not force a full re-upload. Scikit-Surprise's `fit()` runs every epoch inside one call, so a training run cannot be paused and resumed mid-epoch without replacing the library's training loop.

## Decision

1. **Checkpoints at stage boundaries.** `train` runs `prepare -> evaluate -> train -> recommend -> store`. Each transition is written to `checkpoint_logs` (`started` / `completed` / `failed`, with a JSON payload and duration). `openrec status` reports an interrupted run as "started, never completed". An interrupted training stage restarts from the cached data; the cache itself is durable (ADR-007, ADR-008).
2. **Atomic swap of results.** The new recommendation set replaces the old one in a single SQLite transaction (`DELETE` + `INSERT`). A crash before that commit leaves the previous recommendations untouched.
3. **Resumable push.** `push` sends unpushed rows in batches of at most 500 and sets `pushed_at` only **after** the server confirmed the batch (and, when the server reports an `upserted` count, only if it matches the batch size). A crash or network failure therefore costs at most one repeated batch.
4. **Idempotent server write.** The server upserts on `(projectId, userId)`, so re-sending a batch is harmless. Together with step 3 this gives at-least-once delivery with effectively-once results.
5. **Bandwidth saving.** When retraining produces an identical list for a user whose previous list was already pushed, the row keeps its `pushed_at` and is not re-sent.

6. **Bounded request size.** Servers cap JSON bodies (the NestJS/Express default is 100 KB; reverse proxies have their own limits), so `push` limits each request by bytes as well as by user count (default 80 kB) and, if a server still answers `413`, halves the batch and continues. Only a single recommendation that is itself too large is a hard failure.

## Consequences

- No mid-epoch training resume. For the dataset sizes targeted by v1 (hundreds of thousands of events trains in seconds on a laptop) restarting a stage is cheaper than the complexity of custom checkpointing. A custom SGD loop with per-epoch checkpoints is possible future work.
- The fitted model is not persisted; only recommendations are. Serving a different model later requires retraining.
- Users that disappear from the training data are removed locally but their last recommendations remain on the server until a delete endpoint exists.
- Behaviour is covered by tests that kill a push after the first batch and resume, assert that rows are never marked pushed before server confirmation, and verify the swap rolls back on failure.
