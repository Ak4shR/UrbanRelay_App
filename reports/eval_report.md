# UrbanRelay evaluation

Generated 2026-12-21 12:56 UTC from 450 real reports in 30 batches. Model: offline rules.

| Metric | Multi-agent system | rules-only single pass | Better |
|---|---|---|---|
| Routing accuracy (vs. responding agency) | 1.000 | 1.000 | ↑ |
| Duplicate detection F1 | 0.327 | 0.000 | ↑ |
| Duplicate detection precision | 0.195 | n/a | ↑ |
| Duplicate detection recall | 1.000 | 0.000 | ↑ |
| Crew dispatches | 26 | 450 | ↓ |
| Dispatch precision (led to a repair) | 0.714 | 0.537 | ↑ |
| Wasted dispatch rate (no fault, duplicate or not the city's job) | 0.286 | 0.463 | ↓ |
| Reports merged as duplicates | 41 | 0 |  |
| Actionability AUC (score vs. repaired) | 0.629 | 0.603 | ↑ |
| Urgency Spearman (score vs. time-to-repair) | -0.121 | -0.029 | ↑ |

## LLM-as-judge (1-5)

Judge skipped: no LLM API key configured

Critic revisions: 27. Mean batch latency 0.219 s.

Dispatch precision and waste only count dispatches whose real outcome is known.

Ground truth comes from each request's closure record (responding agency, resolution text and time to close). Time-to-close is a proxy for how urgently the city treated a fault.
