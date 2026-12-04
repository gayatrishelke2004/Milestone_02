# Experiment results (2026-12-04)

Baseline: {'prompt_version': 3, 'temperature': 0.1, 'top_k': 4}

| Exp | Config | Accuracy | Hit rate | Format | Consistency | Unsupported | Avg tokens | Avg latency ms |
|---|---|---|---|---|---|---|---|---|
| GUARD | baseline | 1.0 | None | 0.0 |  |  | 0 | 0 |
| E1 | v1 plain | 0.786 | 0.833 | 0.0 |  |  | 677.6 | 1459 |
| E1 | v2 structured | 0.857 | 0.833 | 0.923 |  |  | 910.5 | 1473 |
| E1 | v3 structured+few-shot | 0.857 | 0.833 | 0.923 |  |  | 1221.5 | 1702 |
| E2 | reasoning_effort=none | 1.0 | 1.0 | 1.0 | 0.533 |  | 1800 | 1561 |
| E2 | reasoning_effort=low | 1.0 | 1.0 | 1.0 | 0.367 |  | 1810.7 | 1639 |
| E2 | reasoning_effort=medium | 1.0 | 1.0 | 1.0 | 0.233 |  | 1842.5 | 4949 |
| E2 | reasoning_effort=high | 1.0 | 1.0 | 1.0 | 0.2 |  | 1883.4 | 2303 |
| E3 | chunk=300 overlap=45 | 0.786 | 0.917 | 0.923 |  |  | 1243 | 1791 |
| E3 | chunk=600 overlap=90 | 0.857 | 0.833 | 0.923 |  |  | 1227.6 | 1578 |
| E3 | chunk=1000 overlap=150 | 0.786 | 0.833 | 0.923 |  |  | 1221.4 | 1360 |
| E4 | top_k=2 | 0.786 | 0.833 | 0.923 |  |  | 1091.2 | 1374 |
| E4 | top_k=4 | 0.786 | 0.833 | 0.923 |  |  | 1219.4 | 1976 |
| E4 | top_k=8 | 0.786 | 0.833 | 0.923 |  |  | 1241.2 | 1415 |
| E5 | rag | 0.857 | 0.833 | 0.923 |  | 0 | 1224.6 | 1350 |
| E5 | model_only | 0.0 | 0.0 | 0.0 |  | 7 | 268.1 | 2896 |
