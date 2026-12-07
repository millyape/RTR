"""Reproducible, timestamped company research report (spec section 32), Markdown.

Sections the current build cannot research are listed explicitly as NOT RESEARCHED rather than
filled with narrative.
"""
from __future__ import annotations

from rtr import __version__
from rtr.core.provenance import utcnow

NOT_YET = [
    "Business model", "Industry structure", "Competitive positioning", "Economic moat", "Management quality",
    "Structural growth opportunities", "Supply chain exposure", "Macroeconomic exposure", "Geopolitical exposure",
    "Differentiated investment thesis", "Supporting / contradictory evidence", "Bull / bear case narrative",
    "3-month and 6-month return distributions", "Catalyst calendar", "Portfolio suitability and position size",
]


def _f(x, pct=False, d=2):
    if x is None:
        return "n/a"
    if pct:
        return f"{x*100:.1f}%"
    if abs(x) >= 1e9:
        return f"{x/1e9:,.2f}bn"
    if abs(x) >= 1e6:
        return f"{x/1e6:,.1f}m"
    return f"{x:,.{d}f}"


def _consensus_section(res: dict) -> list[str]:
    c = res.get("consensus")
    L = ["", "## Analyst consensus vs model vs market"]
    if not c:
        return L + ["Analyst consensus: NOT AVAILABLE (no Capital Fluere capture for this ticker; not fabricated)"]
    L += [f"Source: Capital Fluere, browser capture {c['captured_at']} (secondary source). Window {c.get('window') or 'n/a'}.", "",
          "| growth view (revenue, yrs 1-5) | value |", "|---|---:|",
          f"| historical CAGR (SEC) | {_f(c.get('historical_revenue_cagr'), True)} |",
          f"| RTR model base (ESTIMATE) | {_f(c.get('model_growth'), True)} |",
          f"| analyst consensus CAGR | {_f(c.get('revenue_cagr'), True)} |",
          f"| implied by current price (ESTIMATE) | {_f(c.get('implied_growth'), True)} |", ""]
    if c.get("reading"):
        L.append(f"- Reading: {c['reading']} (gap {_f(c['implied_minus_consensus'], True)})")
    if c.get("eps_cagr") is not None:
        L.append(f"- Consensus EPS CAGR: {_f(c['eps_cagr'], True)}")
    if c.get("value_at_consensus_growth") is not None:
        L.append(f"- DCF value at consensus growth, other assumptions unchanged (ESTIMATE): "
                 f"{_f(c['value_at_consensus_growth'])} ({_f(c.get('upside_at_consensus_growth'), True)} vs price)")
    if c.get("mean_target") is not None:
        L.append(f"- 1y price targets: mean {_f(c['mean_target'])} (min {_f(c.get('min_target'))}, max {_f(c.get('max_target'))}, "
                 f"{int(c['n_analysts']) if c.get('n_analysts') else '?'} analysts, {c.get('consensus_label') or 'n/a'}, "
                 f"as of {c.get('ratings_as_of') or 'n/a'}); mean vs price {_f(c.get('target_upside'), True)}")
    return L


def render(res: dict, sources: list[str]) -> str:
    L = []
    t = res.get("ticker") or "?"
    L += [f"# RTR research report: {res.get('name','')} ({t})", "",
          f"Generated {utcnow().isoformat()} | RTR {__version__} | point-in-time as of {res['as_of']} | "
          f"inputs hash `{res.get('inputs_hash','-')}`", "",
          "> Research output, not investment advice. Values below marked ESTIMATE are model outputs from stated "
          "assumptions, not observed facts.", ""]
    vd = res.get("verdict")
    if vd:
        fv = res.get("fair_value") or {}
        L += [f"## Verdict: **{vd['label']}**" + (f" (confidence {vd['confidence']})" if vd.get("confidence") else ""), ""]
        if fv.get("fair") is not None:
            L += [f"Fair value {_f(fv['fair'])} (range {_f(fv['low'])} – {_f(fv['high'])}) vs price {_f(fv.get('price'))} (ESTIMATE)", "",
                  "| method | value / share |", "|---|---:|"] + [f"| {k} | {_f(v)} |" for k, v in fv["methods"].items()] + [""]
        L += [f"- {r}" for r in vd.get("reasons", [])] + [""]
    dq = res["data_quality"]
    L += ["## Data quality", f"Status: **{dq['status']}**"]
    for i in dq["issues"]:
        L.append(f"- [{i['severity']}] {i['check']}: {i['detail']}" + (f" ({i['period_end']})" if i.get("period_end") else ""))
    if res.get("status") != "ok":
        L += ["", "Insufficient data: no further analysis."]
        return "\n".join(L)
    m = res["metrics"].tail(5)
    L += ["", "## Financial statement analysis (last 5 fiscal years, SEC XBRL, observed / derived)", ""]
    cols = [("revenue", False), ("revenue_growth", True), ("gross_margin", True), ("operating_margin", True),
            ("net_margin", True), ("fcf", False), ("fcf_margin", True), ("cash_conversion", False), ("roic", True),
            ("roe", True), ("net_debt", False), ("interest_coverage", False), ("share_dilution", True),
            ("sbc_to_revenue", True), ("incremental_roic", True)]
    L.append("| metric | " + " | ".join(str(p) for p in m["period_end"].to_list()) + " |")
    L.append("|---|" + "---:|" * len(m))
    for c, pct in cols:
        L.append(f"| {c} | " + " | ".join(_f(v, pct) for v in m[c].to_list()) + " |")
    fo = res["forensics"]
    L += ["", f"## Financial quality / forensics: **{fo['status']}**", f"_{fo.get('note','')}_", ""]
    for s in fo["scores"]:
        val = _f(s.value) if s.applicable else "not applicable"
        L.append(f"- {s.name}: {val} {('- ' + s.reading) if s.applicable else ''} ({s.reason})")
    for fl in fo["flags"]:
        L.append(f"- FLAG: {fl}")
    mk = res["market"]
    L += ["", "## Market data", f"- Price: {_f(mk['price'])} on {mk['price_date']}",
          f"- Shares outstanding: {_f(mk['shares_outstanding'])} (as of {mk['shares_date']}, SEC dei)",
          f"- Market cap: {_f(mk['market_cap'])}"]
    v = res["valuation"]
    L += ["", "## Intrinsic valuation (ESTIMATE)"]
    if v.get("status") != "ok":
        L.append(f"Not computed: {v.get('reason')}")
    elif "scenarios" in v:
        a = v["assumptions"]
        L += [f"Method: {v['method']}",
              f"- Base growth yrs 1-5: {_f(a['growth'], True)} (historical {a['cagr_years']}y revenue CAGR "
              f"{_f(a['historical_revenue_cagr'], True)} shrunk 50% toward terminal)",
              f"- FCFF margin: {_f(a['fcff_margin'], True)} (median of last {len(a['fcff_margin_history'])} years)",
              f"- WACC: {_f(a['wacc']['wacc'], True)} (cost of equity {_f(a['wacc']['cost_of_equity'], True)}; "
              f"beta {a['beta_used']:.2f} {a['beta_source']}; ERP {_f(a['erp'], True)} ESTIMATE)",
              f"- Terminal growth: {_f(a['terminal_growth'], True)} ESTIMATE; terminal value share of EV "
              f"{_f(v['terminal_share'], True)}", "",
              "| scenario | value / share |", "|---|---:|"]
        for k in ("conservative", "base", "optimistic"):
            L.append(f"| {k} | {_f(v['scenarios'][k]['value_per_share'])} |")
        p = v["monte_carlo"]["percentiles"]
        L += ["", f"Monte Carlo ({v['monte_carlo']['n']} draws, seed {v['monte_carlo']['seed']}, correlated "
              f"growth/margin/WACC/terminal): p10 {_f(p['p10'])} | p50 {_f(p['p50'])} | p90 {_f(p['p90'])}"]
        if "margin_of_safety" in v:
            L += [f"- Margin of safety vs base: {_f(v['margin_of_safety'], True)}",
                  f"- Upside to base / conservative: {_f(v['upside_to_base'], True)} / {_f(v['upside_to_conservative'], True)}",
                  f"- Share of simulated values above price: {_f(v['prob_value_above_price'], True)} "
                  "(dispersion of assumptions, not a calibrated probability)"]
            r = v["reverse_dcf"]
            L += ["", "## Reverse valuation / market-implied expectations (ESTIMATE)",
                  f"- Implied revenue growth yrs 1-5: {_f(r['implied_growth'], True) if r['implied_growth'] is not None else r['bound']} "
                  f"vs historical CAGR {_f(r['historical_revenue_cagr'], True)} ({r['note']})",
                  f"- Implied steady-state FCFF margin at base growth: {_f(r['implied_fcff_margin'], True)}"]
        else:
            L.append(v.get("price_note", ""))
    else:
        L += [f"Method: {v['method']}", f"- Base value / share: {_f(v['base'])}"]
    L += _consensus_section(res)
    L += ["", "## Not researched in this build"] + [f"- {s}: NOT RESEARCHED" for s in NOT_YET]
    L += ["", "## Research confidence", "Low: quantitative screen only; qualitative research, catalysts and "
          "independent validation are not implemented yet.", "", "## Sources"] + [f"- {s}" for s in sources]
    return "\n".join(L) + "\n"
