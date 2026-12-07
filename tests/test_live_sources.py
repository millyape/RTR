"""Live checks against real free sources. Skipped by default; run with `pytest -m network`
on a machine with internet access and RTR_SEC_USER_AGENT set."""
import os
from datetime import date

import pytest

from rtr.app import Rtr

pytestmark = pytest.mark.network


@pytest.fixture(scope="module")
def r(tmp_path_factory):
    if not os.environ.get("RTR_SEC_USER_AGENT"):
        pytest.skip("RTR_SEC_USER_AGENT not set")
    os.environ["RTR_HOME"] = str(tmp_path_factory.mktemp("live"))
    return Rtr()


def test_sec_live_apple(r):
    assert r.sync_universe() > 5000
    meta = r.sync_company("AAPL")
    assert meta["cik"] == 320193 and meta["new_facts"] > 1000
    res = r.analyze("AAPL", write=False)
    assert res["statements"].height >= 10
    assert res["statements"]["revenue"][-1] > 3e11


def test_fred_ecb_live(r):
    out = r.sync_macro()
    assert out["DGS10"] > 1000 and out["EUR/USD"] > 1000
    v, d = r.latest_macro("DGS10", date.today())
    assert 0 < v < 15 and (date.today() - d).days < 10
