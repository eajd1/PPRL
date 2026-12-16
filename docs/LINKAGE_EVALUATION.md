# Synthetic linkage evaluation

The v7 linkage scheme was evaluated using 182 records from the three supplied
synthetic hospital datasets and 11,025 cross-hospital pairs. Three secured
adapter instances cleaned and tokenised the records and submitted them to an
isolated registry-mode broker. For this evaluation, unresolved consolidation
ties were explicitly left blank: 33, 46 and 44 fields at hospitals 1, 2 and 3.

| Measure | Result |
| --- | ---: |
| Precision | 1.000 |
| Recall | 0.980392 |
| F1 | 0.990099 |
| True positives | 100 |
| False positives | 0 |
| False negatives | 2 |
| True negatives | 10,923 |
| Records pending review | 2 |

The broker uses a match threshold of 10 and review threshold of 6. The
evaluation checks generated local-to-ground-truth mappings and reads broker
membership data in a read-only transaction. The report and pair-level results
are available in the ignored local `.test-artifacts/final-audit-evaluation/backend/runtime/evaluation/`
directory from the final synthetic audit. Retain evaluation results according
to local policy: record IDs and linkage metadata are sensitive, including in
synthetic tests.

The evaluation's blank tie decisions are not a clinical policy. Synthetic
results do not establish performance on real populations or suitability for
clinical use. See [linkage rules](LINKAGE_RULES.md) for scoring details and
`backend/scripts/evaluate_demo.py` for the evaluation procedure.
