import argparse
import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

from knowledge_memory.audit import ENV, AuditedTools, AuditLog, resolve_path
from knowledge_memory.core import MemoryError, build_index
from knowledge_memory.mcp_server import BoundedMemoryTools, MemoryTools, build_adapter

FIXTURE = Path(__file__).resolve().parents[1] / 'examples/context-vault'
# Distinctive words that occur in the synthetic fixture, so the searches return records.
QUERY = '線形'
GOAL = '収量予測の見直しを再開する'


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class AuditLogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vault = self.root / 'vault'
        shutil.copytree(FIXTURE, self.vault)
        self.db = self.root / 'index.sqlite3'
        build_index(self.vault, self.db)
        self.log = self.root / 'audit' / 'mcp-access.jsonl'

    def args(self, **overrides):
        values = dict(vault=self.vault, db=self.db, scope='demo', include_candidates=False,
                      serialized=False, bounded=False, response_max_chars=12000,
                      response_max_bytes=24000, audit_log=None)
        values.update(overrides)
        return argparse.Namespace(**values)

    def lines(self):
        return [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()]

    def test_disabled_by_default_writes_nothing(self):
        adapter = build_adapter(self.args(), environ={})
        self.assertIsInstance(adapter, MemoryTools)
        adapter.call('search_memory', {'query': QUERY})
        adapter.call('build_context', {'goal': GOAL, 'query': QUERY})
        self.assertFalse(self.log.exists())
        self.assertFalse(self.log.parent.exists())
        self.assertIsNone(resolve_path(None, {ENV: '  '}))

    def test_enabled_by_option_or_environment(self):
        for args, environ in ((self.args(audit_log=self.log), {}),
                              (self.args(), {ENV: str(self.log)})):
            with self.subTest(environ=bool(environ)):
                self.log.unlink(missing_ok=True)
                adapter = build_adapter(args, environ=environ)
                self.assertIsInstance(adapter, AuditedTools)
                self.assertTrue(self.log.exists())
                self.assertEqual(self.lines(), [])  # Opening at startup writes no entry.
                adapter.call('search_memory', {'query': QUERY})
                self.assertEqual(len(self.lines()), 1)

    def test_entries_record_returned_ids_and_query_hashes_only(self):
        adapter = build_adapter(self.args(audit_log=self.log), environ={})
        hits = adapter.call('search_memory', {'query': QUERY, 'limit': 5})
        self.assertTrue(hits)
        note = adapter.call('get_memory', {'identifier': hits[0]['id']})
        context = adapter.call('build_context', {'goal': GOAL, 'query': QUERY, 'budget': 15000})
        self.assertTrue(context['records'])
        search, get, built = self.lines()

        self.assertEqual(search['tool'], 'search_memory')
        self.assertEqual(search['record_ids'], [h['id'] for h in hits])
        self.assertEqual(search['query_sha256'], {'query': digest(QUERY)})
        self.assertEqual(get['record_ids'], [note['id']])
        self.assertEqual(get['query_sha256'], {})
        self.assertEqual(built['record_ids'], context['records'])
        self.assertEqual(built['query_sha256'], {'goal': digest(GOAL), 'query': digest(QUERY)})
        for entry in (search, get, built):
            self.assertEqual(set(entry), {'version', 'time', 'tool', 'scope', 'outcome',
                                          'record_ids', 'query_sha256'})
            self.assertEqual((entry['version'], entry['scope'], entry['outcome']), (1, 'demo', 'ok'))
            self.assertTrue(entry['time'].endswith('+00:00'))

        raw = self.log.read_text(encoding='utf-8')
        for text in (QUERY, GOAL, json.dumps(QUERY, ensure_ascii=True)[1:-1]):
            self.assertNotIn(text, raw)

    def test_refused_calls_are_logged_without_their_text(self):
        adapter = build_adapter(self.args(audit_log=self.log), environ={})
        secret = 'audit-should-never-see-this-text'
        with self.assertRaises(MemoryError):
            adapter.call('search_memory', {'query': secret, 'limit': 0})
        with self.assertRaises(MemoryError):
            adapter.call('shell', {'command': secret})
        refused, unknown = self.lines()
        self.assertEqual((refused['outcome'], refused['record_ids']), ('error', []))
        self.assertEqual(refused['query_sha256'], {'query': digest(secret)})
        self.assertEqual((unknown['tool'], unknown['query_sha256']), ('unknown', {}))
        self.assertNotIn(secret, self.log.read_text(encoding='utf-8'))
        self.assertNotIn('shell', self.log.read_text(encoding='utf-8'))

    def test_bounded_tools_record_returned_ids(self):
        adapter = build_adapter(self.args(audit_log=self.log, bounded=True), environ={})
        self.assertIsInstance(adapter.adapter, BoundedMemoryTools)
        self.assertEqual(adapter.tool_names, adapter.adapter.tool_names)
        self.assertIsNotNone(adapter.response_limit)
        hits = adapter.call('search_memory_bounded', {'query': QUERY})
        chunk = adapter.call('get_memory_chunk', {'identifier': hits['records'][0]['id']})
        context = adapter.call('build_context_bounded', {'goal': GOAL, 'query': QUERY})
        search, get, built = self.lines()
        self.assertEqual(search['record_ids'], [r['id'] for r in hits['records']])
        self.assertEqual(get['record_ids'], [chunk['id']])
        self.assertEqual(built['record_ids'], context['records'])
        self.assertNotIn(QUERY, self.log.read_text(encoding='utf-8'))

    def test_appends_across_restarts_with_private_permissions(self):
        build_adapter(self.args(audit_log=self.log), environ={}).call('search_memory', {'query': QUERY})
        build_adapter(self.args(audit_log=self.log), environ={}).call('search_memory', {'query': QUERY})
        self.assertEqual(len(self.lines()), 2)
        if os.name == 'posix':
            self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)

    def test_log_inside_vault_symlink_or_directory_is_refused(self):
        with self.assertRaises(MemoryError):
            AuditLog(self.vault / 'access.jsonl', self.vault)
        self.assertFalse((self.vault / 'access.jsonl').exists())
        target = self.root / 'real.jsonl'
        target.write_text('')
        link = self.root / 'link.jsonl'
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            link = None
        if link is not None:
            with self.assertRaises(MemoryError):
                AuditLog(link, self.vault)
        with self.assertRaises(MemoryError):
            AuditLog(self.root, self.vault)

    def test_a_call_whose_entry_cannot_be_written_is_withheld(self):
        adapter = build_adapter(self.args(audit_log=self.log), environ={})
        self.log.unlink()
        self.log.mkdir()
        with self.assertRaisesRegex(MemoryError, 'response withheld'):
            adapter.call('search_memory', {'query': QUERY})

    @unittest.skipUnless(importlib.util.find_spec('mcp'), 'install the mcp extra for protocol test')
    def test_real_sdk_stdio_logs_only_when_enabled(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def run(environ):
            parameters = StdioServerParameters(command=sys.executable, env=environ, args=[
                '-m', 'knowledge_memory.mcp_server', '--vault', str(self.vault),
                '--db', str(self.db), '--scope', 'demo'])
            async with stdio_client(parameters) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool('search_memory', {'query': QUERY})
                    self.assertFalse(result.isError)
                    return [r['id'] for r in json.loads(result.content[0].text)]

        base = {k: v for k, v in os.environ.items() if k != ENV}
        asyncio.run(asyncio.wait_for(run(base), timeout=30))
        self.assertFalse(self.log.exists())
        ids = asyncio.run(asyncio.wait_for(run(dict(base, **{ENV: str(self.log)})), timeout=30))
        (entry,) = self.lines()
        self.assertEqual((entry['tool'], entry['record_ids']), ('search_memory', ids))
        self.assertNotIn(QUERY, self.log.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
