# Evaluation

Generated 2026-12-16 12:01 UTC from 672 real reports in 45 batches. Model: offline rules.

| Metric | Multi-agent system | Simple rules, no agents | Better |
|---|---|---|---|
| Routing accuracy (vs. responding agency) | 1.000 | 1.000 | ↑ |
| Duplicate detection F1 | n/a | n/a | ↑ |
| Duplicate detection precision | n/a | n/a | ↑ |
| Duplicate detection recall | n/a | n/a | ↑ |
| Crew dispatches | 309 | 672 | ↓ |
| Dispatch precision (led to a repair) | 0.557 | 0.434 | ↑ |
| Wasted dispatch rate (no fault, duplicate or not the city's job) | 0.443 | 0.566 | ↓ |
| Real faults that got a crew in the window | 0.816 | 1.000 | ↑ |
| Reports merged as duplicates | 53 | 0 |  |
| Actionability AUC (score vs. repaired) | 0.605 | 0.645 | ↑ |
| Urgency Spearman (score vs. time-to-repair) | -0.232 | -0.216 | ↑ |

## How sure are we? (95% intervals)

| Metric | Multi-agent system | Simple rules, no agents | Difference | Reading |
|---|---|---|---|---|
| Dispatch precision | 0.49 to 0.63 | 0.38 to 0.49 | 0.08 to 0.17 | system better |
| Actionability AUC | 0.53 to 0.68 | 0.58 to 0.71 | -0.10 to 0.01 | no clear difference |

Dispatch precision for the system rests on 183 dispatches with a known outcome.
No language model was used in this run: both columns are rule-based.

## LLM-as-judge (1-5)

Judge skipped: no LLM API key configured

Critic revisions: 29. Mean batch latency 0.171 s.

Duplicate detection: source labels too few duplicates to score (1 labelled).
Dispatch precision and waste only count dispatches whose real outcome is known.

Ground truth comes from each request's closure record (responding agency, resolution text and time to close). Time-to-close is a proxy for how urgently the city treated a fault.
