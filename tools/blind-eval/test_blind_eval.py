"""Run: python -m unittest discover -s tools/blind-eval -p 'test_*.py' (package installed)."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import blind_eval  # noqa: E402
from knowledge_memory.core import MemoryError, build_index  # noqa: E402

REPO = HERE.parents[1]


class BlindEvalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / "demo.sqlite3"
        build_index(REPO / "examples/vault", self.db)
        self.questions = self.root / "questions.yaml"
        shutil.copy(HERE / "template/questions.yaml", self.questions)
        self.variants = self.root / "variants.yaml"
        shutil.copy(HERE / "template/variants.yaml", self.variants)

    def run_args(self, *extra):
        return blind_eval.main(["run", "--db", str(self.db), "--scope", "demo",
                                "--questions", str(self.questions), "--out", str(self.root / "out"),
                                *extra])

    def test_template_matches_its_frozen_digest(self):
        self.assertEqual(blind_eval.check_frozen(HERE / "template/questions.yaml"),
                         blind_eval.sha256(HERE / "template/questions.yaml"))

    def test_run_requires_a_frozen_unchanged_question_file(self):
        self.assertEqual(self.run_args(), 1)                     # not frozen
        blind_eval.freeze(self.questions)
        with self.assertRaisesRegex(MemoryError, "already exists"):
            blind_eval.freeze(self.questions)                     # no re-freeze
        self.questions.write_text(self.questions.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        with self.assertRaisesRegex(MemoryError, "changed after freezing"):
            blind_eval.check_frozen(self.questions)

    def test_run_writes_outputs_outside_the_repository(self):
        blind_eval.freeze(self.questions)
        self.assertEqual(self.run_args("--variants", str(self.variants)), 0)
        out = self.root / "out"
        summary = (out / "summary.md").read_text(encoding="utf-8")
        self.assertIn("| baseline | 1 | 3 | 0 | 1 | 5 |", summary)
        self.assertIn("| split_query |", summary)
        meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["questions_sha256"], blind_eval.sha256(self.questions))
        self.assertTrue((out / "variants.json").exists())
        inside = blind_eval.main(["run", "--db", str(self.db), "--scope", "demo",
                                  "--questions", str(self.questions), "--out", str(HERE / "out")])
        self.assertEqual(inside, 1)
        self.assertFalse((HERE / "out").exists())

    def test_prompt_omits_expected_ids(self):
        text = blind_eval.prompt(self.questions)
        self.assertIn("t-natural", text)
        self.assertNotIn("note-search-example", text)
        self.assertNotIn("expect", text.split("質問:")[1])


if __name__ == "__main__":
    unittest.main()
