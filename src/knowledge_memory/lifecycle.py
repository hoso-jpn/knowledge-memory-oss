"""Explicit, human-run lifecycle changes: promote, retract and supersede.

Each command edits only the frontmatter lines it is about (`status`, `updated` and, for
supersede, `supersedes`). The body, every other field and the file's formatting are kept
byte for byte. The whole vault is validated with the edits applied before anything is
written, and every file of one command is written together or not at all.

Nothing here runs on its own: there is no automatic promotion, and the MCP server cannot
call these functions. The search index is not touched; rebuild it with `km index`.
"""

from __future__ import annotations

import codecs
import difflib
import hashlib
import re
from datetime import datetime
from pathlib import Path

from .core import ID, MemoryError, Note, load_files, snapshot
from .staging import write_all

TRANSITIONS = {
    "promote": ({"candidate"}, "active"),
    "retract": ({"active", "candidate"}, "retracted"),
    "supersede": ({"active"}, "superseded"),
}
BOM = codecs.BOM_UTF8.decode()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _split(text: str, path: str) -> tuple[str, list[str], str]:
    """(BOM, frontmatter lines including both fences, body)."""
    bom = BOM if text.startswith(BOM) else ""
    lines = text[len(bom):].splitlines(keepends=True)
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if not lines or lines[0].strip() != "---" or end is None:
        raise MemoryError(f"{path}: YAML frontmatter required")
    return bom, lines[:end + 1], "".join(lines[end + 1:])


def _newline(line: str) -> str:
    return line[len(line.rstrip("\r\n")):] or "\n"


def _top_level(front: list[str], key: str) -> list[int]:
    pattern = re.compile(rf"{re.escape(key)}:(?:[ \t].*)?\r?\n?\Z")
    return [i for i, line in enumerate(front[1:-1], 1) if pattern.match(line)]


def _set_scalar(front: list[str], key: str, value: str, path: str) -> None:
    found = _top_level(front, key)
    if len(found) != 1:
        raise MemoryError(f"{path}: cannot find a single top-level `{key}:` line; edit it by hand")
    line = front[found[0]]
    front[found[0]] = f"{key}: {value}{_newline(line)}"


def _add_to_list(front: list[str], key: str, item: str, path: str) -> None:
    """Append an identifier to a top-level list written in flow or block style."""
    found = _top_level(front, key)
    if len(found) > 1:
        raise MemoryError(f"{path}: `{key}` appears more than once")
    newline = _newline(front[0])
    if not found:
        front.insert(len(front) - 1, f"{key}: [{item}]{newline}")
        return
    index = found[0]
    line = front[index]
    value = line.rstrip("\r\n")[len(key) + 1:].strip()
    flow = re.fullmatch(r"\[([^\[\]{}#'\"]*)\]", value)
    if flow:
        items = [v.strip() for v in flow.group(1).split(",") if v.strip()]
        front[index] = f"{key}: [{', '.join(items + [item])}]{_newline(line)}"
        return
    if value == "":
        block = index + 1
        indent = None
        while block < len(front) - 1:
            match = re.match(r"([ \t]*)- ", front[block])
            if not match or (indent is not None and match.group(1) != indent):
                break
            indent = match.group(1)
            block += 1
        if indent is not None:
            front.insert(block, f"{indent}- {item}{_newline(front[block - 1])}")
            return
    raise MemoryError(f"{path}: cannot add to `{key}` safely; edit it by hand")


def _stamp(previous) -> str:
    """Keep the style of the existing `updated`: a date stays a date."""
    now = datetime.now().astimezone()
    if isinstance(previous, str) and len(previous) == 10:
        return f"'{now.date().isoformat()}'"
    return f"'{now.isoformat(timespec='seconds')}'"


def change(vault: Path, action: str, identifier: str, by: str | None = None,
           dry_run: bool = False) -> dict:
    if action not in TRANSITIONS:
        raise MemoryError(f"unknown lifecycle action: {action}")
    for value in (identifier, by):
        if value is not None and (not isinstance(value, str) or not ID.fullmatch(value)):
            raise MemoryError("record identifiers must be stable lowercase identifiers")
    if (action == "supersede") != (by is not None):
        raise MemoryError("--by is required for supersede and only for supersede")

    files = snapshot(vault)
    notes = {note.metadata["id"]: note for note in load_files(files)}
    note = notes.get(identifier)
    if note is None:
        raise MemoryError(f"record {identifier!r} is not in the vault")
    allowed, target_status = TRANSITIONS[action]
    status = note.metadata["status"]
    if status not in allowed:
        raise MemoryError(f"{action} needs a record in status {sorted(allowed)}; "
                          f"{identifier!r} is {status!r}")

    edits: dict[str, str] = {}

    def edit(target: Note, apply) -> None:
        # Decoded without stripping a BOM, so the file is written back exactly as it was.
        text = edits.get(target.path, files[target.path].decode("utf-8"))
        bom, front, body = _split(text, target.path)
        apply(front, target)
        edits[target.path] = bom + "".join(front) + body

    def set_status(front, target, new_status=target_status):
        _set_scalar(front, "status", new_status, target.path)
        _set_scalar(front, "updated", _stamp(target.metadata["updated"]), target.path)

    edit(note, set_status)
    if action == "supersede":
        replacement = notes.get(by)
        if replacement is None:
            raise MemoryError(f"record {by!r} is not in the vault")
        if by == identifier:
            raise MemoryError("a record cannot supersede itself")
        if replacement.metadata["status"] != "active":
            raise MemoryError(f"the replacing record must be active; {by!r} is "
                              f"{replacement.metadata['status']!r}")
        if replacement.metadata["scope"] != note.metadata["scope"]:
            raise MemoryError("the replacing record must be in the same scope")
        if identifier in replacement.metadata["supersedes"]:
            raise MemoryError(f"{by!r} already lists {identifier!r} in supersedes")

        def link(front, target):
            _add_to_list(front, "supersedes", identifier, target.path)
            _set_scalar(front, "updated", _stamp(target.metadata["updated"]), target.path)

        edit(replacement, link)

    # Validate the vault as it would be after the change, links included.
    proposed = dict(files)
    proposed.update({path: text.encode() for path, text in edits.items()})
    load_files(proposed)

    changes = []
    for path, text in sorted(edits.items()):
        before = files[path]
        changes.append({"path": path, "sha256_before": hashlib.sha256(before).hexdigest(),
                        "sha256_after": _sha(text)})
    result = {"action": action, "id": identifier, "by": by,
              "status_before": status, "status_after": target_status,
              "dry_run": dry_run, "files": changes, "reindex_required": not dry_run}
    if dry_run:
        result["diff"] = "".join(
            "".join(difflib.unified_diff(files[path].decode("utf-8-sig").splitlines(True),
                                         text.removeprefix(BOM).splitlines(True),
                                         fromfile=f"a/{path}", tofile=f"b/{path}"))
            for path, text in sorted(edits.items()))
        return result

    root = vault.resolve()
    for path in edits:
        if (root / path).read_bytes() != files[path]:
            raise MemoryError(f"{path} changed while the command ran; nothing was written")
    write_all([(root / path, text) for path, text in sorted(edits.items())])
    return result
