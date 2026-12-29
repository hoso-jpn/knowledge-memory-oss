"""index-manual: a hand-edited vault rebuilt under the lock its serialized readers share."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

from knowledge_memory.core import MemoryError, build_index
from knowledge_memory.mcp_server import BoundedMemoryTools
from knowledge_memory.runtime import SerializedTools, index_manual, runtime_lock
from knowledge_memory.sync import GUARD, SELECTIONS


class ManualIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name); self.vault = self.root / 'vault'
        (self.vault / '20-sources').mkdir(parents=True)
        self.db = self.root / 'index' / 'personal.sqlite3'
        self.lock = self.vault / '.km-runtime.lock'
        self.write('first', '手動で管理する記録の本文。')
        self.write('second', '別の手動記録の本文。')

    def write(self, identifier, body, **overrides):
        metadata = dict(id=identifier, title=identifier, kind='note', status='candidate',
                        scope='personal', claim_kind='source_report', updated='2026-10-16',
                        sources=[{'ref': 'fixture:manual', 'locator': 'summary'}])
        metadata.update(overrides)
        path = self.vault / '20-sources' / f'{identifier}.md'
        path.write_text('---\n' + yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False)
                        + '---\n' + body, encoding='utf-8')
        return path

    def reader(self):
        return SerializedTools(BoundedMemoryTools(self.vault, self.db, 'personal', True))

    def vault_files(self):
        return sorted(p.relative_to(self.vault).as_posix() for p in self.vault.rglob('*'))

    def cli(self, *args):
        return subprocess.run([sys.executable, '-m', 'knowledge_memory.runtime', 'index-manual',
                               '--vault', str(self.vault), '--database', str(self.db),
                               '--scope', 'personal', *args], capture_output=True, text=True)

    def test_refuses_without_the_lock_and_writes_nothing(self):
        before = self.vault_files()
        with self.assertRaisesRegex(MemoryError, 'create-lock'):
            index_manual(self.vault, self.db, 'personal')
        self.assertEqual(self.vault_files(), before)
        self.assertFalse(self.db.exists())

    def test_create_lock_once_then_reuse_the_same_inode(self):
        result = index_manual(self.vault, self.db, 'personal', create_lock=True)
        self.assertEqual(result['indexed'], 2)
        inode = self.lock.stat().st_ino
        self.assertEqual(self.lock.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.lock.read_bytes(), b'')
        again = index_manual(self.vault, self.db, 'personal', create_lock=True)
        self.assertEqual((again['lock_inode'], self.lock.stat().st_ino), (inode, inode))
        # Only the notes and the lock: no ledger, registry or runtime status is invented.
        self.assertEqual(self.vault_files(), ['.km-runtime.lock', '20-sources',
                                              '20-sources/first.md', '20-sources/second.md'])

    def test_create_lock_rejects_mixed_scope_before_touching_vault(self):
        self.write('foreign', '業務内容。', scope='work')
        before = self.vault_files()
        with self.assertRaisesRegex(MemoryError, 'mixes scopes'):
            index_manual(self.vault, self.db, 'personal', create_lock=True)
        self.assertEqual(self.vault_files(), before)
        self.assertFalse(self.lock.exists())
        self.assertFalse(self.db.exists())

    def test_create_lock_rejects_unsafe_database_before_touching_vault(self):
        candidates = [self.vault / 'index.sqlite3', self.root / 'index' / 'wrong.db']
        for path in candidates:
            with self.subTest(path=path.name):
                with self.assertRaisesRegex(MemoryError, 'database must'):
                    index_manual(self.vault, path, 'personal', create_lock=True)
                self.assertFalse(self.lock.exists())
                self.assertFalse(path.exists())

    def test_create_lock_rejects_foreign_database_before_touching_vault(self):
        other = self.root / 'other-vault'
        (other / '20-sources').mkdir(parents=True)
        (other / '20-sources' / 'other.md').write_bytes(
            (self.vault / '20-sources' / 'first.md').read_bytes())
        build_index(other, self.db)
        before = self.db.read_bytes()
        with self.assertRaisesRegex(MemoryError, 'another vault'):
            index_manual(self.vault, self.db, 'personal', create_lock=True)
        self.assertFalse(self.lock.exists())
        self.assertEqual(self.db.read_bytes(), before)

    def test_edit_makes_the_reader_refuse_until_reindexed(self):
        index_manual(self.vault, self.db, 'personal', create_lock=True)
        tools = self.reader()
        old = tools.call('get_memory_chunk', {'identifier': 'first'})
        self.write('first', '編集後の本文。')
        with self.assertRaisesRegex(MemoryError, 'rebuild the index'):
            tools.call('search_memory_bounded', {'query': '本文'})
        index_manual(self.vault, self.db, 'personal')
        new = tools.call('get_memory_chunk', {'identifier': 'first'})
        self.assertNotEqual(new['sha256'], old['sha256'])
        self.assertTrue(new['content'].endswith('編集後の本文。'))
        stale_cursor = old['sha256'] + '.1'
        with self.assertRaisesRegex(MemoryError, 'search again'):
            tools.call('get_memory_chunk', {'identifier': 'first', 'cursor': stale_cursor})

    def test_a_busy_reader_blocks_the_rebuild_and_keeps_the_index(self):
        index_manual(self.vault, self.db, 'personal', create_lock=True)
        self.write('second', '読み取り中の編集。')
        indexed = self.db.read_bytes()
        with runtime_lock(self.vault):
            with self.assertRaisesRegex(MemoryError, 'busy'):
                index_manual(self.vault, self.db, 'personal')
            result = self.cli()
        self.assertEqual(result.returncode, 2)
        self.assertIn('busy', result.stderr)
        self.assertEqual(self.db.read_bytes(), indexed)
        self.assertEqual(self.cli().returncode, 0)
        self.assertEqual(json.loads(self.cli().stdout)['indexed'], 2)

    def test_a_rebuild_makes_a_serialized_reader_busy_in_another_process(self):
        index_manual(self.vault, self.db, 'personal', create_lock=True)
        code = ('import sys\nfrom pathlib import Path\n'
                'from knowledge_memory.mcp_server import BoundedMemoryTools\n'
                'from knowledge_memory.runtime import SerializedTools\n'
                "SerializedTools(BoundedMemoryTools(Path(sys.argv[1]), Path(sys.argv[2]), 'personal', True))"
                ".call('search_memory_bounded', {'query': '本文'})")
        reader = [sys.executable, '-c', code, str(self.vault), str(self.db)]
        with runtime_lock(self.vault):  # The same lock index_manual takes while rebuilding.
            blocked = subprocess.run(reader, capture_output=True, text=True)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn('busy', blocked.stderr)
        self.assertEqual(subprocess.run(reader, capture_output=True).returncode, 0)

    @unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0, 'root ignores file modes')
    def test_reader_without_write_access_shares_the_writer_lock(self):
        index_manual(self.vault, self.db, 'personal', create_lock=True)
        tools = self.reader()
        with runtime_lock(self.vault):
            self.lock.chmod(0o400)  # The reader can only open the inode read-only.
            self.addCleanup(self.lock.chmod, 0o600)
            with self.assertRaisesRegex(MemoryError, 'busy'):
                tools.call('search_memory_bounded', {'query': '本文'})
        self.assertTrue(tools.call('search_memory_bounded', {'query': '本文'})['records'])

    def test_refuses_a_sync_managed_vault(self):
        for name in (GUARD, SELECTIONS, '.km-sync.lock'):
            with self.subTest(name=name):
                (self.vault / name).write_text('{}')
                before = self.vault_files()
                with self.assertRaisesRegex(MemoryError, 'sync-index'):
                    index_manual(self.vault, self.db, 'personal', create_lock=True)
                self.assertEqual(self.vault_files(), before)
                (self.vault / name).unlink()
        self.assertFalse(self.db.exists())

    def test_refuses_to_replace_another_vaults_index_or_a_foreign_file(self):
        other = self.root / 'other'
        (other / '20-sources').mkdir(parents=True)
        (other / '20-sources' / 'x.md').write_bytes((self.vault / '20-sources' / 'first.md').read_bytes())
        self.db.parent.mkdir()
        build_index(other, self.db)
        foreign = self.db.read_bytes()
        with self.assertRaisesRegex(MemoryError, 'another vault'):
            index_manual(self.vault, self.db, 'personal', create_lock=True)
        self.assertEqual(self.db.read_bytes(), foreign)
        self.db.write_bytes(b'not an index')
        with self.assertRaisesRegex(MemoryError, 'not a knowledge-memory index'):
            index_manual(self.vault, self.db, 'personal')
        self.assertEqual(self.db.read_bytes(), b'not an index')

    def test_mixed_scope_keeps_the_previous_index(self):
        index_manual(self.vault, self.db, 'personal', create_lock=True)
        indexed = self.db.read_bytes()
        self.write('work-note', '業務の記録。', scope='work')
        with self.assertRaisesRegex(MemoryError, 'mixes scopes'):
            index_manual(self.vault, self.db, 'personal')
        self.assertEqual(self.db.read_bytes(), indexed)
        with self.assertRaisesRegex(MemoryError, 'invalid scope'):
            index_manual(self.vault, self.db, '../personal')

    def test_lock_symlink_is_neither_followed_nor_replaced(self):
        target = self.root / 'elsewhere'
        target.write_bytes(b'keep')
        self.lock.symlink_to(target)
        # Preflight validates the vault and may reject the symlink before lock-specific checks.
        with self.assertRaisesRegex(MemoryError, 'symlink|create-lock'):
            index_manual(self.vault, self.db, 'personal', create_lock=True)
        self.assertTrue(self.lock.is_symlink())
        self.assertEqual(target.read_bytes(), b'keep')
        self.assertFalse(self.db.exists())


if __name__ == '__main__':
    unittest.main()
