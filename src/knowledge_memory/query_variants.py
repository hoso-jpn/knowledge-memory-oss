"""Compare explicit query spellings without changing a frozen question set or using a model."""

from pathlib import Path

import yaml

from . import core
from .core import MemoryError, UniqueLoader, check_search_limit, search_on_connection, search_terms
from .evaluation import load_questions
from .query_terms import search_notes_terms


def prepare_query_variants(query: str, alternatives: list[str]) -> list[str]:
    """Validate a bounded, explicit list; equivalent spellings cost only one query.

    Two spellings are equivalent when they search the same set of normalized terms.
    """
    if not isinstance(alternatives, list) or len(alternatives) > 3:
        raise MemoryError("alternative queries must be a list of at most 3 strings")
    queries, seen = [], set()
    for value in [query, *alternatives]:
        key = frozenset(search_terms(value))
        if key not in seen:
            queries.append(value)
            seen.add(key)
    return queries


def search_notes_variants(database: Path, query: str, scope: str, alternatives: list[str],
                          limit: int = 10, include_candidates: bool = False,
                          include_history: bool = False) -> dict:
    """Append explicit searches without displacing the original query's hits.

    Each spelling is searched exactly as search_notes would search it.
    """
    core._scope(scope)
    check_search_limit(limit)
    queries = prepare_query_variants(query, alternatives)
    con = core._connect(database)
    try:
        # One validated connection and one SQLite read transaction for all variants.
        # As with search_notes, vault/ledger writers must be serialized by the caller.
        con.execute("BEGIN")
        groups = [search_on_connection(con, search_terms(value), scope, limit,
                                       include_candidates, include_history) for value in queries]
        combined, seen = [], set()
        for group in groups:
            for row in group:
                if row["id"] not in seen and len(combined) < limit:
                    combined.append(row)
                    seen.add(row["id"])
        return {"baseline": groups[0], "combined": combined,
                "queries": [{"query": value, "found": [row["id"] for row in group]}
                            for value, group in zip(queries, groups)]}
    finally:
        con.close()


def load_variants(path: Path, questions: list[dict]) -> dict:
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueLoader)
    except UnicodeError as exc:
        raise MemoryError(f"{path.name}: expected UTF-8") from exc
    except yaml.YAMLError as exc:
        raise MemoryError(f"{path.name}: invalid YAML") from exc
    if not isinstance(data, dict) or set(data) != {"query_variants"}:
        raise MemoryError(f"{path.name}: expected only a query_variants mapping")
    variants = data["query_variants"]
    if not isinstance(variants, dict) or not variants:
        raise MemoryError(f"{path.name}: query_variants must be a non-empty mapping")
    unknown = set(variants) - {item["id"] for item in questions}
    if unknown:
        raise MemoryError(f"{path.name}: unknown question ids: {sorted(unknown)}")
    # Validate every case before opening the index, including unchanged baseline cases.
    for item in questions:
        prepare_query_variants(item["query"], variants.get(item["id"], []))
    return variants


def _measure(item, rows):
    found = [row["id"] for row in rows]
    expected = item.get("expect_ids") or []
    matched = [identifier for identifier in expected if identifier in found]
    if item.get("expect", "ids") == "unknown":
        outcome = "false_hit" if found else "unknown_as_expected"
    else:
        outcome = "hit" if len(set(matched)) >= item.get("min_hits", 1) else "miss"
    return {"found": found, "matched": matched,
            "missing": [identifier for identifier in expected if identifier not in found],
            "outcome": outcome}


def compare_queries(database: Path, questions: Path, variants: Path | None, scope: str,
                    include_candidates: bool = False, limit: int = 10,
                    split_query: bool = False) -> dict:
    """Compare the frozen query (baseline) with explicit variants or with split-term search."""
    if split_query == (variants is not None):
        raise MemoryError("choose exactly one method: variants file or split_query")
    cases = load_questions(questions)
    configured = {} if split_query else load_variants(variants, cases)
    results = []
    for item in cases:
        if split_query:
            searched = search_notes_terms(database, item["query"], scope, limit,
                                          include_candidates=include_candidates)
        else:
            searched = search_notes_variants(database, item["query"], scope,
                                             configured.get(item["id"], []), limit,
                                             include_candidates=include_candidates)
        results.append({"id": item["id"], "query": item["query"],
                        "kind": item.get("kind", "-"), "expect": item.get("expect", "ids"),
                        "expect_ids": item.get("expect_ids") or [],
                        "min_hits": item.get("min_hits", 1), "queries": searched["queries"],
                        "baseline": _measure(item, searched["baseline"]),
                        "combined": _measure(item, searched["combined"])})
        if split_query:
            results[-1]["terms"] = searched["terms"]
    summary = {method: {outcome: sum(row[method]["outcome"] == outcome for row in results)
                        for outcome in ("hit", "miss", "false_hit", "unknown_as_expected")}
               for method in ("baseline", "combined")}
    return {"method": "split_query" if split_query else "variants",
            "scope": scope, "include_candidates": include_candidates, "limit": limit,
            "questions": len(results), "summary": summary, "results": results}
