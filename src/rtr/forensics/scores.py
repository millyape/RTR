"""Accounting-quality and distress models (spec section 15).

Each model returns its value, components, an applicability verdict and a short reading.
None of them is used alone: `assess` combines them with explicit cash-conversion checks.

References
- Piotroski (2000), "Value Investing: The Use of Historical Financial Statement Information..."
- Beneish (1999), "The Detection of Earnings Manipulation", 8-variable model, threshold -1.78
- Altman (1983/2000) Z''-score for non-manufacturers / general use, zones 1.10 / 2.60
- Sloan (1996) accruals anomaly: balance-sheet-free version (NI - CFO) / avg total assets
"""
from __future__ import annotations

from dataclasses import dataclass, field


def _d(a, b):
    if a is None or b is None or b == 0:
        return None
    return a / b


def is_financial(sic: int | None) -> bool:
    return sic is not None and 6000 <= sic <= 6799


def is_utility(sic: int | None) -> bool:
    return sic is not None and 4900 <= sic <= 4999


@dataclass
class ScoreResult:
    name: str
    value: float | None
    applicable: bool
    reason: str
    components: dict = field(default_factory=dict)
    reading: str = ""


def piotroski(cur: dict, prev: dict, sic: int | None = None) -> ScoreResult:
    need = ["net_income", "cfo", "total_assets", "current_assets", "current_liabilities", "revenue", "gross_profit"]
    missing = [k for k in need if cur.get(k) is None or prev.get(k) is None]
    if is_financial(sic):
        return ScoreResult("piotroski_f", None, False, "not designed for financial firms")
    if missing:
        return ScoreResult("piotroski_f", None, False, f"missing inputs: {missing}")
    roa = _d(cur["net_income"], prev["total_assets"])
    roa_p = _d(prev["net_income"], prev["total_assets"])
    lev = _d(cur.get("long_term_debt") or 0.0, cur["total_assets"])
    lev_p = _d(prev.get("long_term_debt") or 0.0, prev["total_assets"])
    cr, cr_p = _d(cur["current_assets"], cur["current_liabilities"]), _d(prev["current_assets"], prev["current_liabilities"])
    gm, gm_p = _d(cur["gross_profit"], cur["revenue"]), _d(prev["gross_profit"], prev["revenue"])
    at, at_p = _d(cur["revenue"], prev["total_assets"]), _d(prev["revenue"], prev["total_assets"])
    sh, sh_p = cur.get("shares_diluted"), prev.get("shares_diluted")
    c = {
        "roa_positive": int(roa > 0),
        "cfo_positive": int(cur["cfo"] > 0),
        "roa_improving": int(roa > roa_p),
        "accrual_quality": int(cur["cfo"] > cur["net_income"]),
        "leverage_falling": int(lev <= lev_p),
        "liquidity_improving": int((cr or 0) > (cr_p or 0)),
        "no_dilution": int(sh is not None and sh_p is not None and sh <= sh_p),
        "gross_margin_improving": int(gm > gm_p),
        "asset_turnover_improving": int(at > at_p),
    }
    v = sum(c.values())
    reading = "strong (8-9)" if v >= 8 else "weak (0-2)" if v <= 2 else "neutral"
    return ScoreResult("piotroski_f", float(v), True, "ok", c, reading)


def beneish(cur: dict, prev: dict, sic: int | None = None) -> ScoreResult:
    if is_financial(sic):
        return ScoreResult("beneish_m", None, False, "not estimated on financial firms")
    need = ["receivables", "revenue", "gross_profit", "current_assets", "ppe_net", "total_assets",
            "dna", "sga", "net_income", "cfo"]
    missing = [k for k in need if cur.get(k) is None or prev.get(k) is None]
    if missing:
        return ScoreResult("beneish_m", None, False, f"missing inputs: {missing}")
    try:
        dsri = (cur["receivables"] / cur["revenue"]) / (prev["receivables"] / prev["revenue"])
        gmi = (prev["gross_profit"] / prev["revenue"]) / (cur["gross_profit"] / cur["revenue"])
        aqi = (1 - (cur["current_assets"] + cur["ppe_net"]) / cur["total_assets"]) / \
              (1 - (prev["current_assets"] + prev["ppe_net"]) / prev["total_assets"])
        sgi = cur["revenue"] / prev["revenue"]
        depi = (prev["dna"] / (prev["dna"] + prev["ppe_net"])) / (cur["dna"] / (cur["dna"] + cur["ppe_net"]))
        sgai = (cur["sga"] / cur["revenue"]) / (prev["sga"] / prev["revenue"])
        debt = lambda r: (r.get("current_liabilities") or 0) + (r.get("long_term_debt") or 0)  # noqa: E731
        lvgi = (debt(cur) / cur["total_assets"]) / (debt(prev) / prev["total_assets"])
        tata = (cur["net_income"] - cur["cfo"]) / cur["total_assets"]
    except ZeroDivisionError:
        return ScoreResult("beneish_m", None, False, "zero denominator in inputs")
    m = (-4.84 + 0.920 * dsri + 0.528 * gmi + 0.404 * aqi + 0.892 * sgi + 0.115 * depi
         - 0.172 * sgai + 4.679 * tata - 0.327 * lvgi)
    comps = dict(dsri=dsri, gmi=gmi, aqi=aqi, sgi=sgi, depi=depi, sgai=sgai, lvgi=lvgi, tata=tata)
    reading = "elevated manipulation likelihood (> -1.78)" if m > -1.78 else "below -1.78 threshold"
    return ScoreResult("beneish_m", m, True, "ok (model estimated 1982-92 on US manufacturers: indicative only)", comps, reading)


def altman_z2(cur: dict, sic: int | None = None) -> ScoreResult:
    """Z'' = 6.56 X1 + 3.26 X2 + 6.72 X3 + 1.05 X4 (book equity / total liabilities)."""
    if is_financial(sic):
        return ScoreResult("altman_z2", None, False, "not applicable to financial firms")
    need = ["current_assets", "current_liabilities", "total_assets", "retained_earnings", "operating_income", "equity"]
    missing = [k for k in need if cur.get(k) is None]
    tl = cur.get("total_liabilities")
    if tl is None and cur.get("liabilities_and_equity") is not None and cur.get("equity_incl_nci") is not None:
        tl = cur["liabilities_and_equity"] - cur["equity_incl_nci"]
    if tl is None:
        missing.append("total_liabilities")
    if missing:
        return ScoreResult("altman_z2", None, False, f"missing inputs: {missing}")
    ta = cur["total_assets"]
    x1 = (cur["current_assets"] - cur["current_liabilities"]) / ta
    x2 = cur["retained_earnings"] / ta
    x3 = cur["operating_income"] / ta
    x4 = cur["equity"] / tl if tl else 0.0
    z = 6.56 * x1 + 3.26 * x2 + 6.72 * x3 + 1.05 * x4
    zone = "safe (>2.60)" if z > 2.60 else "distress (<1.10)" if z < 1.10 else "grey"
    note = "ok"
    if cur["retained_earnings"] < 0 and cur.get("buybacks"):
        note = "ok; negative retained earnings may reflect buybacks rather than losses: X2 understates health"
    return ScoreResult("altman_z2", z, True, note, dict(x1=x1, x2=x2, x3=x3, x4=x4), zone)


def sloan_accruals(cur: dict, prev: dict) -> ScoreResult:
    if any(v is None for v in (cur.get("net_income"), cur.get("cfo"), cur.get("total_assets"), prev.get("total_assets"))):
        return ScoreResult("sloan_accruals", None, False, "missing inputs")
    a = (cur["net_income"] - cur["cfo"]) / ((cur["total_assets"] + prev["total_assets"]) / 2)
    reading = "high accruals (>10% of assets)" if a > 0.10 else "low/negative accruals" if a < 0 else "moderate"
    return ScoreResult("sloan_accruals", a, True, "ok", {}, reading)


def assess(statements: list[dict], sic: int | None = None) -> dict:
    """Combine models + rule checks over the last two-to-five fiscal years."""
    if len(statements) < 2:
        return {"status": "insufficient_data", "scores": [], "flags": ["fewer than 2 annual periods"]}
    cur, prev = statements[-1], statements[-2]
    scores = [piotroski(cur, prev, sic), beneish(cur, prev, sic), altman_z2(cur, sic), sloan_accruals(cur, prev)]
    flags = []
    hist = statements[-5:]
    conv = [(_d((r.get("cfo") or 0) - (r.get("capex") or 0), r.get("net_income")))
            for r in hist if (r.get("net_income") or 0) > 0 and r.get("cfo") is not None]
    if conv and sum(conv) / len(conv) < 0.6:
        flags.append(f"weak cash conversion: avg FCF/NI {sum(conv)/len(conv):.2f} over {len(conv)}y")
    if cur.get("receivables") and prev.get("receivables") and cur.get("revenue") and prev.get("revenue"):
        rg, sg = cur["receivables"] / prev["receivables"] - 1, cur["revenue"] / prev["revenue"] - 1
        if rg - sg > 0.15:
            flags.append(f"receivables growing {rg:.0%} vs revenue {sg:.0%}")
    if cur.get("inventory") and prev.get("inventory") and cur.get("revenue") and prev.get("revenue"):
        ig, sg = cur["inventory"] / prev["inventory"] - 1, cur["revenue"] / prev["revenue"] - 1
        if ig - sg > 0.20:
            flags.append(f"inventory growing {ig:.0%} vs revenue {sg:.0%}")
    if cur.get("sbc") and cur.get("revenue") and cur["sbc"] / cur["revenue"] > 0.10:
        flags.append(f"stock-based compensation {cur['sbc']/cur['revenue']:.0%} of revenue")
    if cur.get("shares_diluted") and len(hist) >= 3 and hist[0].get("shares_diluted"):
        dil = cur["shares_diluted"] / hist[0]["shares_diluted"] - 1
        if dil > 0.03 * (len(hist) - 1):
            flags.append(f"share count up {dil:.0%} over {len(hist)-1}y")
    ebit, ie = cur.get("operating_income"), cur.get("interest_expense")
    if ebit is not None and ie and ebit / ie < 3:
        flags.append(f"interest coverage {ebit/ie:.1f}x below 3x")
    negatives = sum(1 for s in scores if s.applicable and (
        (s.name == "piotroski_f" and s.value <= 3) or (s.name == "beneish_m" and s.value > -1.78)
        or (s.name == "altman_z2" and s.value < 1.10) or (s.name == "sloan_accruals" and s.value > 0.10)))
    applicable = sum(1 for s in scores if s.applicable)
    status = ("insufficient_data" if applicable < 2 else
              "red" if negatives >= 2 or len(flags) >= 3 else
              "amber" if negatives == 1 or flags else "green")
    return {"status": status, "scores": scores, "flags": flags,
            "note": "Model-based screens: a signal to investigate, not a finding of misstatement."}
