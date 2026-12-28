# Importance classifier measurement

The production watcher uses `classify_email_importance` in
`server/services/gmail/importance_classifier.py`. That path calls a model, so the
offline suite does not publish live precision or recall.

This page records an offline baseline instead:

- labelled set: `evals/importance/cases.json` (12 invented emails, both classes)
- scorer: `python -m evals.importance.run`
- classifier: keyword baseline in `evals/importance/baseline.py`

## Offline keyword baseline

| Cases | Precision | Recall | TP | FP | TN | FN |
|---:|---:|---:|---:|---:|---:|---:|
| 12 | 1.00 | 0.83 | 5 | 0 | 6 | 1 |

The miss is `lunch-reply`: a waited-on lunch confirmation with no urgency keywords.
Owned-thread replies now bypass the model entirely; see the polling watcher.

These numbers are for the keyword baseline only. They are not live-model results.
