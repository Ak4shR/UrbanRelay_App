# UrbanRelay evaluation

Generated 2026-12-10 19:44 UTC from 450 real reports in 30 batches. Model: offline rules.

| Metric | Multi-agent system | rules-only single pass | Better |
|---|---|---|---|
| Routing accuracy (vs. responding agency) | 1.000 | 1.000 | ↑ |
| Duplicate detection F1 | n/a | n/a | ↑ |
| Duplicate detection precision | n/a | n/a | ↑ |
| Duplicate detection recall | n/a | n/a | ↑ |
| Crew dispatches | 44 | 450 | ↓ |
| Dispatch precision (led to a repair) | 0.767 | 0.521 | ↑ |
| Wasted dispatch rate (no fault, duplicate or not the city's job) | 0.233 | 0.479 | ↓ |
| Reports merged as duplicates | 47 | 0 |  |
| Actionability AUC (score vs. repaired) | 0.490 | 0.484 | ↑ |
| Urgency Spearman (score vs. time-to-repair) | 0.089 | -0.083 | ↑ |

## LLM-as-judge (1-5)

Judge skipped: no LLM API key configured

Critic revisions: 18. Mean batch latency 0.238 s.

Duplicate detection: source labels too few duplicates to score (0 labelled).
Dispatch precision and waste only count dispatches whose real outcome is known.

Ground truth comes from each request's closure record (responding agency, resolution text and time to close). Time-to-close is a proxy for how urgently the city treated a fault.
