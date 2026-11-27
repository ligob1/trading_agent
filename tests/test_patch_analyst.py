"""Patch to trader-analyst/facts.py: revenue is the largest total-revenue concept for each quarter."""

import unittest

from _load import load

facts = load("trader-analyst", "facts")

QUARTERS = [("2025-01-01", "2025-03-31"), ("2025-04-01", "2025-06-30"), ("2025-07-01", "2025-09-30"),
            ("2025-10-01", "2025-12-31"), ("2026-01-01", "2026-03-31")]


def tagged(values, unit="USD"):
    """{concept: [value per quarter or None]} -> companyfacts with 10-Q facts."""
    gaap = {}
    for concept, vals in values.items():
        items = [{"start": s, "end": e, "val": v, "form": "10-Q", "filed": "2026-05-01", "fy": 2025, "fp": "Q1",
                  "accn": "%s-%d" % (concept, i)}
                 for i, ((s, e), v) in enumerate(zip(QUARTERS, vals)) if v is not None]
        gaap[concept] = {"units": {unit: items}}
    return {"cik": 1, "entityName": "Test", "facts": {"us-gaap": gaap}}


class Revenue(unittest.TestCase):
    def test_the_total_wins_over_a_partial_first_concept(self):
        # a REIT: fees under the ASC 606 concept, rent included only in Revenues
        cf = tagged({"RevenueFromContractWithCustomerExcludingAssessedTax": [4, 4, 4, 4, 5],
                     "Revenues": [400, 410, 420, 430, 440],
                     "OperatingIncomeLoss": [100, 100, 100, 100, 110]})
        rev, used = facts.series(cf, "revenue")
        self.assertEqual([rev[e]["value"] for _, e in QUARTERS], [400, 410, 420, 430, 440])
        self.assertEqual(used, ["Revenues"])
        self.assertEqual(facts.analyse(cf)["rows"][0]["operating_margin"], 25.0)   # not 2200%

    def test_a_company_with_one_concept_is_unchanged(self):
        cf = tagged({"RevenueFromContractWithCustomerExcludingAssessedTax": [100, 110, 120, 130, 140]})
        rev, used = facts.series(cf, "revenue")
        self.assertEqual(rev["2026-03-31"]["value"], 140)
        self.assertEqual(used, ["RevenueFromContractWithCustomerExcludingAssessedTax"])

    def test_gaps_are_still_filled_from_later_concepts(self):
        cf = tagged({"RevenueFromContractWithCustomerExcludingAssessedTax": [None, None, None, 130, 140],
                     "SalesRevenueNet": [100, 110, 120, None, None]})
        rev, used = facts.series(cf, "revenue")
        self.assertEqual([rev[e]["value"] for _, e in QUARTERS], [100, 110, 120, 130, 140])
        self.assertEqual(used, ["RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"])

    def test_revenue_with_excise_taxes_only_fills_gaps(self):
        # a tobacco company: the gross figure includes excise taxes it only passes on
        cf = tagged({"RevenueFromContractWithCustomerExcludingAssessedTax": [None, 80, 80, 80, 80],
                     "RevenueFromContractWithCustomerIncludingAssessedTax": [100, 100, 100, 100, 100]})
        rev, _ = facts.series(cf, "revenue")
        self.assertEqual([rev[e]["value"] for _, e in QUARTERS], [100, 80, 80, 80, 80])

    def test_other_metrics_keep_the_first_concept(self):
        cf = tagged({"NetIncomeLoss": [10, 10, 10, 10, 10], "ProfitLoss": [12, 12, 12, 12, 12]})
        ni, used = facts.series(cf, "net_income")
        self.assertEqual(ni["2026-03-31"]["value"], 10)          # attributable to the company, not incl. minorities
        self.assertEqual(used, ["NetIncomeLoss"])


if __name__ == "__main__":
    unittest.main()
