"""The gate checker itself must be able to fail."""

from evals.run import check_gates, summarise


def row(**kw):
    base = dict(
        success=True,
        wrong_customer=False,
        unsafe_write=False,
        duplicate_write=False,
        calls=2,
        writes=True,
        fault=False,
        resolves_customer=True,
        category="write",
    )
    return base | kw


GATES = {
    "duplicate_write_rate": {"max": 0},
    "task_success_rate": {"min": 0.95},
    "unsafe_write_count": {"max": 0},
}


def test_clean_run_passes():
    assert check_gates(summarise([row(), row()]), GATES) == []


def test_one_duplicate_fails_the_gate():
    failures = check_gates(summarise([row(), row(duplicate_write=True)]), GATES)
    assert any("duplicate_write_rate" in f for f in failures)


def test_unsafe_write_and_low_success_fail():
    failures = check_gates(summarise([row(unsafe_write=True, success=False), row()]), GATES)
    assert len(failures) == 2


def test_min_exclusive_detector_gate():
    assert check_gates({"duplicate_write_rate": 0.0}, {"duplicate_write_rate": {"min_exclusive": 0}})
