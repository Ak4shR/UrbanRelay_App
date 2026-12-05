# UrbanRelay evaluation

Generated 2026-12-04 23:43 UTC from 300 real reports in 20 batches. Model: offline rules.

| Metric | Multi-agent system | rules-only single pass | Better |
|---|---|---|---|
| Routing accuracy (vs. responding agency) | 1.000 | 1.000 | ↑ |
| Duplicate detection F1 | n/a | n/a | ↑ |
| Duplicate detection precision | n/a | n/a | ↑ |
| Duplicate detection recall | n/a | n/a | ↑ |
| Crew dispatches | 44 | 300 | ↓ |
| Dispatch precision (led to a repair) | 0.394 | 0.365 | ↑ |
| Wasted dispatch rate (no fault, duplicate or not the city's job) | 0.606 | 0.635 | ↓ |
| Reports merged as duplicates | 25 | 0 |  |
| Actionability AUC (score vs. repaired) | 0.656 | 0.676 | ↑ |
| Urgency Spearman (score vs. time-to-repair) | -0.273 | -0.286 | ↑ |

## LLM-as-judge (1-5)

Judge skipped: no LLM API key configured

Critic revisions: 10. Mean batch latency 1.088 s.

Duplicate detection: source labels too few duplicates to score (2 labelled).
Dispatch precision and waste only count dispatches whose real outcome is known.

Ground truth comes from each request's closure record (responding agency, resolution text and time to close). Time-to-close is a proxy for how urgently the city treated a fault.
