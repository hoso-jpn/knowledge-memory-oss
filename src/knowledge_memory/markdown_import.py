"""Import a folder of plain Markdown files (no frontmatter) as candidate snapshots.

The folder stays the original and is only read. Each file becomes one candidate note in the
vault with generated metadata: a stable ID from the file's relative path, a title from its
first `# ` heading or its file name, and an origin block recording which file it came from,
its digest and when it was read. The note body is the file's text, unchanged. Nothing is
promoted: every imported note is `status: candidate` until a person reviews it.
"""

from __future__ import annotations

import os
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from .core import ID, MAX_NOTE_BYTES, MemoryError, parse_note
from .staging import digest, finalize, plan, write_all

ORIGIN_KIND = "markdown_folder"
RENDER_VERSION = "markdown/1"
PREFIX = "md-"
HEADING = re.compile(r"^#[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
UNSAFE = re.compile(r"[^a-z0-9]+")
MAX_FILES = 20_000


def scan(source: Path) -> dict[str, bytes]:
    """Every visible .md file under source, keyed by its NFC relative POSIX path."""
    root = source.resolve()
    if not root.is_dir():
        raise MemoryError("source folder is unavailable")
    found = {}
    for folder, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in dirs + files:
            if (Path(folder) / name).is_symlink():
                raise MemoryError(f"symlinks are not allowed in the source folder: "
                                  f"{(Path(folder) / name).relative_to(root).as_posix()}")
        for name in sorted(files):
            if name.startswith(".") or not name.endswith(".md"):
                continue
            path = Path(folder) / name
            relative = unicodedata.normalize("NFC", path.relative_to(root).as_posix())
            if relative in found:
                raise MemoryError(f"two files normalise to the same path: {relative}")
            found[relative] = path.read_bytes() if path.stat().st_size <= MAX_NOTE_BYTES else None
            if len(found) > MAX_FILES:
                raise MemoryError(f"source folder holds more than {MAX_FILES} Markdown files")
    return found


def note_id(relative: str) -> str:
    """Stable per relative path: a readable ASCII part plus a digest that keeps it unique."""
    stem = relative[:-len(".md")]
    slug = UNSAFE.sub("-", stem.lower()).strip("-")[:60].strip("-")
    tag = digest(relative.encode("utf-8"))[:16]
    identifier = f"{PREFIX}{slug}-{tag}" if slug else f"{PREFIX}{tag}"
    if not ID.fullmatch(identifier):
        raise MemoryError(f"{relative}: could not derive a record id")
    return identifier


def title_of(relative: str, text: str) -> str:
    """The first level-1 ATX heading outside fenced code, else the file name."""
    fence = None
    for line in text.splitlines():
        stripped = line.strip()
        marker = stripped[:3]
        if marker in ("```", "~~~"):
            fence = None if fence == marker else (fence or marker)
            continue
        if fence is None:
            found = HEADING.match(line)
            if found and found.group(1).strip():
                return " ".join(found.group(1).split())
    name = Path(relative).stem.strip()
    return " ".join(name.split()) or relative


def has_frontmatter(text: str) -> bool:
    lines = text.splitlines()
    return bool(lines) and lines[0].strip() == "---"


def build_note(relative, raw, scope, retrieved_at):
    if raw is None:
        raise MemoryError(f"{relative}: file exceeds {MAX_NOTE_BYTES} bytes")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise MemoryError(f"{relative}: expected UTF-8") from exc
    if "\x00" in text:
        raise MemoryError(f"{relative}: file contains NUL characters")
    identifier = note_id(relative)
    meta = {
        "id": identifier,
        "title": title_of(relative, text),
        "kind": "source",
        "status": "candidate",
        "scope": scope,
        "claim_kind": "source_report",
        "updated": retrieved_at[:10],
        "sources": [{"ref": f"markdown-file:{relative}", "locator": relative}],
        "origin": {
            "kind": ORIGIN_KIND,
            "record_id": digest(relative.encode("utf-8")),
            "content_sha256": digest(raw),
            "retrieved_at": retrieved_at,
            "source_file": Path(relative).name,
            "render_settings": RENDER_VERSION,
        },
    }
    body = text if text.endswith("\n") or not text else text + "\n"
    note = finalize(meta, body)
    if len(note.encode("utf-8")) > MAX_NOTE_BYTES:
        raise MemoryError(f"{relative}: note would exceed {MAX_NOTE_BYTES} bytes")
    parse_note(relative, note.encode("utf-8"))   # Reject before writing anything.
    return identifier, note


def import_markdown(source: Path, vault: Path, scope: str, subdir: str = "20-sources",
                    dry_run: bool = False) -> dict:
    """Import every frontmatter-less file, or nothing. Unchanged files leave notes untouched."""
    if not isinstance(scope, str) or not ID.fullmatch(scope):
        raise MemoryError("an explicit scope is required")
    if os.sep in subdir or (os.altsep and os.altsep in subdir) or subdir.startswith(".") \
            or not subdir.strip():
        raise MemoryError("subdir must be a single plain directory name")
    source_root, vault_root = source.resolve(), vault.resolve()
    if source_root.is_relative_to(vault_root) or vault_root.is_relative_to(source_root):
        raise MemoryError("the source folder and the vault must not contain each other")
    target = vault / subdir

    files = scan(source)
    retrieved_at = datetime.now(timezone.utc).isoformat()
    built, by_path, with_frontmatter, problems = {}, {}, [], []
    for relative, raw in sorted(files.items()):
        if raw is not None and has_frontmatter(raw.decode("utf-8-sig", errors="replace")):
            with_frontmatter.append(relative)
            continue
        try:
            identifier, note = build_note(relative, raw, scope, retrieved_at)
        except MemoryError as exc:
            problems.append(str(exc))
            continue
        if identifier in built:
            problems.append(f"{relative}: record id {identifier} is already used by {by_path[identifier]}")
            continue
        built[identifier], by_path[identifier] = note, relative
    if problems:
        raise MemoryError("nothing was imported; fix these files first: " + "; ".join(problems))

    groups = plan(target, built, scope)
    existing = {p.stem for p in target.glob(f"{PREFIX}*.md")} if target.is_dir() else set()
    if not dry_run:
        write_all([(target / f"{i}.md", built[i]) for i in groups["created"] + groups["revised"]])
    return {"source_files": len(files), "scope": scope, "subdir": subdir, "dry_run": dry_run,
            "imported": len(built), "skipped_with_frontmatter": with_frontmatter, **groups,
            "absent_from_source": sorted(existing - built.keys())}
