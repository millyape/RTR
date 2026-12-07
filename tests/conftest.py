"""Synthetic fixtures. These are TEST-ONLY data (spec section 45) and never reach the warehouse in production."""
from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

CIK = 1234567


def _dur(year, val, filed, form="10-K", accn=None):
    return {"start": f"{year}-01-01", "end": f"{year}-12-31", "val": val,
            "accn": accn or f"0000000000-{year+1-2000:02d}-000001", "fy": year, "fp": "FY", "form": form,
            "filed": filed}


def _inst(year, val, filed, accn=None, end=None):
    return {"end": end or f"{year}-12-31", "val": val, "accn": accn or f"0000000000-{year+1-2000:02d}-000001",
            "fy": year, "fp": "FY", "form": "10-K", "filed": filed}


# Hand-built fictional company "TESTCO" for FY2020..FY2024 (calendar fiscal year)
YEARS = [2020, 2021, 2022, 2023, 2024]
REV = {2020: 1000.0, 2021: 1100.0, 2022: 1210.0, 2023: 1331.0, 2024: 1464.1}
DATA = {
    "Revenues": REV,
    "CostOfRevenue": {y: REV[y] * 0.6 for y in YEARS},
    "GrossProfit": {y: REV[y] * 0.4 for y in YEARS},
    "SellingGeneralAndAdministrativeExpense": {y: REV[y] * 0.15 for y in YEARS},
    "OperatingIncomeLoss": {y: REV[y] * 0.2 for y in YEARS},
    "InterestExpense": {y: 10.0 for y in YEARS},
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": {y: REV[y] * 0.2 - 10 for y in YEARS},
    "IncomeTaxExpenseBenefit": {y: (REV[y] * 0.2 - 10) * 0.25 for y in YEARS},
    "NetIncomeLoss": {y: (REV[y] * 0.2 - 10) * 0.75 for y in YEARS},
    "DepreciationDepletionAndAmortization": {y: 50.0 for y in YEARS},
    "NetCashProvidedByUsedInOperatingActivities": {y: REV[y] * 0.2 for y in YEARS},
    "PaymentsToAcquirePropertyPlantAndEquipment": {y: 60.0 for y in YEARS},
    "ShareBasedCompensation": {y: 20.0 for y in YEARS},
    "PaymentsOfDividends": {y: 30.0 for y in YEARS},
}
SHARES = {y: 100.0 for y in YEARS}
INST = {
    "Assets": {y: 2000.0 + 100 * i for i, y in enumerate(YEARS)},
    "LiabilitiesAndStockholdersEquity": {y: 2000.0 + 100 * i for i, y in enumerate(YEARS)},
    "AssetsCurrent": {y: 800.0 + 50 * i for i, y in enumerate(YEARS)},
    "LiabilitiesCurrent": {y: 400.0 for y in YEARS},
    "Liabilities": {y: 900.0 for y in YEARS},
    "StockholdersEquity": {y: 1100.0 + 100 * i for i, y in enumerate(YEARS)},
    "CashAndCashEquivalentsAtCarryingValue": {y: 300.0 for y in YEARS},
    "LongTermDebtNoncurrent": {y: 200.0 for y in YEARS},
    "AccountsReceivableNetCurrent": {y: REV[y] * 0.1 for y in YEARS},
    "InventoryNet": {y: REV[y] * 0.1 for y in YEARS},
    "PropertyPlantAndEquipmentNet": {y: 700.0 for y in YEARS},
    "RetainedEarningsAccumulatedDeficit": {y: 500.0 + 100 * i for i, y in enumerate(YEARS)},
}


def filed_for(y):
    return f"{y+1}-02-15"


def build_facts(restate_2023_revenue: float | None = None) -> dict:
    gaap = {}
    for c, by in DATA.items():
        facts = [_dur(y, v, filed_for(y)) for y, v in by.items()]
        if c == "Revenues" and restate_2023_revenue is not None:
            # FY2023 revenue restated in the FY2024 10-K (filed 2025-02-15)
            facts.append(_dur(2023, restate_2023_revenue, filed_for(2024), accn="0000000000-25-000001"))
        gaap[c] = {"label": c, "units": {"USD": facts}}
    for c, by in INST.items():
        gaap[c] = {"label": c, "units": {"USD": [_inst(y, v, filed_for(y)) for y, v in by.items()]}}
    gaap["EarningsPerShareDiluted"] = {"units": {"USD/shares": [_dur(y, DATA["NetIncomeLoss"][y] / 100, filed_for(y)) for y in YEARS]}}
    gaap["WeightedAverageNumberOfDilutedSharesOutstanding"] = {"units": {"shares": [_dur(y, SHARES[y], filed_for(y)) for y in YEARS]}}
    # a quarterly fact that must be ignored by the annual normalizer
    gaap["Revenues"]["units"]["USD"].append({"start": "2024-10-01", "end": "2024-12-31", "val": 400.0,
                                              "accn": "x", "fy": 2024, "fp": "Q4", "form": "10-Q", "filed": "2025-01-30"})
    dei = {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"end": f"{y+1}-02-01", "val": 100.0, "accn": "d", "fy": y, "fp": "FY", "form": "10-K", "filed": filed_for(y)}
        for y in YEARS]}}}
    return {"cik": CIK, "entityName": "TESTCO INC", "facts": {"us-gaap": gaap, "dei": dei}}


@pytest.fixture
def companyfacts():
    return build_facts()


@pytest.fixture
def tickers_json():
    return {"fields": ["cik", "name", "ticker", "exchange"],
            "data": [[CIK, "TESTCO INC", "TST", "NYSE"], [42, "Warrant Co", "WRN-WT", "NYSE"],
                     [43, "OTC Co", "OTCX", "OTC"], [99, "Spy Trust", "SPY", "NYSE"]]}


@pytest.fixture
def submissions_json():
    return {"cik": str(CIK), "name": "TESTCO INC", "sic": "3560", "sicDescription": "General Industrial Machinery",
            "tickers": ["TST"], "exchanges": ["NYSE"], "fiscalYearEnd": "1231",
            "filings": {"recent": {"accessionNumber": ["0000000000-25-000001"], "filingDate": ["2025-02-15"],
                                   "reportDate": ["2024-12-31"], "acceptanceDateTime": ["2025-02-15T16:01:00.000Z"],
                                   "form": ["10-K"], "primaryDocument": ["tst-20241231.htm"]}}}


def price_csv(start: date, n: int, p0: float, drift: float) -> str:
    """Deterministic synthetic price path (test only)."""
    import math
    lines = ["Date,Open,High,Low,Close,Volume"]
    d, p = start, p0
    i = 0
    while i < n:
        if d.weekday() < 5:
            p = p * (1 + drift + 0.01 * math.sin(i / 3.0))
            lines.append(f"{d.isoformat()},{p:.4f},{p:.4f},{p:.4f},{p:.4f},1000")
            i += 1
        d += timedelta(days=1)
    return "\n".join(lines) + "\n"
