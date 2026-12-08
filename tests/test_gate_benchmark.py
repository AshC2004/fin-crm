"""Benchmark regression gate: fails if the default threshold regresses on labeled pairs.

Runs in CI without Postgres. Guards the measured claim: 100% grounded recall,
0% false-serve rate on benchmarks/labeled_pairs.json at the shipped default.
"""
import json
from pathlib import Path

from fin_crm.config import Settings
from fin_crm.groundedness import groundedness

BENCH = Path(__file__).resolve().parents[1] / "benchmarks" / "labeled_pairs.json"


def test_default_threshold_holds_measured_performance():
    threshold = Settings.model_fields["groundedness_threshold"].default
    pairs = json.loads(BENCH.read_text())
    grounded = [p for p in pairs if p["label"] == "grounded"]
    halluc = [p for p in pairs if p["label"] == "hallucinated"]

    missed = [p["id"] for p in grounded if groundedness(p["draft"], p["context"]) < threshold]
    leaked = [p["id"] for p in halluc if groundedness(p["draft"], p["context"]) >= threshold]
    assert missed == [], f"grounded drafts rejected at default threshold: {missed}"
    assert leaked == [], f"hallucinated drafts served at default threshold: {leaked}"