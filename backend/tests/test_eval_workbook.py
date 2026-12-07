from __future__ import annotations

import unittest
from pathlib import Path

from openpyxl import load_workbook


WORKBOOK = Path(__file__).parent / "data" / "DH_AI_Business_Eval_120_Cases_v1.xlsx"


class EvalWorkbookTests(unittest.TestCase):
    def test_workbook_has_120_cases_and_conversation_flows(self) -> None:
        book = load_workbook(WORKBOOK, read_only=True, data_only=True)
        self.assertIn("Test_Cases", book.sheetnames)
        self.assertIn("Conversation_Flows", book.sheetnames)
        cases = [row for row in book["Test_Cases"].iter_rows(min_row=4, values_only=True) if row[0]]
        flows = [row for row in book["Conversation_Flows"].iter_rows(min_row=4, values_only=True) if row[0]]
        self.assertEqual(len(cases), 120)
        self.assertGreaterEqual(len(flows), 30)

    def test_workbook_contains_dim_fact_and_mart_cases(self) -> None:
        book = load_workbook(WORKBOOK, read_only=True, data_only=True)
        rows = list(book["Test_Cases"].iter_rows(min_row=4, values_only=True))
        categories = {row[2] for row in rows if row[0]}
        tools = {row[8] for row in rows if row[0]}
        self.assertIn("Dim–Fact joins", categories)
        self.assertIn("Mart Team Usage", categories)
        self.assertIn("planned_text_to_sql", tools)
        self.assertIn("query_mart", tools)


if __name__ == "__main__":
    unittest.main()
