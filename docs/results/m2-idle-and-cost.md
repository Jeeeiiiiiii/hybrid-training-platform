# M2 logic check: idle-GPU rule and cost view

Run at 2026-11-17 05:41 UTC on a kind cluster with **simulated GPUs**. Utilisation is a number set by an annotation, and the prices are examples. This run proves the rule, the actions and the arithmetic work end to end. **The hours and costs below are not results to quote.** Real numbers come from the real-GPU session.

**Result: 9/9 checks passed.** Rule: below 5% for 120 s (shortened for the test; a realistic window is 30 minutes or more).

## Checks

| # | Check | Result | Detail |
|---|---|---|---|
| 1 | busy job (team A, 2 GPUs) and idle notebook (team B, 1 GPU) are running | PASS |  |
| 2 | after 30 s nothing is flagged: a pod is not idle until watched for a full window | PASS | 0 findings |
| 3 | after the window the rule finds the notebook and only the notebook | PASS | found [('team-b', 'notebook-dwxv8')], peak 1% over 120s (threshold 5%) |
| 4 | flag: the notebook pod is annotated, and still running | PASS | gpu-platform/idle-since=2026-11-17T05:43:53Z |
| 5 | reclaim: the notebook's GPU is back in the pool | PASS | team B GPUs in use 1 -> 0; deactivated workload job-notebook-e291e |
| 6 | reclaim is reversible: the Job still exists, suspended, not deleted or failed | PASS |  |
| 7 | the busy job was not touched | PASS |  |
| 8 | both actions are in the log | PASS |  |
| 9 | cost view: team B's GPU time is almost all idle, team A's is mostly used | PASS | team A used 82%, team B used 0% |

## Cost view output (illustration only, example prices, 2 minutes of data)

| Team | GPU | Allocated GPU-h | Used GPU-h | Used % | Idle GPU-h | Idle cost (USD) |
|---|---|---|---|---|---|---|
| team-a | NVIDIA-A100-SXM4-80GB | 0.078 | 0.063 | 82% | 0.014 | 0.0287 |
| team-b | NVIDIA-A100-SXM4-80GB | 0.039 | 0.000 | 0% | 0.039 | 0.0775 |

## Action log

```json
{"time": "2026-11-17T05:43:53+00:00", "action": "flag", "outcome": "flagged", "namespace": "team-b", "pod": "notebook-dwxv8", "gpus": 1, "model": "NVIDIA-A100-SXM4-80GB", "peak_util_percent": 1.0, "window_seconds": 120, "threshold_percent": 5.0}
{"time": "2026-11-17T05:43:55+00:00", "action": "reclaim", "outcome": "deactivated workload job-notebook-e291e", "namespace": "team-b", "pod": "notebook-dwxv8", "gpus": 1, "model": "NVIDIA-A100-SXM4-80GB", "peak_util_percent": 1.0, "window_seconds": 120, "threshold_percent": 5.0}
```
