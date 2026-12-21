| Arm | N | Correct (95% CI) | Numbers | Sources | Timestamps | Correct abstentions | p50 TTFUA | p95 TTFUA | Total cost | Cost per correct | Calls/answer | Served by capable |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Baseline (gemini-4-hydrogen always) | 240 | 99.6% (98–100%) | 99.6% | 100.0% | 100.0% | 50/50 | 5.10 s | 12.88 s | US$ 2.9654 | US$ 0.0124 | 1.03 | 100.0% |
| Simple escalation rule | 240 | 99.2% (97–100%) | 99.6% | 100.0% | 99.6% | 50/50 | 1.41 s | 6.40 s | US$ 0.8222 | US$ 0.0035 | 1.10 | 20.4% |
| Switchyard Stage v0.4.0 (no judge) | 240 | 99.2% (97–100%) | 99.6% | 100.0% | 99.6% | 50/50 | 1.36 s | 3.37 s | US$ 0.4794 | US$ 0.0020 | 1.10 | 2.1% |

Paired (same case, same repeat; CIs are a cluster bootstrap over cases):

- stage vs rule: 240 pairs over 48 cases; both correct 236, only stage 2, only rule 2, neither 0; exact McNemar p=1.000; Δaccuracy 95% CI [-1.3, +1.3] pp; Δcost/correct 95% CI [-0.0024, -0.0006] US$
- stage vs baseline: 240 pairs over 48 cases; both correct 237, only stage 1, only baseline 2, neither 0; exact McNemar p=1.000; Δaccuracy 95% CI [-1.7, +0.8] pp; Δcost/correct 95% CI [-0.0124, -0.0088] US$
- rule vs baseline: 240 pairs over 48 cases; both correct 237, only rule 1, only baseline 2, neither 0; exact McNemar p=1.000; Δaccuracy 95% CI [-1.7, +0.8] pp; Δcost/correct 95% CI [-0.0112, -0.0071] US$

Correct by family:

| Family | baseline | rule | stage |
|---|---|---|---|
| followup | 15/15 | 15/15 | 15/15 |
| harder | 35/35 | 34/35 | 33/35 |
| injury | 20/20 | 20/20 | 20/20 |
| market_first_look | 49/50 | 49/50 | 50/50 |
| missing_evidence | 20/20 | 20/20 | 20/20 |
| score | 25/25 | 25/25 | 25/25 |
| tool_failure | 25/25 | 25/25 | 25/25 |
| what_changed | 50/50 | 50/50 | 50/50 |

Stage decisions by source: {'fall_open': 259, 'override': 5}; decision p50 1493 µs, p95 2488 µs (decode + run_stream, in-process).
