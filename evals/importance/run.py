"""Score the labelled importance set with the offline keyword baseline.

    python -m evals.importance.run
"""

from __future__ import annotations

import json
from pathlib import Path

from evals.importance.baseline import keyword_important

CASES_PATH = Path(__file__).with_name("cases.json")


def load_cases(path: Path = CASES_PATH) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list) or not payload:
        raise ValueError("importance cases must be a non-empty list")
    return payload


def score(cases: list[dict] | None = None) -> dict:
    rows = cases if cases is not None else load_cases()
    tp = fp = tn = fn = 0
    mistakes: list[str] = []
    for case in rows:
        predicted = keyword_important(str(case.get("subject") or ""), str(case.get("body") or ""))
        gold = bool(case.get("important"))
        if predicted and gold:
            tp += 1
        elif predicted and not gold:
            fp += 1
            mistakes.append(str(case.get("id")))
        elif not predicted and gold:
            fn += 1
            mistakes.append(str(case.get("id")))
        else:
            tn += 1
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {
        "cases": len(rows),
        "true_positive": tp,
        "false_positive": fp,
        "true_negative": tn,
        "false_negative": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "mistakes": mistakes,
        "classifier": "keyword-baseline",
    }


def main() -> None:
    print(json.dumps(score(), indent=2))


if __name__ == "__main__":
    main()
