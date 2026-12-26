"""Opt-in JSONL access log for MCP reads: what was returned, never what was asked.

Each tool call appends one line with the time, the tool name, the fixed scope, the outcome,
the IDs of the records that were returned and a SHA-256 of each free-text argument (`query`,
`goal`). The text of those arguments is never written. The log is off unless the operator
passes `--audit-log` or sets KM_MCP_AUDIT_LOG at startup; a client cannot turn it on or off.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .core import MemoryError

ENV = 'KM_MCP_AUDIT_LOG'
VERSION = 1
# Free-text arguments. Only their digests are logged; IDs and numbers are not logged at all.
TEXT_ARGUMENTS = ('query', 'goal')


def resolve_path(option, environ=None) -> Path | None:
    """The log path from the command line, else from the environment; None means disabled."""
    if option is not None:
        return Path(option)
    value = (os.environ if environ is None else environ).get(ENV, '')
    return Path(value) if value.strip() else None


def query_digests(arguments) -> dict:
    if not isinstance(arguments, dict):
        return {}
    return {key: hashlib.sha256(arguments[key].encode('utf-8')).hexdigest()
            for key in TEXT_ARGUMENTS if isinstance(arguments.get(key), str)}


def returned_ids(result) -> list[str]:
    """IDs of the records a tool response carries, in response order."""
    if isinstance(result, list):                        # search_memory
        return [item['id'] for item in result]
    if not isinstance(result, dict):
        return []
    if isinstance(result.get('records'), list):         # build_context*, search_memory_bounded
        return [item if isinstance(item, str) else item['id'] for item in result['records']]
    if isinstance(result.get('id'), str):               # get_memory, get_memory_chunk
        return [result['id']]
    return []


class AuditLog:
    def __init__(self, path: Path, vault: Path):
        path = Path(path)
        if path.is_symlink():
            raise MemoryError('audit log must not be a symlink')
        resolved = path.resolve()
        if resolved.is_relative_to(Path(vault).resolve()):
            raise MemoryError('audit log must be outside the vault')
        if resolved.exists() and not resolved.is_file():
            raise MemoryError('audit log path is not a regular file')
        resolved.parent.mkdir(parents=True, exist_ok=True)
        self.path = resolved
        self._open().close()  # Fail at startup, not on the first call.

    def _open(self):
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
        return os.fdopen(os.open(self.path, flags, 0o600), 'ab')

    def write(self, entry: dict):
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n'
        try:
            with self._open() as stream:
                stream.write(line.encode('utf-8'))   # One write per line, appended.
        except OSError as exc:
            raise MemoryError('audit log could not be written; response withheld') from exc


class AuditedTools:
    """Wrap an adapter so every call is logged; a call whose log line fails is refused."""

    def __init__(self, adapter, log: AuditLog):
        self.adapter, self.log = adapter, log

    def __getattr__(self, name):
        return getattr(self.adapter, name)

    def call(self, name, arguments):
        known = name if isinstance(name, str) and name in self.adapter.tool_names else 'unknown'
        entry = {'version': VERSION, 'tool': known, 'scope': self.adapter.scope,
                 'query_sha256': query_digests(arguments)}
        try:
            result = self.adapter.call(name, arguments)
        except Exception:
            self.log.write(dict(entry, time=_now(), outcome='error', record_ids=[]))
            raise
        self.log.write(dict(entry, time=_now(), outcome='ok', record_ids=returned_ids(result)))
        return result


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')
