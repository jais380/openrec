# ADR 009: Mapping Implicit Events to Pseudo-Ratings with Weighted, Diminishing-Returns Scoring

- **Status:** Accepted
- **Date:** 2026-12-26

## Context

openRec stores behavioural events (`view`, `click`, `purchase`) and, occasionally, explicit `rating` events. Scikit-Surprise factorizes a `(user, item, rating)` table and is designed for explicit ratings; it has no native support for implicit feedback. Implicit signals are plentiful but noisy: a view may be curiosity, and the absence of an event is not a dislike.

## Decision

Convert events to exactly one rating per `(user, item)` pair:

1. **Explicit wins.** If a user rated an item, that rating is used and implicit signals for the pair are ignored. If several ratings exist, the most recent wins (ties resolved by the larger value, so output is deterministic).
2. **Implicit score per event type:** `weight[type] * (1 + ln(n))`, where `n` is how many events of that type the user produced for the item. Defaults: `view = 1`, `click = 2`, `purchase = 5`.
3. **Combine** the per-type scores by summing, then **clip** to the rating scale (default `1.0 - 5.0`, configurable).
4. **Repeated events are never de-duplicated.** Five clicks are a stronger signal than one; the logarithm gives diminishing returns.
5. `interaction_value` is used **only** for explicit ratings. Rows with unknown event types, missing fields, or out-of-scale ratings are dropped, and the counts are reported.
6. An optional k-core filter (`--min-user`, `--min-item`) removes users and items with too few interactions. It is off by default so small datasets are not emptied.

Weights and the scale are configuration (`--weights view=1,click=2,purchase=5`), not constants buried in code, because they are hyperparameters.

## Consequences

- Surprise can be used unchanged, and the mapping is explainable and unit-tested against hand-calculated values.
- Ratings derived from views cluster near the bottom of the scale (a single view maps to 1.0). Ranking metrics that use a "relevant if rating >= threshold" rule must use a threshold that fits this distribution; it is exposed as `--relevance-threshold`.
- The weights are a modelling assumption, not learned from data. Tuning them against held-out ranking metrics is future work.
- Users who only appear as dropped rows or who are removed by the k-core filter receive no personalised recommendations; serving code needs a popularity fallback.

## Alternatives considered

- **Confidence-weighted implicit-feedback factorization** (Hu, Koren & Volinsky, 2008): the principled approach, but unsupported by Surprise. Candidate for a later release using a dedicated library.
- **Binary interactions** (any event = 1): discards the difference between a view and a purchase.
- **Treating `interaction_value` as the rating for every event type:** couples model quality to whatever clients choose to send for views and clicks.
