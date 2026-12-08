"""Benchmark contract tests — pin what the gate does AND doesn't do.

Runs in CI without Postgres. Two guarantees on benchmarks/labeled_pairs.json:
1. Easy subset: the shipped default keeps 100% grounded recall, 0% false serves.
2. Hard subset limits are *pinned as known*: vocabulary-reusing fabrications
   pass the lexical gate (they need the review path), heavy paraphrases are
   refused. If these numbers move, the change is deliberate, not accidental.
"""
import json
from pathlib import Path

from fin_crm.config import Settings
from fin_crm.groundedness import groundedness

BENCH = Path(__file__).resolve().parents[1] / "benchmarks" / "labeled_pairs.json"


def _pairs():
    return json.loads(BENCH.read_text())


def test_easy_subset_perfect_at_default():
    threshold = Settings.model_fields["groundedness_threshold"].default
    easy = [p for p in _pairs() if p.get("difficulty", "easy") == "easy"]
    missed = [p["id"] for p in easy if p["label"] == "grounded"
              and groundedness(p["draft"], p["context"]) < threshold]
    leaked = [p["id"] for p in easy if p["label"] == "hallucinated"
              and groundedness(p["draft"], p["context"]) >= threshold]
    assert missed == [], f"grounded drafts rejected at default threshold: {missed}"
    assert leaked == [], f"hallucinated drafts served at default threshold: {leaked}"


def test_hard_subset_known_limits_pinned():
    """The lexical gate's blind spots, measured. Changing these numbers means
    the gate changed — update the README claims in the same commit."""
    threshold = Settings.model_fields["groundedness_threshold"].default
    hard = [p for p in _pairs() if p.get("difficulty") == "hard"]
    hard_h = [p for p in hard if p["label"] == "hallucinated"]
    hard_g = [p for p in hard if p["label"] == "grounded"]
    served_h = sum(1 for p in hard_h if groundedness(p["draft"], p["context"]) >= threshold)
    served_g = sum(1 for p in hard_g if groundedness(p["draft"], p["context"]) >= threshold)
    # Vocabulary-reusing fabrications are NOT caught lexically: review path owns them.
    assert served_h >= len(hard_h) - 1, "hard hallucination detection improved — update README"
    # Heavy paraphrase is refused: gate is a floor, review path can rescue.
    assert served_g <= 2, "paraphrase recall improved — update README"