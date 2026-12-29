"""Synthetic host-migration checks for a managed profile (no network, no real data).

A "host move" here copies the managed vault and state to a transfer area, removes the
originals and copies them back, which is what an rsync to another machine with the
same absolute paths produces: same paths, new inodes. The index is never carried; it is
rebuilt on the target. These tests record how the existing code behaves; they do not
add migration support.
"""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

import yaml
from knowledge_memory.core import MemoryError, build_index, get_note, search_notes
from knowledge_memory.mcp_server import BoundedMemoryTools
from knowledge_memory.runtime import (STATUS, SerializedTools, read_status, reconcile,
                                      release_retry, run, runtime_lock)
from knowledge_memory.sync import GUARD, SELECTIONS
from test_data_source_sync import FakeAPI
from test_knowledge_import import CONFIG, DS_ID

FIRST, SECOND = f'{1:032x}', f'{2:032x}'


class Profile:
    """One writer's vault/index/state under a root, sharing the config and import mapping."""

    def __init__(self, root, config):
        self.root, self.config = root, config
        self.vault, self.db, self.state = root / 'vault', root / 'index.sqlite3', root / 'state'

    def run(self, api, **kwargs):
        return run(self.config, self.vault, self.db, self.state, fetch=api, **kwargs)

    def tools(self):
        return SerializedTools(BoundedMemoryTools(self.vault, self.db, 'demo', True))

    def managed_bytes(self):
        return {name: (self.vault / name).read_bytes() for name in (GUARD, SELECTIONS)}


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        inputs = self.root / 'inputs'; inputs.mkdir()
        (inputs / 'import.yaml').write_text(yaml.safe_dump(CONFIG))
        self.config = inputs / 'sync.yaml'
        self.config.write_text(yaml.safe_dump({'selection_id': 'fixture', 'scope': 'demo',
            'sources': [{'provider': 'notion', 'data_source_id': DS_ID, 'import_config': 'import.yaml'}]}))
        self.api = FakeAPI()
        self.old = Profile(self.root / 'old', self.config)

    def ready_with_one_held(self, profile):
        self.assertEqual(profile.run(self.api)['phase'], 'ready')
        self.api.members[DS_ID].remove(SECOND)
        self.api.records[SECOND]['page']['archived'] = True
        result = profile.run(self.api)
        self.assertEqual(result['source_counts']['archived'], 1)
        return result

    def move_in_place(self, profile, *, with_index=False):
        """Copy to a transfer area, delete the originals and copy back to the same paths."""
        transfer = self.root / 'transfer'
        names = ['vault', 'state'] + (['index.sqlite3'] if with_index else [])
        for name in names:
            source = profile.root / name
            if source.is_dir():
                shutil.copytree(source, transfer / name)
                shutil.rmtree(source)
            else:
                transfer.mkdir(exist_ok=True)
                shutil.copy2(source, transfer / name)
        if profile.db.exists() and not with_index:
            profile.db.unlink()
        for name in names:
            if (transfer / name).is_dir():
                shutil.copytree(transfer / name, profile.root / name)
            else:
                shutil.copy2(transfer / name, profile.root / name)
        shutil.rmtree(transfer)

    def copy_to(self, profile, name):
        target = Profile(self.root / name, self.config)
        target.root.mkdir()
        shutil.copytree(profile.vault, target.vault)
        shutil.copytree(profile.state, target.state)
        return target

    def assert_held(self, profile, identifier=SECOND):
        with self.assertRaises(MemoryError):
            get_note(profile.db, 'src-' + identifier, 'demo', True)

    # 1. same absolute paths

    def test_same_path_move_keeps_binding_ledger_registry_and_holds(self):
        before = self.ready_with_one_held(self.old)
        managed = self.old.managed_bytes()
        checkpoint = (self.old.state / 'checkpoint.json').read_bytes()
        # Keep the original lock file open across the move so its inode cannot be freed and
        # reused by the copy-back; otherwise the inequality below could fail spuriously.
        with open(self.old.vault / '.km-runtime.lock', 'rb') as original_lock:
            lock_inode = os.fstat(original_lock.fileno()).st_ino
            self.move_in_place(self.old)
            self.assertNotEqual((self.old.vault / '.km-runtime.lock').stat().st_ino, lock_inode)
        self.assertFalse(self.old.db.exists())
        self.assertEqual(self.old.managed_bytes(), managed)
        self.assertEqual((self.old.state / 'checkpoint.json').read_bytes(), checkpoint)

        self.assertEqual(build_index(self.old.vault, self.old.db), before['indexed_records'])
        self.assert_held(self.old)
        self.assertTrue(get_note(self.old.db, 'src-' + FIRST, 'demo', True))

        calls = len(self.api.calls)
        after = self.old.run(self.api)
        self.assertEqual(after['phase'], 'ready')
        self.assertEqual(after['binding'], before['binding'])
        self.assertGreater(len(self.api.calls), calls)
        self.assert_held(self.old)

    def test_state_directory_alone_can_move(self):
        """binding covers vault, database, scope and selection_id; checkpoint covers the vault."""
        before = self.old.run(self.api)
        moved = self.root / 'elsewhere' / 'state'
        shutil.copytree(self.old.state, moved); shutil.rmtree(self.old.state)
        after = run(self.config, self.old.vault, self.old.db, moved, fetch=self.api)
        self.assertEqual(after['phase'], 'ready')
        self.assertEqual(after['binding'], before['binding'])

    def test_rebuilt_index_serves_the_same_records(self):
        self.ready_with_one_held(self.old)
        tools = self.old.tools()
        before = tools.call('search_memory_bounded', {'query': '本文'})['records']
        self.move_in_place(self.old)
        build_index(self.old.vault, self.old.db)
        after = self.old.tools().call('search_memory_bounded', {'query': '本文'})['records']
        self.assertEqual([r['id'] for r in after], [r['id'] for r in before])
        self.assertEqual([r['sha256'] for r in after], [r['sha256'] for r in before])

    def test_copied_index_at_the_same_path_is_accepted(self):
        """Path equality alone lets a carried index start; a move should still rebuild the index."""
        self.ready_with_one_held(self.old)
        self.move_in_place(self.old, with_index=True)
        ids = {r['id'] for r in self.old.tools().call('search_memory_bounded', {'query': '本文'})['records']}
        self.assertEqual(ids, {'src-' + FIRST})

    # 2. changed absolute paths

    def test_changed_vault_or_database_path_is_refused_before_any_request(self):
        self.ready_with_one_held(self.old)
        new = self.copy_to(self.old, 'new')
        status = (new.state / STATUS).read_bytes()
        calls = len(self.api.calls)
        with self.assertRaisesRegex(MemoryError, 'runtime state belongs to another profile'):
            new.run(self.api)
        with self.assertRaisesRegex(MemoryError, 'runtime state belongs to another profile'):
            run(self.config, self.old.vault, new.db, self.old.state, fetch=self.api)
        self.assertEqual(len(self.api.calls), calls)
        self.assertEqual((new.state / STATUS).read_bytes(), status)
        self.assertFalse(new.db.exists())

    def test_checkpoint_refuses_a_changed_vault_even_without_runtime_status(self):
        self.old.run(self.api)
        new = self.copy_to(self.old, 'new')
        (new.state / STATUS).unlink()  # synthetic: only to reach the second guard
        calls = len(self.api.calls)
        with self.assertRaisesRegex(MemoryError, 'sync state belongs to another profile'):
            new.run(self.api)
        self.assertEqual(len(self.api.calls), calls)

    def test_release_retry_refuses_a_changed_vault(self):
        self.old.run(self.api)
        new = self.copy_to(self.old, 'new')
        future = (datetime.now().astimezone() + timedelta(hours=1)).isoformat()
        with self.assertRaisesRegex(MemoryError, 'another vault'):
            release_retry(new.vault, new.state, future)

    def test_symlink_to_the_old_path_does_not_keep_the_binding(self):
        self.old.run(self.api)
        new = self.copy_to(self.old, 'new')
        alias = self.root / 'alias'; alias.mkdir()
        (alias / 'vault').symlink_to(new.vault, target_is_directory=True)
        with self.assertRaisesRegex(MemoryError, 'another profile'):
            run(self.config, alias / 'vault', new.db, new.state, fetch=self.api)

    def test_copied_index_at_a_new_path_is_refused_and_a_rebuild_keeps_holds(self):
        self.ready_with_one_held(self.old)
        new = self.copy_to(self.old, 'new')
        shutil.copy2(self.old.db, new.db)
        with self.assertRaisesRegex(MemoryError, 'index does not belong to the configured vault'):
            BoundedMemoryTools(new.vault, new.db, 'demo', True)
        new.db.unlink()
        build_index(new.vault, new.db)
        self.assert_held(new)
        ids = {r['id'] for r in new.tools().call('search_memory_bounded', {'query': '本文'})['records']}
        self.assertEqual(ids, {'src-' + FIRST})

    # 3. locks and writers

    def test_reader_and_writer_share_the_lock_after_a_same_path_move(self):
        self.old.run(self.api)
        self.move_in_place(self.old)
        build_index(self.old.vault, self.old.db)
        tools = self.old.tools()
        with runtime_lock(self.old.vault):
            with self.assertRaisesRegex(MemoryError, 'busy'):
                tools.call('search_memory_bounded', {'query': '本文'})
            with self.assertRaisesRegex(MemoryError, 'busy'):
                self.old.run(self.api)

    def test_old_and_new_writers_are_not_excluded_by_the_code(self):
        """The lock lives in each vault copy, so a second host's writer is never blocked."""
        self.old.run(self.api)
        new = self.copy_to(self.old, 'new')
        (new.state / STATUS).unlink(); (new.state / 'checkpoint.json').unlink()  # a fresh target
        with runtime_lock(self.old.vault):
            self.assertEqual(new.run(self.api)['phase'], 'ready')
        self.assertEqual(self.old.run(self.api)['phase'], 'ready')

        self.api.members[DS_ID].remove(SECOND)
        self.api.records[SECOND]['page']['archived'] = True
        self.assertEqual(new.run(self.api)['source_counts']['archived'], 1)
        self.assert_held(new)
        self.assertTrue(get_note(self.old.db, 'src-' + SECOND, 'demo', True))
        diverged = reconcile(self.config, self.old.vault, new.vault)
        self.assertFalse(diverged['reconciled'])
        self.assertEqual([r['source'] for r in diverged['would_be_served_but_held_now']],
                         ['notion:' + SECOND])

    # 4. rollback

    def backup(self, profile):
        backup = self.root / 'backup'
        shutil.copytree(profile.vault, backup / 'vault')
        shutil.copytree(profile.state, backup / 'state')
        return backup

    def restore(self, backup, profile):
        for name in ('vault', 'state'):
            shutil.rmtree(profile.root / name)
            shutil.copytree(backup / name, profile.root / name)
        profile.db.unlink(missing_ok=True)
        build_index(profile.vault, profile.db)

    def test_rollback_before_the_new_writer_syncs_restores_the_same_state(self):
        self.ready_with_one_held(self.old)
        managed = self.old.managed_bytes()
        backup = self.backup(self.old)
        new = self.copy_to(self.old, 'new')  # placed, but never run
        self.restore(backup, self.old)
        self.assertEqual(self.old.managed_bytes(), managed)
        self.assertTrue(reconcile(self.config, new.vault, self.old.vault)['reconciled'])
        self.assertEqual(self.old.run(self.api)['phase'], 'ready')
        self.assert_held(self.old)

    def test_rollback_after_the_new_writer_synced_needs_the_newer_ledger(self):
        self.old.run(self.api)
        backup = self.backup(self.old)
        self.move_in_place(self.old)  # cut over: the same paths now belong to the new host
        build_index(self.old.vault, self.old.db)
        self.api.members[DS_ID].remove(SECOND)
        self.api.records[SECOND]['page']['archived'] = True
        self.assertEqual(self.old.run(self.api)['source_counts']['archived'], 1)
        current = self.root / 'current-reference'
        shutil.copytree(self.old.vault, current)

        self.restore(backup, self.old)  # a plain restore of the pre-cutover backup
        self.assertTrue(get_note(self.old.db, 'src-' + SECOND, 'demo', True))  # stale content served
        stale = reconcile(self.config, self.old.vault, current)
        self.assertFalse(stale['reconciled'])
        self.assertEqual([r['source'] for r in stale['would_be_served_but_held_now']],
                         ['notion:' + SECOND])
        self.assertEqual(self.old.run(self.api)['phase'], 'ready')
        self.assert_held(self.old)

    # 5. status that survives a move

    def test_interrupted_flag_describes_the_immediately_previous_attempt(self):
        self.old.run(self.api)
        status = read_status(self.old.state); status['phase'] = 'sync'
        (self.old.state / STATUS).write_text(json.dumps(status))
        recovered = self.old.run(self.api)
        self.assertEqual(recovered['phase'], 'ready')
        self.assertTrue(recovered['previous_attempt_interrupted'])
        self.assertEqual(recovered['consecutive_failures'], 0)
        later = self.old.run(self.api)
        self.assertEqual(later['phase'], 'ready')
        self.assertFalse(later['previous_attempt_interrupted'])
        self.assertEqual(later['consecutive_failures'], 0)


if __name__ == '__main__':
    unittest.main()
