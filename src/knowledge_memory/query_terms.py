"""Split a natural-language question into literal search terms without a model or dictionary.

The rules are deliberately small and deterministic so that the same question always yields
the same terms, and so that an evaluation can attribute a change to them:

- Normalize as the index does (NFKC, casefold, collapsed whitespace).
- Split at punctuation, then at changes of script. Hiragana runs are dropped: in questions
  they are mostly particles and inflections (の, を, について, したい).
- Adjacent kanji/katakana runs form one compound (データ分析). A compound made of several
  runs also contributes each run of two or more characters. A pure-kanji compound of even
  length four or more also contributes its two-character pieces (収量予測 -> 収量, 予測);
  odd lengths are kept whole because the split point is ambiguous.
- Latin/digit words are kept, minus a short list of English function words. A phrase of
  several words is kept as well as its words.
- Terms shorter than two characters, numbers shorter than three digits, a few generic words, duplicates and the whole query
  itself are dropped; at most MAX_TERMS are returned, in order of appearance.

This is not morphological analysis. It does not know word boundaries inside kanji compounds,
conjugations or synonyms; an evaluation decides whether it is worth keeping.
"""
from __future__ import annotations

import re

from . import core
from .core import check_search_limit, normalize, search_on_connection, search_terms

MAX_TERMS = 6
_SEPARATORS = re.compile(r"[、。，．,.!?！？「」『』（）()\[\]【】〔〕｛｝{}<>《》〈〉・:：;；/／\\\"'“”‘’`~〜…|]+")
_LATIN = re.compile(r"[a-z0-9][a-z0-9+#_\-]*(?: [a-z0-9][a-z0-9+#_\-]*)*")
_ENGLISH_STOP = frozenset("""
a an the of to in on at for from by with about and or not no is are was were be been do does did
can could should would will what how why when where which who whom whose this that these those
it its me my i you your we our please tell explain show find give know want
""".split())
_GENERIC = frozenset({"方法", "場合", "内容", "説明", "質問", "情報", "関係", "教えて"})


def _script(char: str) -> str:
    code = ord(char)
    if 0x3040 <= code <= 0x309F:
        return "hiragana"
    if 0x30A0 <= code <= 0x30FF or 0x31F0 <= code <= 0x31FF or 0xFF66 <= code <= 0xFF9F:
        return "katakana"
    if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF or char in "々〆ヶ":
        return "kanji"
    if char.isascii() and (char.isalnum() or char in "+#_- "):
        return "latin"
    return "other"


def _runs(segment: str):
    """Yield (script, text) runs; spaces only survive inside latin runs."""
    current, kind = [], None
    for char in segment:
        script = _script(char)
        if char == " " and kind != "latin":
            script = "space"
        if script != kind and current:
            yield kind, "".join(current)
            current = []
        current.append(char)
        kind = script
    if current:
        yield kind, "".join(current)


def _cjk_terms(runs: list[tuple[str, str]]) -> list[str]:
    compound = "".join(text for _, text in runs)
    terms = [compound]
    if len(runs) > 1:
        terms += [text for _, text in runs]
    for kind, text in runs:
        if kind == "kanji" and len(text) >= 4 and len(text) % 2 == 0:
            terms += [text[i:i + 2] for i in range(0, len(text), 2)]
    return terms


def _latin_terms(text: str) -> list[str]:
    terms = []
    for phrase in _LATIN.findall(text):
        words = [w for w in phrase.split()
                 if w not in _ENGLISH_STOP and not (w.isdigit() and len(w) < 3)]
        if len(words) > 1:
            terms.append(" ".join(words))
        terms += words
    return terms


def extract_query_terms(query: str, max_terms: int = MAX_TERMS) -> list[str]:
    """Return literal terms for a question; an empty list means 'search the query as is'."""
    whole = normalize(query)
    found: list[str] = []
    for segment in _SEPARATORS.split(whole):
        pending: list[tuple[str, str]] = []
        for kind, text in _runs(segment):
            if kind in ("kanji", "katakana"):
                pending.append((kind, text))
                continue
            if pending:
                found += _cjk_terms(pending)
                pending = []
            if kind == "latin":
                found += _latin_terms(text.strip())
        if pending:
            found += _cjk_terms(pending)
    terms, seen = [], {whole}
    for term in found:
        term = term.strip()
        if len(term) < 2 or (term.isdigit() and len(term) < 3) or term in _GENERIC or term in seen:
            continue
        seen.add(term)
        terms.append(term)
        if len(terms) == max_terms:
            break
    return terms


TERM_SEARCH_LIMIT = 50


def search_notes_terms(database, query: str, scope: str, limit: int = 10,
                       include_candidates: bool = False, include_history: bool = False) -> dict:
    """Search the whole query (as search_notes does), then each extracted term, and rank by how much each record covers.

    Order: records matching the whole query first (in its own order), then records matching
    more distinct terms, then by the best position any term gave them, then by ID. Matching
    more terms is a literal coverage count, not relevance or truth. Each term search reads up
    to TERM_SEARCH_LIMIT rows so coverage is not decided by the caller's limit alone.
    """
    core._scope(scope)
    check_search_limit(limit)
    whole = search_terms(query)
    terms = extract_query_terms(query)
    con = core._connect(database)
    try:
        # One validated connection and read transaction, as in search_notes_variants.
        con.execute("BEGIN")
        baseline = search_on_connection(con, whole, scope, limit, include_candidates, include_history)
        # Each split term is one literal term, so a kept Latin phrase stays a phrase.
        groups = [search_on_connection(con, [term], scope, TERM_SEARCH_LIMIT,
                                       include_candidates, include_history) for term in terms]
    finally:
        con.close()
    rows, coverage, best = {}, {}, {}
    for position, row in enumerate(baseline):
        rows.setdefault(row["id"], row)
    for group in groups:
        for position, row in enumerate(group):
            rows.setdefault(row["id"], row)
            coverage[row["id"]] = coverage.get(row["id"], 0) + 1
            best[row["id"]] = min(best.get(row["id"], position), position)
    whole_rank = {row["id"]: position for position, row in enumerate(baseline)}
    order = sorted(rows, key=lambda identifier: (
        identifier not in whole_rank, whole_rank.get(identifier, 0),
        -coverage.get(identifier, 0), best.get(identifier, 0), identifier))
    return {"baseline": baseline, "combined": [rows[identifier] for identifier in order[:limit]],
            "terms": terms,
            "queries": [{"query": query, "found": [row["id"] for row in baseline]}] +
                       [{"query": term, "found": [row["id"] for row in group]}
                        for term, group in zip(terms, groups)]}
