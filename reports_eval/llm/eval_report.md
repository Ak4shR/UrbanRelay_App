# UrbanRelay evaluation

Generated 2026-12-04 23:37 UTC from 600 real reports in 40 batches. Model: gemini:gemini-3.8-flash, groq:qwen/qwen3.8-27b.

| Metric | Multi-agent system | LLM-only single pass | Better |
|---|---|---|---|
| Routing accuracy (vs. responding agency) | 1.000 | 1.000 | ↑ |
| Duplicate detection F1 | n/a | n/a | ↑ |
| Duplicate detection precision | n/a | n/a | ↑ |
| Duplicate detection recall | n/a | n/a | ↑ |
| Crew dispatches | 513 | 600 | ↓ |
| Dispatch precision (led to a repair) | 0.404 | 0.412 | ↑ |
| Wasted dispatch rate (no fault, duplicate or not the city's job) | 0.596 | 0.588 | ↓ |
| Reports merged as duplicates | 30 | 0 |  |
| Actionability AUC (score vs. repaired) | 0.591 | 0.643 | ↑ |
| Urgency Spearman (score vs. time-to-repair) | -0.300 | -0.356 | ↑ |

## LLM-as-judge (1-5)

Judge failed: gemini:gemini-3.8-flash: circuit open; groq:qwen/qwen3.8-27b: circuit open

Critic revisions: 17. Mean batch latency 1.883 s.

Duplicate detection: source labels too few duplicates to score (2 labelled).
Dispatch precision and waste only count dispatches whose real outcome is known.

Ground truth comes from each request's closure record (responding agency, resolution text and time to close). Time-to-close is a proxy for how urgently the city treated a fault.
