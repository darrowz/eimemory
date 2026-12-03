"""Official nightly restores exact-capability readiness before code evolution."""

from pathlib import Path


SOURCE = Path(__file__).resolve().parents[1] / "eimemory" / "scheduler" / "jobs.py"


def test_official_nightly_runs_capability_incubation_before_code_evolution() -> None:
    text = SOURCE.read_text(encoding="utf-8")
    incubation = text.index('_nightly_step(\n            step_reports, "capability_incubation"')
    evolution = text.index('_nightly_step(\n            step_reports, "code_evolution"')
    assert incubation < evolution
