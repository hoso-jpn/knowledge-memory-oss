"""Explicit lifecycle commands, against a synthetic temporary vault."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from knowledge_memory.core import MemoryError, build_index, load_vault, search_notes
from knowledge_memory.lifecycle import change

SOURCE = "sources:\n  - ref: fixture:lifecycle\n    locator: synthetic\n"


def note(identifier, status="active", scope="demo", sources=SOURCE, extra="", body="本文。\n",
         updated="'2026-09-21'"):
    return (f"---\nid: {identifier}\ntitle: {identifier}\nkind: note\nstatus: {status}\n"
            f"scope: {scope}\nclaim_kind: user_statement\nupdated: {updated}\n{sources}{extra}"
            f"---\n{body}")


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name) / "vault"
        self.vault.mkdir()

    def write(self, identifier, text=None, **kwargs):
        path = self.vault / f"{identifier}.md"
        path.write_bytes((text or note(identifier, **kwargs)).encode())
        return path

    def changed_lines(self, before: bytes, after: bytes):
        old, new = before.decode().splitlines(), after.decode().splitlines()
        self.assertEqual(len(old), len(new))
        return {o.split(":")[0] for o, n in zip(old, new) if o != n}

    def test_promote_changes_only_status_and_updated(self):
        path = self.write("draft", status="candidate", body="本文は  そのまま\n\n残す。\n")
        before = path.read_bytes()
        result = change(self.vault, "promote", "draft")
        after = path.read_bytes()
        self.assertEqual((result["status_before"], result["status_after"]), ("candidate", "active"))
        self.assertTrue(result["reindex_required"])
        self.assertEqual(self.changed_lines(before, after), {"status", "updated"})
        self.assertTrue(after.endswith(b"---\n\xe6\x9c\xac\xe6\x96\x87\xe3\x81\xaf  "
                                       + "そのまま\n\n残す。\n".encode()))
        self.assertEqual(load_vault(self.vault)[0].metadata["status"], "active")

    def test_promote_keeps_a_date_style_updated_as_a_date(self):
        for written in ("'2026-09-21'", "2026-09-21"):   # quoted string and YAML date
            with self.subTest(updated=written):
                self.write("draft", status="candidate", updated=written)
                change(self.vault, "promote", "draft")
                self.assertEqual(len(load_vault(self.vault)[0].metadata["updated"]), 10)
        self.write("draft", status="candidate", updated="2026-09-21T09:00:00+09:00")
        change(self.vault, "promote", "draft")
        self.assertGreater(len(load_vault(self.vault)[0].metadata["updated"]), 10)

    def test_promote_without_a_source_is_refused_and_writes_nothing(self):
        path = self.write("bare", status="candidate", sources="sources: []\n")
        before = path.read_bytes()
        with self.assertRaisesRegex(MemoryError, "active notes require a source reference"):
            change(self.vault, "promote", "bare")
        self.assertEqual(path.read_bytes(), before)

    def test_transitions_outside_the_allowed_set_are_refused(self):
        self.write("live")
        self.write("gone", status="retracted")
        cases = [("promote", "live"), ("promote", "gone"), ("retract", "gone")]
        for action, identifier in cases:
            with self.subTest(action=action, identifier=identifier):
                with self.assertRaisesRegex(MemoryError, "needs a record in status"):
                    change(self.vault, action, identifier)
        with self.assertRaisesRegex(MemoryError, "not in the vault"):
            change(self.vault, "retract", "missing")

    def test_retract_removes_the_record_from_normal_search(self):
        self.write("live", body="撤回する記録。\n")
        change(self.vault, "retract", "live")
        db = Path(self.temp.name) / "index.sqlite3"
        build_index(self.vault, db)
        self.assertEqual(search_notes(db, "撤回する", "demo"), [])
        self.assertEqual([r["id"] for r in search_notes(db, "撤回する", "demo", include_history=True)],
                         ["live"])

    def test_supersede_handles_each_list_style(self):
        styles = {
            "absent": "",
            "flow-empty": "supersedes: []\n",
            "flow-items": "supersedes: [older]\n",
            "block": "supersedes:\n- older\n",
            "block-indented": "supersedes:\n  - older\n",
        }
        for name, extra in styles.items():
            with self.subTest(style=name):
                for path in self.vault.glob("*.md"):
                    path.unlink()
                if "older" in extra:
                    self.write("older", status="superseded")
                self.write("old")
                new = self.write("new", extra=extra)
                before = new.read_bytes()
                change(self.vault, "supersede", "old", by="new")
                notes = {n.metadata["id"]: n.metadata for n in load_vault(self.vault)}
                self.assertEqual(notes["old"]["status"], "superseded")
                expected = ["older", "old"] if "older" in extra else ["old"]
                self.assertEqual(notes["new"]["supersedes"], expected)
                self.assertEqual(notes["new"]["status"], "active")
                after = new.read_bytes()
                self.assertEqual(after.split(b"---\n")[2], before.split(b"---\n")[2])

    def test_supersede_refusals(self):
        self.write("old")
        self.write("draft", status="candidate")
        self.write("elsewhere", scope="other")
        self.write("linked", extra="supersedes: [prior]\n")
        self.write("prior", status="superseded")
        cases = [("draft", "must be active"), ("elsewhere", "same scope"), ("old", "itself"),
                 ("missing", "not in the vault")]
        for by, message in cases:
            with self.subTest(by=by):
                with self.assertRaisesRegex(MemoryError, message):
                    change(self.vault, "supersede", "old", by=by)
        with self.assertRaisesRegex(MemoryError, "needs a record in status"):
            change(self.vault, "supersede", "prior", by="linked")
        with self.assertRaisesRegex(MemoryError, "--by is required"):
            change(self.vault, "supersede", "old")
        with self.assertRaisesRegex(MemoryError, "--by is required"):
            change(self.vault, "promote", "draft", by="old")

    def test_dry_run_reports_a_diff_and_writes_nothing(self):
        old, new = self.write("old"), self.write("new")
        before = (old.read_bytes(), new.read_bytes())
        result = change(self.vault, "supersede", "old", by="new", dry_run=True)
        self.assertEqual((old.read_bytes(), new.read_bytes()), before)
        self.assertFalse(result["reindex_required"])
        self.assertIn("-status: active\n+status: superseded", result["diff"])
        self.assertIn("+supersedes: [old]", result["diff"])
        self.assertEqual(len(result["files"]), 2)

    def test_crlf_line_endings_and_bom_are_preserved(self):
        text = "﻿" + note("draft", status="candidate").replace("\n", "\r\n")
        path = self.vault / "draft.md"
        path.write_bytes(text.encode())
        change(self.vault, "promote", "draft")
        after = path.read_bytes()
        self.assertTrue(after.startswith(b"\xef\xbb\xbf---\r\n"))
        self.assertNotIn(b"\n", after.replace(b"\r\n", b""))
        self.assertIn(b"status: active\r\n", after)

    def test_an_unusual_list_is_left_for_a_human(self):
        self.write("old")
        self.write("new", extra="supersedes: !!seq []\n")
        with self.assertRaisesRegex(MemoryError, "edit it by hand"):
            change(self.vault, "supersede", "old", by="new")

    def test_command_line(self):
        self.write("draft", status="candidate")
        run = lambda *args: subprocess.run([sys.executable, "-m", "knowledge_memory", *args],
                                           capture_output=True, text=True)
        done = run("promote", "--vault", str(self.vault), "--id", "draft")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["status_after"], "active")
        done = run("promote", "--vault", str(self.vault), "--id", "draft")
        self.assertEqual(done.returncode, 2)
        self.assertIn("needs a record in status", json.loads(done.stderr)["error"])


if __name__ == "__main__":
    unittest.main()
