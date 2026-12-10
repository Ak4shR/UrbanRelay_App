# UrbanRelay evaluation

Generated 2026-12-10 19:32 UTC from 450 real reports in 30 batches. Model: offline rules.

| Metric | Multi-agent system | rules-only single pass | Better |
|---|---|---|---|
| Routing accuracy (vs. responding agency) | 1.000 | 1.000 | ↑ |
| Duplicate detection F1 | n/a | n/a | ↑ |
| Duplicate detection precision | n/a | n/a | ↑ |
| Duplicate detection recall | n/a | n/a | ↑ |
| Crew dispatches | 385 | 450 | ↓ |
| Dispatch precision (led to a repair) | 0.558 | 0.532 | ↑ |
| Wasted dispatch rate (no fault, duplicate or not the city's job) | 0.442 | 0.468 | ↓ |
| Reports merged as duplicates | 25 | 0 |  |
| Actionability AUC (score vs. repaired) | 0.539 | 0.489 | ↑ |
| Urgency Spearman (score vs. time-to-repair) | -0.119 | -0.119 | ↑ |

## LLM-as-judge (1-5)

Judge skipped: no LLM API key configured

Critic revisions: 19. Mean batch latency 0.216 s.

Duplicate detection: source labels too few duplicates to score (0 labelled).
Dispatch precision and waste only count dispatches whose real outcome is known.

Ground truth comes from each request's closure record (responding agency, resolution text and time to close). Time-to-close is a proxy for how urgently the city treated a fault.
