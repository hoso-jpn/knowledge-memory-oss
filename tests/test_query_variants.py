import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from knowledge_memory.core import MemoryError, build_index, search_notes
from knowledge_memory.query_variants import compare_queries, search_notes_variants


class QueryVariantTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.db = self.root / "index.sqlite3"
        self.write("jp-one", "参照実装の説明。")
        self.write("jp-two", "参照実装と reference implementation の説明。")
        self.write("en-only", "A reference implementation of the synthetic example.")
        self.write("draft", "reference implementation", status="candidate")
        self.write("old", "reference implementation", status="superseded")
        self.write("work", "reference implementation", scope="work")
        self.write("held", "reference implementation")
        self.ledger = self.vault / ".km-source-status.json"
        self.ledger.write_text(json.dumps({"source": {"note_id": "held", "status": "held"}}))
        build_index(self.vault, self.db)
        self.questions = self.root / "questions.yaml"
        self.questions.write_text(yaml.safe_dump({"questions": [
            {"id": "synthetic-recall", "query": "参照実装", "expect_ids":
             ["jp-one", "jp-two", "en-only"], "min_hits": 3},
            {"id": "unknown", "query": "unavailable-example", "expect": "unknown", "expect_ids": None},
        ]}, allow_unicode=True))
        self.variants = self.root / "variants.yaml"
        self.configure({"synthetic-recall": ["reference implementation"]})

    def write(self, identifier, body, **overrides):
        metadata = dict(id=identifier, title=identifier, kind="note", status="active",
                        scope="personal", claim_kind="source_report", updated="2026-10-03",
                        sources=[{"ref": "fixture:query-variants", "locator": "synthetic"}])
        metadata.update(overrides)
        (self.vault / f"{identifier}.md").write_text(
            "---\n" + yaml.safe_dump(metadata) + "---\n" + body, encoding="utf-8")

    def configure(self, variants):
        self.variants.write_text(yaml.safe_dump({"query_variants": variants}, allow_unicode=True))

    def search(self, alternatives=None, **kwargs):
        return search_notes_variants(self.db, "参照実装", "personal",
                                     ["reference implementation"] if alternatives is None else alternatives,
                                     **kwargs)

    def compare(self):
        return compare_queries(self.db, self.questions, self.variants, "personal")

    def test_explicit_variant_appends_missing_record_preserving_literal_results(self):
        baseline = search_notes(self.db, "参照実装", "personal")
        result = self.search()
        self.assertEqual(result["baseline"], baseline)
        self.assertEqual(result["combined"][:len(baseline)], baseline)
        self.assertEqual([row["id"] for row in result["combined"]][len(baseline):], ["en-only"])
        self.assertEqual(len(result["combined"]), 3)
        for row in result["combined"]:
            self.assertEqual(row["sha256"], hashlib.sha256((self.vault / row["path"]).read_bytes()).hexdigest())

    def test_no_variants_keeps_default_result_and_query_trace(self):
        result = self.search([])
        self.assertEqual(result["combined"], search_notes(self.db, "参照実装", "personal"))
        self.assertEqual(result["queries"], [{"query": "参照実装", "found":
                                           [row["id"] for row in result["baseline"]]}])

    def test_normalized_duplicates_are_not_searched_again(self):
        result = self.search(["参照実装", "REFERENCE IMPLEMENTATION", "ｒｅｆｅｒｅｎｃｅ　ｉｍｐｌｅｍｅｎｔａｔｉｏｎ"])
        self.assertEqual(len(result["queries"]), 2)
        self.assertEqual(len(result["combined"]), 3)

    def test_one_shared_limit_never_displaces_primary_hits(self):
        for limit in (1, 2, 3):
            with self.subTest(limit=limit):
                result = self.search(limit=limit)
                self.assertEqual(len(result["combined"]), limit)
                self.assertEqual(result["combined"][:len(result["baseline"])], result["baseline"])

    def test_every_variant_keeps_scope_states_and_ledger_boundary(self):
        result = self.search(include_candidates=True, include_history=True)
        self.assertEqual({row["id"] for row in result["combined"]},
                         {"jp-one", "jp-two", "en-only", "draft", "old"})
        self.assertNotIn("work", {identifier for query in result["queries"] for identifier in query["found"]})
        self.assertNotIn("held", {identifier for query in result["queries"] for identifier in query["found"]})
        self.ledger.write_text("{}bad")
        with self.assertRaisesRegex(MemoryError, "ledger"):
            self.search()

    def test_literal_operators_and_short_queries_do_not_expand(self):
        result = self.search(['" OR "', "_", "参照"])
        self.assertEqual(result["queries"][1]["found"], [])
        self.assertEqual(result["queries"][2]["found"], [])
        self.assertEqual(set(result["queries"][3]["found"]), {"jp-one", "jp-two"})

    def test_invalid_input_is_refused_before_index_access(self):
        for alternatives in (["x"] * 4, "query", [None], [" "], ["x" * 513], ["\x00"]):
            with self.subTest(alternatives=alternatives), patch("knowledge_memory.core._connect") as connect:
                with self.assertRaises(MemoryError):
                    self.search(alternatives)
                connect.assert_not_called()
        for limit in (0, 51, True, 1.5):
            with self.subTest(limit=limit), self.assertRaises(MemoryError):
                self.search(limit=limit)
        for query, scope in (("", "personal"), ("参照実装", "")):
            with self.subTest(query=query, scope=scope), self.assertRaises(MemoryError):
                search_notes_variants(self.db, query, scope, [])

    def test_changed_deleted_and_new_notes_require_reindex(self):
        path = self.vault / "en-only.md"
        path.write_text(path.read_text() + " changed")
        with self.assertRaisesRegex(MemoryError, "changed"):
            self.search()
        build_index(self.vault, self.db)
        path.unlink()
        with self.assertRaisesRegex(MemoryError, "changed"):
            self.search()
        build_index(self.vault, self.db)
        self.assertEqual(len(self.search()["combined"]), 2)
        self.write("new", "reference implementation")
        with self.assertRaisesRegex(MemoryError, "changed"):
            self.search()

    def test_comparison_uses_frozen_expectations_and_does_not_write_inputs(self):
        def snapshot():
            return {str(path): (path.read_bytes(), path.stat().st_mtime_ns)
                    for path in self.root.rglob("*") if path.is_file()}
        before = snapshot()
        result = self.compare()
        self.assertEqual(result["summary"]["baseline"],
                         {"hit": 0, "miss": 1, "false_hit": 0, "unknown_as_expected": 1})
        self.assertEqual(result["summary"]["combined"],
                         {"hit": 1, "miss": 0, "false_hit": 0, "unknown_as_expected": 1})
        case = result["results"][0]
        self.assertEqual(case["baseline"]["missing"], ["en-only"])
        self.assertEqual(case["combined"]["missing"], [])
        self.assertEqual(case["min_hits"], 3)
        self.assertEqual(snapshot(), before)

    def test_broad_variant_exposes_unknown_false_hit(self):
        self.configure({"unknown": ["reference implementation"]})
        result = self.compare()
        self.assertEqual(result["summary"]["combined"]["false_hit"], 1)
        self.assertEqual(result["results"][0]["baseline"], result["results"][0]["combined"])
        self.assertEqual(result["results"][1]["baseline"]["outcome"], "unknown_as_expected")

    def test_invalid_configuration_is_not_partially_evaluated(self):
        for configured in ({"typo-case": ["valid"]}, {"unknown": "not-a-list"},
                           {"unknown": ["valid", ""]}, {"unknown": ["x"] * 4}, {}, None):
            self.configure(configured)
            with self.subTest(configured=configured), patch("knowledge_memory.core._connect") as connect:
                with self.assertRaises(MemoryError):
                    self.compare()
                connect.assert_not_called()
        for text in ("query_variants: [", "query_variants: {}\nextra: true\n",
                     "query_variants:\n  unknown: []\n  unknown: [x]\n"):
            self.variants.write_text(text)
            with self.subTest(text=text), self.assertRaises(MemoryError):
                self.compare()

    def test_cli_search_compare_and_error(self):
        prefix = [sys.executable, "-m", "knowledge_memory"]
        common = ["--db", str(self.db), "--scope", "personal"]
        command = prefix + ["search", *common, "参照実装"]
        baseline = subprocess.run(command, capture_output=True, text=True, check=True)
        result = subprocess.run(command + ["--alternative-query", "reference implementation"],
                                capture_output=True, text=True, check=True)
        self.assertEqual(len(json.loads(baseline.stdout)), 2)
        self.assertEqual(len(json.loads(result.stdout)), 3)
        command = prefix + ["compare-queries", *common, "--questions", str(self.questions),
                            "--variants", str(self.variants)]
        result = subprocess.run(command, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)["summary"]["combined"]["hit"], 1)
        self.configure({"unknown": [""]})
        failed = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(failed.returncode, 2)
        self.assertEqual(failed.stdout, "")
        self.assertIn("query", json.loads(failed.stderr)["error"])

    def test_question_types_fail_before_search_instead_of_scoring_malformed_ids(self):
        valid = {"id": "synthetic-recall", "query": "参照実装", "expect_ids": ["jp-one"]}
        for override in ({"id": ["bad"]}, {"id": 42}, {"id": " "},
                         {"query": ["参照実装"]}, {"query": True},
                         {"expect_ids": "jp-one"}, {"expect_ids": {"jp-one": True}},
                         {"expect_ids": [["jp-one"]]}, {"expect_ids": [42]},
                         {"expect_ids": [" "]}, {"expect_ids": ["jp-one", "jp-one"]},
                         {"expect": "unknown", "expect_ids": False}):
            invalid = dict(valid, id="invalid")
            invalid.update(override)
            self.questions.write_text(yaml.safe_dump({"questions": [valid, invalid]}))
            with self.subTest(override=override), patch("knowledge_memory.core._connect") as connect:
                with self.assertRaises(MemoryError):
                    self.compare()
                connect.assert_not_called()

    def test_duplicate_question_fields_never_replace_frozen_expectations(self):
        self.questions.write_text(
            "questions:\n- id: synthetic-recall\n  query: 参照実装\n"
            "  expect_ids: [jp-one, jp-two, en-only]\n  expect_ids: [jp-one]\n")
        command = [sys.executable, "-m", "knowledge_memory", "compare-queries",
                   "--db", str(self.db), "--scope", "personal", "--questions", str(self.questions),
                   "--variants", str(self.variants)]
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("unique", json.loads(result.stderr)["error"])

    def test_non_utf8_inputs_return_a_json_diagnostic_without_a_traceback(self):
        for path in (self.questions, self.variants):
            original = path.read_bytes()
            try:
                path.write_bytes(b"\xff")
                command = [sys.executable, "-m", "knowledge_memory", "compare-queries",
                           "--db", str(self.db), "--scope", "personal",
                           "--questions", str(self.questions), "--variants", str(self.variants)]
                result = subprocess.run(command, capture_output=True, text=True)
                with self.subTest(path=path.name):
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(result.stdout, "")
                    self.assertIn("UTF-8", json.loads(result.stderr)["error"])
                    self.assertNotIn("Traceback", result.stderr)
            finally:
                path.write_bytes(original)


if __name__ == "__main__":
    unittest.main()
