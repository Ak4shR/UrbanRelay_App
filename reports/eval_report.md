# UrbanRelay evaluation

Generated 2026-12-02T00:45:58.561855+00:00 · 450 real reports in 30 batches · LLM: offline rules

| Metric | Multi-agent system | rules-only single pass | Better |
|---|---|---|---|
| Routing accuracy (vs. responding agency) | 1.000 | 1.000 | ↑ |
| Duplicate detection F1 | n/a | n/a | ↑ |
| Duplicate detection precision | 0.000 | n/a | ↑ |
| Duplicate detection recall | n/a | n/a | ↑ |
| Crew dispatches | 403 | 450 | ↓ |
| Dispatch precision (led to a repair) | 0.040 | 0.038 | ↑ |
| Wasted dispatch rate (dup / not found) | 0.032 | 0.036 | ↓ |
| Actionability AUC (score vs. repaired) | 0.463 | 0.408 | ↑ |
| Urgency Spearman (score vs. time-to-repair) | -0.040 | -0.306 | ↑ |

## LLM-as-judge (1-5)

Judge skipped: no LLM API key configured

Critic revisions: 15 · mean batch latency 2.053 s

Ground truth comes from each request's closure record (responding agency, resolution text and time to close). Time-to-close is a proxy for how urgently the city treated a fault.
