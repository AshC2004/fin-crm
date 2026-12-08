"""Measure the serve-time groundedness gate on labeled drafts.

Every number in the README gate section comes from this script:
    python benchmarks/run_gate_benchmark.py
Deterministic, offline, no LLM. Reports confusion matrix + threshold sweep
so the chosen default (0.35) is defensible, not vibes.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fin_crm.groundedness import groundedness

HERE = Path(__file__).parent
THRESHOLD = 0.4  # keep in sync with Settings.groundedness_threshold default


def main() -> None:
    pairs = json.loads((HERE / "labeled_pairs.json").read_text())
    scored = [(p, groundedness(p["draft"], p["context"])) for p in pairs]

    tp = sum(1 for p, s in scored if p["label"] == "grounded" and s >= THRESHOLD)
    fn = sum(1 for p, s in scored if p["label"] == "grounded" and s < THRESHOLD)
    tn = sum(1 for p, s in scored if p["label"] == "hallucinated" and s < THRESHOLD)
    fp = sum(1 for p, s in scored if p["label"] == "hallucinated" and s >= THRESHOLD)

    grounded = [s for p, s in scored if p["label"] == "grounded"]
    halluc = [s for p, s in scored if p["label"] == "hallucinated"]

    def subset_stats(subset: list) -> dict:
        g = [s for p, s in subset if p["label"] == "grounded"]
        h = [s for p, s in subset if p["label"] == "hallucinated"]
        return {
            "pairs": len(subset),
            "recall_grounded": round(sum(1 for s in g if s >= THRESHOLD) / len(g), 4) if g else None,
            "false_serve_rate": round(sum(1 for s in h if s >= THRESHOLD) / len(h), 4) if h else None,
        }


    result = {
        "pairs": len(pairs),
        "threshold": THRESHOLD,
        "by_difficulty": {
            diff: subset_stats([(p, s) for p, s in scored if p.get("difficulty", "easy") == diff])
            for diff in ("easy", "hard")
        },
        "confusion": {"tp": tp, "fn": fn, "tn": tn, "fp": fp},
        "recall_grounded": round(tp / (tp + fn), 4),
        "false_serve_rate": round(fp / (fp + tn), 4),
        "score_ranges": {
            "grounded": [round(min(grounded), 4), round(max(grounded), 4)],
            "hallucinated": [round(min(halluc), 4), round(max(halluc), 4)],
        },
        "sweep": [
            {
                "threshold": t / 100,
                "recall_grounded": round(
                    sum(1 for p, s in scored if p["label"] == "grounded" and s >= t / 100) / len(grounded), 4
                ),
                "false_serve_rate": round(
                    sum(1 for p, s in scored if p["label"] == "hallucinated" and s >= t / 100) / len(halluc), 4
                ),
            }
            for t in range(20, 71, 5)
        ],
        "failures": [
            {"id": p["id"], "label": p["label"], "difficulty": p.get("difficulty", "easy"), "score": round(s, 4)}
            for p, s in scored
            if (p["label"] == "grounded" and s < THRESHOLD) or (p["label"] == "hallucinated" and s >= THRESHOLD)
        ],
    }
    (HERE / "gate_results.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in ("pairs", "threshold", "by_difficulty", "confusion", "recall_grounded", "false_serve_rate")}, indent=2))
    print("failures:", result["failures"])


if __name__ == "__main__":
    main()