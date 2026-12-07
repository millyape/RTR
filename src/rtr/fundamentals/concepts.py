"""Mapping of standardized line items to US-GAAP XBRL concepts, in priority order.

`kind` is "duration" (flow over a period) or "instant" (balance at a date).
"""
from __future__ import annotations

ITEMS: dict[str, tuple[str, str, list[str]]] = {
    # name: (kind, unit, [concepts...])
    "revenue": ("duration", "USD", [
        "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
        "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet", "SalesRevenueGoodsNet"]),
    "cost_of_revenue": ("duration", "USD", [
        "CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization"]),
    "gross_profit": ("duration", "USD", ["GrossProfit"]),
    "sga": ("duration", "USD", ["SellingGeneralAndAdministrativeExpense"]),
    "rnd": ("duration", "USD", ["ResearchAndDevelopmentExpense"]),
    "operating_income": ("duration", "USD", ["OperatingIncomeLoss"]),
    "interest_expense": ("duration", "USD", [
        "InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt", "InterestAndDebtExpense"]),
    "pretax_income": ("duration", "USD", [
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"]),
    "income_tax": ("duration", "USD", ["IncomeTaxExpenseBenefit"]),
    "net_income": ("duration", "USD", ["NetIncomeLoss", "ProfitLoss"]),
    "eps_diluted": ("duration", "USD/shares", ["EarningsPerShareDiluted"]),
    "shares_diluted": ("duration", "shares", ["WeightedAverageNumberOfDilutedSharesOutstanding"]),
    "dna": ("duration", "USD", [
        "DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet",
        "DepreciationAndAmortization", "Depreciation"]),
    "sbc": ("duration", "USD", ["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"]),
    "cfo": ("duration", "USD", [
        "NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"]),
    "capex": ("duration", "USD", ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"]),
    "dividends_paid": ("duration", "USD", ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock"]),
    "buybacks": ("duration", "USD", ["PaymentsForRepurchaseOfCommonStock"]),
    "total_assets": ("instant", "USD", ["Assets"]),
    "current_assets": ("instant", "USD", ["AssetsCurrent"]),
    "total_liabilities": ("instant", "USD", ["Liabilities"]),
    "current_liabilities": ("instant", "USD", ["LiabilitiesCurrent"]),
    "equity": ("instant", "USD", [
        "StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]),
    "equity_incl_nci": ("instant", "USD", ["StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]),
    "liabilities_and_equity": ("instant", "USD", ["LiabilitiesAndStockholdersEquity"]),
    "cash": ("instant", "USD", [
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"]),
    "short_term_investments": ("instant", "USD", ["ShortTermInvestments", "MarketableSecuritiesCurrent",
                                                   "AvailableForSaleSecuritiesDebtSecuritiesCurrent"]),
    "long_term_debt": ("instant", "USD", ["LongTermDebtNoncurrent", "LongTermDebt"]),
    "short_term_debt": ("instant", "USD", ["LongTermDebtCurrent", "DebtCurrent", "ShortTermBorrowings", "CommercialPaper"]),
    "receivables": ("instant", "USD", ["AccountsReceivableNetCurrent", "ReceivablesNetCurrent"]),
    "inventory": ("instant", "USD", ["InventoryNet"]),
    "ppe_net": ("instant", "USD", ["PropertyPlantAndEquipmentNet"]),
    "retained_earnings": ("instant", "USD", ["RetainedEarningsAccumulatedDeficit"]),
    "shares_outstanding": ("instant", "shares", ["CommonStockSharesOutstanding", "EntityCommonStockSharesOutstanding"]),
}

ANNUAL_FORMS = {"10-K", "10-K/A", "10-KT", "20-F", "20-F/A", "40-F", "40-F/A"}
