# ADR 009: Mapping Implicit Events to Pseudo-Ratings with Weighted, Diminishing-Returns Scoring

* **Status:** Accepted
* **Date:** 2026-12-26
* **Deciders:** Jude (Lead Engineer)
* **Technical Domain:** Machine Learning Pipeline / Feature Engineering / Recommendation Engine

---

## Context and Problem Statement

OpenRec stores behavioural interaction events (`view`, `click`, `purchase`) and, occasionally, explicit `rating` events. Scikit-Surprise factorizes a `(user, item, rating)` table and is designed for explicit ratings; it has no native support for implicit feedback.

Implicit signals are abundant compared to explicit ratings, but they are noisy: a view may simply be curiosity, and the absence of an event does not indicate dislike. We need a deterministic, configurable mapping that converts raw events into a single rating per `(user, item)` pair while preserving explicit ratings and handling malformed or sparse rows safely.

---

## Options Considered

### Option A: Binary Interactions (Any Event = 1)
Collapse all recorded interactions for a `(user, item)` pair into a binary indicator (`1` if present, `0` otherwise).

* **Pros:** Simple to compute and requires no weighting configuration.
* **Cons:**
  * Discards critical intent differences between a passive view and a purchase.
  * Loses frequency information from repeated interactions.

### Option B: Treat `interaction_value` as the Rating for All Event Types
Pass `interaction_value` directly as the rating for every event regardless of `event_type`.

* **Pros:** Requires no event-type scoring rules.
* **Cons:**
  * Couples recommendation model quality directly to arbitrary client payloads for views and clicks.

### Option C: Weighted, Diminishing-Returns Implicit Mapping with Explicit Override (Chosen)
Convert events to exactly one rating per `(user, item)` pair using a configurable pipeline:

1. **Explicit precedence:** If a user explicitly rated an item, use that rating and ignore implicit signals for the pair. If multiple ratings exist, the most recent wins (ties broken by the larger value for determinism).
2. **Implicit scoring with log saturation:** Compute `weight[type] * (1 + ln(n))` per event type, where `n` is the count of that event type for the `(user, item)` pair (defaults: `view = 1`, `click = 2`, `purchase = 5`).
3. **Aggregation & clipping:** Sum per-type implicit scores and clip to the configured rating scale (default `1.0 - 5.0`).
4. **No pre-deduplication of repeated events:** Repeated events are preserved so frequency contributes via diminishing returns.
5. **Strict value scoping & validation:** `interaction_value` is used only for explicit ratings. Rows with unknown event types, missing fields, or out-of-scale ratings are dropped and reported in counts.
6. **Optional k-core filtering:** Support `--min-user` and `--min-item` pruning off by default so small datasets are not emptied.

Weights and scale are exposed via configuration (e.g., `--weights view=1,click=2,purchase=5`) rather than hardcoded.

* **Pros:**
  * Allows Scikit-Surprise to run unchanged with transparent, auditable scoring.
  * Captures repeated engagement without letting power users dominate linearly.
  * Protects training data from malformed rows and keeps small datasets usable by default.
* **Cons:**
  * View-derived scores cluster near the lower end of the scale (a single view maps to `1.0`), requiring threshold alignment (`--relevance-threshold`) for ranking evaluation.
  * Initial weights are heuristic assumptions rather than learned parameters.

---

## Decision Outcome

**Chosen Option:** **Option C (Weighted, Diminishing-Returns Implicit Mapping with Explicit Override)**.

Option C gives OpenRec an explainable, configurable bridge from noisy implicit telemetry to Scikit-Surprise's rating matrix while keeping data-cleaning behavior explicit and testable.

---

## Consequences & Trade-offs

### Positive Consequences
1. **Explainability & Testability:** Pseudo-ratings can be unit-tested directly against hand-calculated values.
2. **Configurable Hyperparameters:** Weights, scale bounds, and k-core thresholds can be tuned without modifying core code.
3. **Safe Data Hygiene:** Dropped rows are tracked and reported rather than silently corrupting factorization.

### Negative Consequences / Risks to Mitigate
1. **Threshold Sensitivity:** Ranking metrics using a relevance cutoff must use `--relevance-threshold` matched to the resulting score distribution.
2. **Cold / Pruned Users:** Users dropped during validation or pruned by k-core filtering have no personalized scores and require a popularity fallback at serving time.
3. **Heuristic Weights:** Tuning weights against held-out ranking metrics remains future work.

---

## Compliance & Validation

This decision is validated by:
* Unit tests verifying explicit-rating precedence, tie-breaking, `weight * (1 + ln(n))` calculations, clipping, and dropped-row reporting.
* CLI configuration support for `--weights`, `--min-user`, `--min-item`, and `--relevance-threshold`.
