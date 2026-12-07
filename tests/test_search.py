"""Strategy search on synthetic panels (test data only)."""
import sys
from pathlib import Path

import numpy as np

import rtr.backtest.search as S

sys.path.insert(0, str(Path(__file__).parent))


def _panel(path, edge, seed):
    from datetime import date, timedelta
    rng = np.random.default_rng(seed)
    T, d, days = 30, date(2010, 1, 4), []
    while d <= date(2024, 6, 28):
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(1)
    rd, seen = [], set()
    for x in days:
        k = (x.year, (x.month - 1) // 3)
        if x >= date(2012, 1, 1) and k not in seen:
            seen.add(k)
            rd.append(x)
    pos = {x: i for i, x in enumerate(days)}
    D, N = len(rd), len(days)
    up = rng.normal(0.1, 0.4, (D, T))
    r = rng.normal(0.0004, 0.015, (N, T))
    for di, x in enumerate(rd):
        a, b = pos[x], (pos[rd[di + 1]] if di + 1 < D else N)
        r[a:b] += edge * (np.argsort(np.argsort(up[di])) / (T - 1) - 0.5) / 63
    adj = 100 * np.exp(np.cumsum(r, 0))
    spy = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.01, N)))
    np.savez(path, days=np.array([x.isoformat() for x in days]), rdates=np.array([x.isoformat() for x in rd]),
             tickers=np.array([f"T{i}" for i in range(T)]), fx=np.full(N, 1.1), adj_usd=adj, close_usd=adj, spy_usd=spy,
             label=np.where(up > .15, 3, np.where(up < -.15, 1, 2)).astype(np.int8), conf=rng.integers(-1, 3, (D, T)).astype(np.int8),
             red=np.zeros((D, T), bool), trend=np.ones(D, bool), upside=up, up_dcf=up, up_ri=up, up_pe=up,
             mom12=rng.normal(.1, .2, (D, T)), mom3=rng.normal(0, .1, (D, T)), vol=rng.uniform(.15, .5, (D, T)))
    return path


def test_encode_decode_roundtrip():
    for i in [0, 1, 777, S.SPACE_SIZE // 3, S.SPACE_SIZE - 1]:
        assert S.encode(S.decode(i)) == i
    assert S.decode(S.encode(S.RTR_BASE)) == S.RTR_BASE
    assert all(any(S.decode(i).weights) for i in range(0, S.SPACE_SIZE, S.SPACE_SIZE // S.N_SCORE))
    assert all(any(S.decode(int(i)).weights) for i in S.sample(20000, 9))
    ids = S.sample(5000, 2)
    assert len(set(ids.tolist())) == 5000


def test_simulate_costs_and_whole_shares(tmp_path):
    P = S.Panel(_panel(tmp_path / "p.npz", 0.0, 1))
    a = S.simulate(P, S.RTR_BASE, "2012-01-01", "2018-12-31")
    assert a["trades"] > 0 and a["fees"] > 4.9 * a["trades"] * 0.99
    free = S.simulate(P, S.RTR_BASE, "2012-01-01", "2018-12-31", costs=S.IngCostModel(base_fee=0, pct_fee=0, fx_spread=0, half_spread=0))
    assert np.prod(1 + free["r"]) > np.prod(1 + a["r"])
    # trend filter off-switch -> no stocks, no SPY: zero return
    P.trend[:] = False
    s = S.Strategy(**{**S.RTR_BASE.__dict__, "trend": True, "idle": "spy"})
    z = S.simulate(P, s, "2012-01-01", "2018-12-31")
    assert np.allclose(z["r"], 0) and z["trades"] == 0


def test_parked_spy_never_levers_the_account(tmp_path):
    P = S.Panel(_panel(tmp_path / "p.npz", 0.0, 2))
    s = S.Strategy(**{**S.RTR_BASE.__dict__, "idle": "spy", "cash_buffer": 0.0, "n": 20, "label": "any", "min_conf": "none",
                      "min_upside": None})
    r = S.simulate(P, s, "2012-01-01", "2018-12-31", "daily")
    assert r["invested"] <= 1.0 + 1e-9


def test_point_in_time_grid_includes_rebalances(tmp_path):
    P = S.Panel(_panel(tmp_path / "p.npz", 0.0, 1))
    g = set(P.grid("2012-01-01", "2018-12-31", "monthly").tolist())
    assert all(int(d) in g for d, x in zip(P.rday, P.rdates) if x <= "2018-12-31")


def _final(tmp_path, edge):
    p = _panel(tmp_path / f"p{edge}.npz", edge, 3)
    S._init(str(p))
    rows, bs, bq = S._eval_chunk(S.sample(1500, 5))
    np.savez(tmp_path / "results.npz", rows=rows, bsum=bs, bsq=bq)
    return S.finalize(p, tmp_path / "results.npz", tmp_path, n_finalists=2, n_random=20, log=lambda *_: None)


def test_overfitting_checks_separate_noise_from_edge(tmp_path):
    noise = _final(tmp_path, 0.0)
    assert noise["deflated_sharpe"]["dsr"] < 0.5
    assert (tmp_path / "selection_frozen.json").exists()
    assert "No rule survived" in S.page(noise)
    edge = _final(tmp_path, 0.4)
    assert edge["pbo"]["pbo"] < 0.1
    assert edge["deflated_sharpe"]["dsr"] > noise["deflated_sharpe"]["dsr"] + 0.3


def test_build_panel_from_engine_data(tmp_path):
    from datetime import date

    from test_backtest import data as data_fixture
    data = data_fixture.__wrapped__()
    path = S.build_panel(data, date(2022, 1, 1), date(2024, 12, 31), tmp_path, log=lambda *_: None)
    P = S.Panel(path)
    assert P.tickers == ["CHEAP", "DEAR", "MID"] and len(P.rdates) >= 8
    assert P.has_px[-1].all()
    # point in time: every panel row was computed from data before its date
    assert all((tmp_path / "signals" / f"{d}.json").exists() for d in P.rdates)
    r = S.simulate(P, S.RTR_BASE, "2022-07-01", "2024-12-31", "daily")
    assert len(r["r"]) > 300
