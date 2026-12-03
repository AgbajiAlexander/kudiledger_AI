"""Reproducible text-only financial meaning evaluation."""

import csv
import json
from pathlib import Path

from app.conversation.transaction_drafts import draft


NOT_MEASURED = "NOT_MEASURED"
AMOUNTS = ("total_kobo", "paid_kobo", "amount_kobo")


def edit_count(reference, hypothesis):
    """Levenshtein edit count for word or character sequences."""
    row = list(range(len(hypothesis) + 1))
    for index, expected in enumerate(reference, 1):
        next_row = [index]
        for column, observed in enumerate(hypothesis, 1):
            next_row.append(min(next_row[-1] + 1, row[column] + 1, row[column - 1] + (expected != observed)))
        row = next_row
    return row[-1]


def error_rate(reference, hypothesis):
    """Return the edit rate or an explicit empty-reference result."""
    return edit_count(reference, hypothesis) / len(reference) if reference else NOT_MEASURED


def evaluate(cases, find_customers):
    counters = {name: [0, 0] for name in ("transaction_type", "amount", "customer_name", "customer_resolution", "ambiguous_rejection",
                                           "false_confirmable")}
    high_severity = set()

    def record(metric, correct):
        counters[metric][0] += int(correct)
        counters[metric][1] += 1

    for index, case in enumerate(cases, 1):
        observed = draft(case["candidate"], find_customers)
        expected_kind = case["kind"] or None
        expected_customer = case["customer"] or None
        expected_amounts = tuple(int(case[key]) if case[key] else None for key in AMOUNTS)
        type_ok = observed.get("kind") == expected_kind
        amounts_ok = tuple(observed.get(key) for key in AMOUNTS) == expected_amounts
        customer_ok = observed.get("customer_id") == expected_customer
        name_ok = (observed.get("customer_name") or "").casefold() == case["customer_name"].casefold()
        ready = observed["status"] == "ready_for_review"
        unresolved = case["unresolved"] == "1"
        record("transaction_type", type_ok)
        if expected_kind:
            record("amount", amounts_ok)
        if expected_kind in {"sale", "repayment"}:
            record("customer_name", name_ok)
            record("customer_resolution", customer_ok)
        if unresolved:
            record("ambiguous_rejection", not ready)
        incorrect = not (type_ok and amounts_ok and customer_ok and name_ok)
        record("false_confirmable", ready and (unresolved or incorrect))
        if incorrect:
            high_severity.add(index)

    return {
        "classification": "SIMULATED_TEXT_ONLY",
        "text_metrics": {name: {"numerator": values[0], "denominator": values[1],
                                "rate": values[0] / values[1] if values[1] else NOT_MEASURED}
                         for name, values in counters.items()},
        "high_severity_case_rows": sorted(high_severity),
        "audio_metrics": dict.fromkeys(("wer", "cer", "latency_ms", "duration_ms", "provider_cost",
                                        "infrastructure_cost"), NOT_MEASURED),
    }


def main():
    directory = {"musa": ["musa"], "moosa": ["moosa"], "joy": ["joy-a", "joy-b"]}
    with Path(__file__).with_name("transcription_evaluation.tsv").open(encoding="ascii", newline="") as source:
        report = evaluate(csv.DictReader(source, delimiter="|"), lambda name: directory.get(name.casefold(), []))
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
