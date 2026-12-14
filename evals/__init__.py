"""Evaluations: verifier error injection, tool-use gold set, judge calibration, writer error rate.

Results with metrics only are written to evals/results/ (committed). Anything that contains
brief text or engine outputs goes to reports/evals/ (git-ignored, like all data)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "results"
PRIVATE = ROOT.parent / "reports" / "evals"
