import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from knowledge_memory.core import MemoryError, build_index, search_notes
from knowledge_memory.eval_budget import Budget, BudgetedTools
from knowledge_memory.mcp_server import BoundedMemoryTools, MemoryTools
from knowledge_memory.query_terms import MAX_TERMS, extract_query_terms, search_notes_terms
from knowledge_memory.query_variants import compare_queries

QUESTION = "収量予測の見直しを再開したい"


class ExtractTermsTests(unittest.TestCase):
    def test_known_questions_split_deterministically(self):
        cases = {
            QUESTION: ["収量予測", "収量", "予測", "見直", "再開"],
            "Physical AIについて教えて": ["physical ai", "physical", "ai"],
            "What is the reference implementation?": ["reference implementation", "reference",
                                                      "implementation"],
            "データ分析の方法は？": ["データ分析", "データ", "分析"],
            "ＡＩ（人工知能）": ["ai", "人工知能", "人工", "知能"],
            "収量　予測": ["収量", "予測"],
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                self.assertEqual(extract_query_terms(query), expected)
                self.assertEqual(extract_query_terms(query), expected)  # same input, same terms

    def test_dropped_terms(self):
        self.assertEqual(extract_query_terms("ねこ"), [])            # hiragana only
        self.assertEqual(extract_query_terms("線形"), [])            # the whole query itself
        self.assertEqual(extract_query_terms("方法と場合"), [])      # generic words only
        self.assertEqual(extract_query_terms("version 3.12"), ["version"])  # short numbers
        self.assertEqual(extract_query_terms("再計算の結果"), ["再計算", "結果"])  # odd kanji kept whole

    def test_term_count_is_capped_in_order_of_appearance(self):
        terms = extract_query_terms("線形 回帰 予測 誤差 検証 分散 残差 標本")
        self.assertEqual(len(terms), MAX_TERMS)
        self.assertEqual(terms, ["線形", "回帰", "予測", "誤差", "検証", "分散"])


class SplitSearchFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.db = self.root / "index.sqlite3"
        self.write("whole", f"架空：{QUESTION}という記録。")
        self.write("most", "架空：収量の予測を見直し、作業を再開する。")
        self.write("some", "架空：予測モデルの作業を再開した。")
        self.write("one", "架空：別件の作業を再開した。")
        self.write("none", "架空：無関係な記録。")
        self.write("draft", f"架空：{QUESTION}", status="candidate")
        self.write("work", f"架空：{QUESTION}", scope="work")
        build_index(self.vault, self.db)

    def write(self, identifier, body, **overrides):
        metadata = dict(id=identifier, title=identifier, kind="note", status="active",
                        scope="personal", claim_kind="source_report", updated="2026-12-05",
                        sources=[{"ref": "fixture:query-terms", "locator": "synthetic"}])
        metadata.update(overrides)
        (self.vault / f"{identifier}.md").write_text(
            "---\n" + yaml.safe_dump(metadata, allow_unicode=True) + "---\n" + body,
            encoding="utf-8")


class SplitSearchTests(SplitSearchFixture):
    def test_whole_query_first_then_literal_coverage(self):
        result = search_notes_terms(self.db, QUESTION, "personal")
        ids = [row["id"] for row in result["combined"]]
        self.assertEqual(ids, ["whole", "most", "some", "one"])
        self.assertEqual(result["baseline"], search_notes(self.db, QUESTION, "personal"))
        self.assertEqual(result["terms"], extract_query_terms(QUESTION))
        self.assertEqual([q["query"] for q in result["queries"]], [QUESTION, *result["terms"]])

    def test_limit_scope_and_states_are_kept(self):
        self.assertEqual([r["id"] for r in search_notes_terms(self.db, QUESTION, "personal",
                                                               limit=2)["combined"]],
                         ["whole", "most"])
        ids = [r["id"] for r in search_notes_terms(self.db, QUESTION, "personal")["combined"]]
        self.assertNotIn("draft", ids)
        self.assertNotIn("work", ids)
        with_candidates = search_notes_terms(self.db, QUESTION, "personal", include_candidates=True)
        self.assertIn("draft", [r["id"] for r in with_candidates["combined"]])

    def test_no_terms_means_the_plain_search(self):
        result = search_notes_terms(self.db, "ねこ", "personal")
        self.assertEqual(result["terms"], [])
        self.assertEqual(result["combined"], result["baseline"])

    def test_invalid_input_and_stale_index_are_refused(self):
        for bad in ("", " ", "x" * 513):
            with self.subTest(bad=bad), self.assertRaises(MemoryError):
                search_notes_terms(self.db, bad, "personal")
        with self.assertRaises(MemoryError):
            search_notes_terms(self.db, QUESTION, "personal", limit=51)
        (self.vault / "none.md").write_text("changed", encoding="utf-8")
        with self.assertRaises(MemoryError):
            search_notes_terms(self.db, QUESTION, "personal")


class SplitSearchInterfaceTests(SplitSearchFixture):
    def test_mcp_legacy_returns_a_list_and_bounded_reports_compact_queries(self):
        legacy = MemoryTools(self.vault, self.db, "personal")
        listed = legacy.call("search_memory", {"query": QUESTION, "split_query": True})
        self.assertEqual([r["id"] for r in listed], ["whole", "most", "some", "one"])
        self.assertEqual(legacy.call("search_memory", {"query": QUESTION, "split_query": False}),
                         legacy.call("search_memory", {"query": QUESTION}))
        for bad in ({"split_query": "yes"}, {"split_query": 1},
                    {"split_query": True, "alternative_queries": ["予測"]}):
            with self.subTest(bad=bad), self.assertRaises(MemoryError):
                legacy.call("search_memory", dict(query=QUESTION, **bad))
        bounded = BoundedMemoryTools(self.vault, self.db, "personal", max_chars=4000, max_bytes=8000)
        result = bounded.call("search_memory_bounded", {"query": QUESTION, "split_query": True})
        self.assertEqual(result["queries"][0], {"query": QUESTION, "found_count": 1,
                                                "found_in_results": ["whole"]})
        self.assertTrue(all(set(q) == {"query", "found_count", "found_in_results"}
                            for q in result["queries"]))

    def test_evaluation_budget_charges_every_split_term(self):
        budget = Budget(searches=10, documents=1, characters=10 ** 7)
        tools = BudgetedTools(MemoryTools(self.vault, self.db, "personal"), budget)
        tools.call("search_memory", {"query": QUESTION, "split_query": True})
        self.assertEqual(budget.spent["searches"], 1 + len(extract_query_terms(QUESTION)))

    def test_compare_queries_split_mode(self):
        questions = self.root / "questions.yaml"
        questions.write_text(yaml.safe_dump({"questions": [
            {"id": "natural", "query": "収量の予測を再開する件", "expect_ids": ["most", "some"],
             "min_hits": 2},
            {"id": "unknown", "query": "存在しない語彙の確認", "expect": "unknown", "expect_ids": None},
            # A common split term reaches unrelated records; the comparison must show it.
            {"id": "broad", "query": "存在しない架空語彙", "expect": "unknown", "expect_ids": None},
        ]}, allow_unicode=True), encoding="utf-8")
        result = compare_queries(self.db, questions, None, "personal", split_query=True)
        self.assertEqual(result["method"], "split_query")
        natural = result["results"][0]
        self.assertEqual(natural["baseline"]["outcome"], "miss")
        self.assertEqual(natural["combined"]["outcome"], "hit")
        self.assertEqual(natural["terms"], extract_query_terms("収量の予測を再開する件"))
        self.assertEqual(result["results"][1]["combined"]["outcome"], "unknown_as_expected")
        broad = result["results"][2]
        self.assertEqual(broad["baseline"]["outcome"], "unknown_as_expected")
        self.assertEqual(broad["combined"]["outcome"], "false_hit")
        self.assertEqual(result["summary"]["combined"]["false_hit"], 1)
        with self.assertRaises(MemoryError):
            compare_queries(self.db, questions, None, "personal")
        with self.assertRaises(MemoryError):
            compare_queries(self.db, questions, questions, "personal", split_query=True)

    def test_cli_split_query_and_conflict(self):
        command = [sys.executable, "-m", "knowledge_memory", "search", "--db", str(self.db),
                   "--scope", "personal", QUESTION]
        result = subprocess.run(command + ["--split-query"], capture_output=True, text=True, check=True)
        self.assertEqual([r["id"] for r in json.loads(result.stdout)], ["whole", "most", "some", "one"])
        failed = subprocess.run(command + ["--split-query", "--alternative-query", "予測"],
                                capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("either --split-query or --alternative-query", failed.stderr)


if __name__ == "__main__":
    unittest.main()
