from rtr.research.verdict import verdict


def _res(dq="ok", fo="green", issues=()):
    return {"status": "ok", "as_of": "2026-12-07", "data_quality": {"status": dq, "issues": list(issues)},
            "forensics": {"status": fo}}


def _fv(fair, price, lo=None, hi=None):
    return {"fair": fair, "low": lo or fair * 0.9, "high": hi or fair * 1.1, "price": price,
            "methods": {"a": fair * 0.9, "b": fair, "c": fair * 1.1}}


def test_bands():
    assert verdict(_res(), _fv(100, 80))["label"] == "UNDERVALUED"
    assert verdict(_res(), _fv(100, 110))["label"] == "FAIR"
    assert verdict(_res(), _fv(100, 120))["label"] == "OVERVALUED"
    assert verdict(_res(), _fv(100, 90))["confidence"] == "HIGH"


def test_confidence_and_blocking():
    assert verdict(_res(fo="red"), _fv(100, 80))["confidence"] == "LOW"
    assert verdict(_res(), _fv(100, 80, lo=40, hi=200))["confidence"] == "LOW"
    recent = [{"severity": "error", "check": "x", "detail": "identity", "period_end": "2025-12-31"}]
    assert verdict(_res(dq="error", issues=recent), _fv(100, 80))["label"] == "NO VERDICT"
    old = [{"severity": "error", "check": "x", "detail": "identity", "period_end": "2014-12-31"}]
    assert verdict(_res(dq="error", issues=old), _fv(100, 80))["label"] == "UNDERVALUED"
    assert verdict({"status": "insufficient_data", "as_of": "2026-12-07", "data_quality": {"issues": []}}, {"fair": None})["label"] == "NO VERDICT"
