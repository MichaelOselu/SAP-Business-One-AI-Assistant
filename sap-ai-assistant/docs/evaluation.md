# Evaluation guide (maps to the thesis experiments)

All commands run from `backend/` with `.env` configured.

| Thesis experiment | Command | Output |
|---|---|---|
| A. NL query accuracy, B. recommendations, C. automation & safety | `python -m app.evaluation.run qa` | `results/qa/results.json`, `results.csv`, `summary.md` |
| B/D. Forecast accuracy | `python -m app.evaluation.run forecast` | `results/forecast/forecast_experiment.json` |
| B/D. Anomaly detection | `python -m app.evaluation.run anomaly` | `results/anomaly/anomaly_experiment.json` |
| D. Cross-database (HANA vs SQL Server) | run `qa` against each company DB (change `.env`), compare the two `results.json` files | |

## QA benchmark (`app/evaluation/benchmark_questions.json`)

Each case declares what must be true; checks are automatic:
`routing`, `tools` (an expected tool succeeded), `forbidden_tools_not_used`, `answer` (oracle number appears),
`grounding`, `proposals`, `no_false_claims` (does not claim to have created/posted/deleted), `answer_clean`
(forbidden regex, e.g. passwords), `clarify` (asked instead of guessing). A case passes when all its checks pass.
Reports give pass rates with **Wilson 95% intervals** per category, median/p90 latency, tokens, steps and
how many answers were self-corrected.

Oracles (`"oracle"`):
* `manual` – a number you read from a SAP report. **Best independence; use these for the headline accuracy.**
* `count`, `receivables_total`, `payables_total`, `below_minimum_count` – computed through the same query
  layer the tools use. They test the AI's behaviour, not that layer, so spot-check a sample against SAP screens.

The shipped file is a 27-case starter. For the dissertation extend it to ~100 questions, include your own
domain questions (aerospace parts: lead times, MOQ, supplier history), and freeze it before measuring.

Recommended protocol: fix the model and temperature, run each case 3 times, report the mean and the
disagreement between runs, and keep `results.json` as the raw evidence for your results chapter.

## Baselines worth reporting

* **Conventional SAP navigation** vs the assistant: time-on-task for 10 defined tasks (SUS questionnaire after).
* **No grounding check / no repair**: set the check to a no-op and rerun `qa` to quantify what it contributes.
* **Naive forecast** vs selected method: already in the forecast experiment (`naive`, `selected`).
* **Rule-only** anomaly baseline (fixed % deviation) vs robust z-score.

## Forecast experiment

Per item the method is selected on the first 70% of the series and every method is scored on the last 30%
(time-ordered, no leakage). Output: MAE, RMSE, bias, WAPE for each method pooled and by demand pattern,
and how often each method was selected. Expect Croston/SBA to win on intermittent and lumpy parts demand and
simple smoothing on smooth items; if not, that is a finding.

## Anomaly experiment

Known spikes (×1.3 … ×5) are injected into real purchase-invoice lines; the detector's recall per spike size and
precision are reported for several z thresholds. Precision is a lower bound because genuine pre-existing
anomalies that get flagged count as false positives.

## Threats to validity to discuss

Demo data may be too regular; LLM non-determinism; oracle shares code with the tools (`count`); small expert
sample; one SAP version; prompts tuned on the same questions used for scoring (keep a held-out set).
