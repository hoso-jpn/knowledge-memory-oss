import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from knowledge_memory.cli import main as km
from knowledge_memory.core import MemoryError, build_index, get_note, load_vault, search_notes
from knowledge_memory.lifecycle import change
from knowledge_memory.markdown_import import import_markdown, note_id, title_of

# Synthetic notes only. One file per shape the importer has to handle.
FILES = {
    "観察メモ.md": "# 架空例：圃場の観察\n\n草丈を朝に測った。\n",
    "weekly/2026-W01 Notes.md": "Plain line without a heading about 草丈 and soil.\n",
    "deep/a/b/code.md": "```\n# not a title\n```\n\n# 架空例：本当の見出し ##\n本文。",
    "empty.md": "",
}


def write(root, files):
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class MarkdownImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "notes"
        write(self.source, FILES)
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.db = self.root / "state" / "index.sqlite3"

    def run_import(self, **options):
        return import_markdown(self.source, self.vault, "demo", **options)

    def notes(self):
        return {n.metadata["id"]: n for n in load_vault(self.vault)}

    def test_files_become_candidates_with_generated_metadata(self):
        before = tree(self.source)
        result = self.run_import()
        self.assertEqual((result["source_files"], result["imported"]), (4, 4))
        self.assertEqual(len(result["created"]), 4)
        self.assertEqual(tree(self.source), before)  # The folder is only read.

        notes = self.notes()
        by_path = {n.metadata["sources"][0]["locator"]: n for n in notes.values()}
        self.assertEqual(set(by_path), set(FILES))
        for relative, note in by_path.items():
            meta = note.metadata
            self.assertEqual(note.path, f"20-sources/{meta['id']}.md")
            self.assertEqual((meta["status"], meta["kind"], meta["claim_kind"], meta["scope"]),
                             ("candidate", "source", "source_report", "demo"))
            self.assertEqual(meta["origin"]["kind"], "markdown_folder")
            self.assertEqual(meta["origin"]["source_file"], Path(relative).name)
            self.assertEqual(meta["sources"], [{"ref": f"markdown-file:{relative}", "locator": relative}])
            self.assertNotIn("verified_at", meta)
            self.assertEqual(meta["id"], note_id(relative))
            original = FILES[relative]
            self.assertEqual(note.body, original if original.endswith("\n") or not original
                             else original + "\n")
        self.assertEqual(by_path["観察メモ.md"].metadata["title"], "架空例：圃場の観察")
        self.assertEqual(by_path["weekly/2026-W01 Notes.md"].metadata["title"], "2026-W01 Notes")
        self.assertEqual(by_path["deep/a/b/code.md"].metadata["title"], "架空例：本当の見出し")
        self.assertEqual(by_path["empty.md"].metadata["title"], "empty")

    def test_imported_records_are_separated_from_active_ones(self):
        self.run_import()
        build_index(self.vault, self.db)
        self.assertEqual(search_notes(self.db, "草丈", "demo"), [])
        hits = search_notes(self.db, "草丈", "demo", include_candidates=True)
        self.assertEqual(len(hits), 2)
        for hit in hits:
            self.assertEqual(hit["metadata"]["status"], "candidate")
            self.assertEqual(hit["metadata"]["origin"]["kind"], "markdown_folder")
        with self.assertRaises(MemoryError):
            get_note(self.db, hits[0]["id"], "demo")

    def test_ids_are_stable_readable_and_unique(self):
        self.assertEqual(note_id("weekly/2026-W01 Notes.md"), note_id("weekly/2026-W01 Notes.md"))
        self.assertTrue(note_id("weekly/2026-W01 Notes.md").startswith("md-weekly-2026-w01-notes-"))
        self.assertRegex(note_id("観察メモ.md"), r"^md-[0-9a-f]{16}$")
        self.assertNotEqual(note_id("a/b.md"), note_id("a-b.md"))
        self.assertNotEqual(note_id("Notes.md"), note_id("notes.md"))
        self.assertLessEqual(len(note_id("x" * 300 + ".md")), 128)
        self.assertEqual(title_of("t.md", "~~~\n# fenced\n~~~\n"), "t")

    def test_reimport_keeps_unchanged_reviewed_and_edited_notes(self):
        first = self.run_import()
        ids = {Path(r).name: i for i, r in ((i, self.notes()[i].metadata["sources"][0]["locator"])
                                          for i in first["created"])}
        snapshot = tree(self.vault)
        again = self.run_import()
        self.assertEqual(sorted(again["unchanged"]), sorted(first["created"]))
        self.assertEqual(tree(self.vault), snapshot)

        observed, weekly, code = ids["観察メモ.md"], ids["2026-W01 Notes.md"], ids["code.md"]
        change(self.vault, "promote", observed, None, False)
        edited = self.vault / "20-sources" / f"{code}.md"
        edited.write_text(edited.read_text(encoding="utf-8") + "手で追記。\n", encoding="utf-8")
        (self.source / "観察メモ.md").write_text("# 架空例：圃場の観察\n\n夕方にも測った。\n", encoding="utf-8")
        (self.source / "weekly/2026-W01 Notes.md").write_text("Revised line.\n", encoding="utf-8")
        (self.source / "deep/a/b/code.md").write_text("changed upstream\n", encoding="utf-8")
        (self.source / "empty.md").unlink()

        result = self.run_import()
        # `km promote` edits the frontmatter, so the shared staging rules report the reviewed
        # note as changed in the vault and leave it alone, like a hand edit.
        self.assertEqual(result["revised"], [weekly])
        self.assertEqual(sorted(result["locally_modified"]), sorted([observed, code]))
        self.assertEqual(result["absent_from_source"], [ids["empty.md"]])
        notes = self.notes()
        self.assertEqual(notes[observed].metadata["status"], "active")
        self.assertIn("草丈を朝に測った", notes[observed].body)          # Reviewed note kept.
        self.assertIn("手で追記", notes[code].body)                      # Local edit kept.
        self.assertEqual(notes[weekly].body, "Revised line.\n")
        self.assertIn(ids["empty.md"], notes)                            # Never deleted.

    def test_files_with_frontmatter_are_reported_not_imported(self):
        write(self.source, {"already.md": "---\nid: note-x\ntitle: x\n---\nbody\n"})
        result = self.run_import()
        self.assertEqual(result["skipped_with_frontmatter"], ["already.md"])
        self.assertEqual(result["imported"], 4)

    def test_any_unusable_file_stops_the_whole_import(self):
        (self.source / "latin1.md").write_bytes("caf\xe9\n".encode("latin-1"))
        with self.assertRaisesRegex(MemoryError, "latin1.md: expected UTF-8"):
            self.run_import()
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_dry_run_writes_nothing(self):
        result = self.run_import(dry_run=True)
        self.assertEqual(len(result["created"]), 4)
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_unsafe_layouts_are_refused(self):
        with self.assertRaises(MemoryError):
            import_markdown(self.vault, self.vault, "demo")
        with self.assertRaises(MemoryError):
            import_markdown(self.root, self.vault, "demo")             # Vault inside source.
        with self.assertRaises(MemoryError):
            import_markdown(self.source, self.vault, "Not A Scope")
        for subdir in ("../out", ".hidden", "a/b", " "):
            with self.subTest(subdir=subdir), self.assertRaises(MemoryError):
                self.run_import(subdir=subdir)
        try:
            os.symlink(self.source / "empty.md", self.source / "link.md")
        except (OSError, NotImplementedError):
            return
        with self.assertRaisesRegex(MemoryError, "symlinks"):
            self.run_import()

    def test_cli_imports_and_reports_json(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = km(["import-markdown", "--source", str(self.source), "--vault", str(self.vault),
                       "--scope", "demo", "--subdir", "30-markdown"])
        self.assertEqual(code, 0)
        result = json.loads(stdout.getvalue())
        self.assertEqual((result["subdir"], len(result["created"])), ("30-markdown", 4))
        self.assertTrue((self.vault / "30-markdown").is_dir())
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(km(["import-markdown", "--source", str(self.vault), "--vault",
                                 str(self.vault), "--scope", "demo"]), 2)
        self.assertIn("error", json.loads(stderr.getvalue()))


if __name__ == "__main__":
    unittest.main()
