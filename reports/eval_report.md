# UrbanRelay evaluation

Generated 2026-12-28 14:12 UTC from 450 real reports in 30 batches. Model: offline rules.

| Metric | Multi-agent system | rules-only single pass | Better |
|---|---|---|---|
| Routing accuracy (vs. responding agency) | 1.000 | 1.000 | ↑ |
| Duplicate detection F1 | 0.305 | 0.000 | ↑ |
| Duplicate detection precision | 0.182 | n/a | ↑ |
| Duplicate detection recall | 0.941 | 0.000 | ↑ |
| Crew dispatches | 36 | 450 | ↓ |
| Dispatch precision (led to a repair) | 0.621 | 0.514 | ↑ |
| Wasted dispatch rate (no fault, duplicate or not the city's job) | 0.379 | 0.486 | ↓ |
| Reports merged as duplicates | 88 | 0 |  |
| Actionability AUC (score vs. repaired) | 0.607 | 0.564 | ↑ |
| Urgency Spearman (score vs. time-to-repair) | -0.029 | -0.021 | ↑ |

## LLM-as-judge (1-5)

Judge skipped: no LLM API key configured

Critic revisions: 22. Mean batch latency 0.185 s.

Dispatch precision and waste only count dispatches whose real outcome is known.

Ground truth comes from each request's closure record (responding agency, resolution text and time to close). Time-to-close is a proxy for how urgently the city treated a fault.
