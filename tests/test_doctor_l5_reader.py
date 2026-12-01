from __future__ import annotations

from eimemory.cli.doctor import WARN, check_l5_readiness


class _Runtime:
    def __init__(self, report):
        self._report = report

    def build_l5_readiness_report(self, **_kwargs):
        return self._report


def test_doctor_reports_l5_v4_gaps_instead_of_legacy_missing_gates() -> None:
    report = check_l5_readiness(
        _Runtime(
            {
                "schema_version": "l5_readiness.v4",
                "reader_mode": "v3",
                "ok": False,
                "status": "incomplete",
                "profile_key": "l5.default",
                "loop_maturity": "experimenting",
                "capability_ready": True,
                "adapter_ready": True,
                "deployment_ready": None,
                "product_l5_complete": False,
                "gaps": ["catalog_not_ready", "terminal_receipt_unbound"],
                "assessment": {"status": "ready"},
            }
        ),
        scope={},
    )

    assert report.status == WARN
    assert "L5 v4 is not ready" in report.details
    assert "catalog_not_ready" in report.details
    assert report.metrics["schema_version"] == "l5_readiness.v4"
    assert report.metrics["gaps"] == ["catalog_not_ready", "terminal_receipt_unbound"]
    assert "live_task_gate" not in report.metrics
    assert report.metrics["product_l5_complete"] is False


def test_doctor_still_parses_legacy_l5_gates_for_v2_reports() -> None:
    report = check_l5_readiness(
        _Runtime(
            {
                "schema_version": "l5_readiness.v2",
                "observed_stage": "",
                "current_stage": "",
                "readiness_score": 0.0,
            }
        ),
        scope={},
    )

    assert report.status == WARN
    assert report.metrics["open_gates"] == [
        "live_task_gate",
        "real_business_gate",
        "production_recall_gate",
        "production_recall_strict_state",
    ]
