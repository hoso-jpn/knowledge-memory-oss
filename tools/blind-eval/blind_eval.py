#!/usr/bin/env python3
"""Blind retrieval evaluation: freeze a question set, then compare search methods.

Subcommands (run with the package installed, e.g. `.venv/bin/python tools/blind-eval/blind_eval.py`):

  freeze   QUESTIONS                 record the question file's SHA-256 next to it (QUESTIONS.sha256)
  prompt   QUESTIONS                 print an LLM prompt with only id and query (expected IDs removed)
  run      --db --scope --questions --out [--variants V] [--include-candidates] [--limit N]
                                     compare baseline / split_query / variants and write summary.md

Real questions, expected IDs, variants and results stay outside this repository; `run` refuses an
output directory inside it. Counts are literal retrieval outcomes, not answer quality or truth.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

from knowledge_memory.core import MemoryError, index_meta
from knowledge_memory.evaluation import load_questions
from knowledge_memory.query_variants import compare_queries

REPO = Path(__file__).resolve().parents[2]
OUTCOMES = ("hit", "miss", "false_hit", "unknown_as_expected")
PROMPT = """あなたは検索クエリの言い換え担当です。下の各質問について、記録を字面で検索するときに
試す価値のある別表記を最大3つ考えてください（同義語、英語/日本語の言い換え、略語・正式名、短い核となる語）。

- 正解の資料やIDは知らされていません。推測で資料名を作らないでください。
- 元のqueryと同じ語は書かないでください。1つも思いつかなければ、そのidは省いてください。
- 出力は次のYAMLだけにしてください。

query_variants:
  <id>:
    - <別表記>

質問:
"""


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inside_repo(path: Path) -> bool:
    return path.resolve().is_relative_to(REPO)


def freeze(questions: Path) -> Path:
    load_questions(questions)  # refuse to freeze an invalid set
    marker = questions.with_name(questions.name + ".sha256")
    if marker.exists():
        raise MemoryError(f"{marker.name} already exists; a frozen set is not re-frozen. "
                          "Make a new question file instead of editing this one.")
    marker.write_text(f"{sha256(questions)}  {questions.name}\n", encoding="utf-8")
    return marker


def check_frozen(questions: Path) -> str:
    marker = questions.with_name(questions.name + ".sha256")
    if not marker.exists():
        raise MemoryError(f"{questions.name} is not frozen; run `freeze` before the first run")
    recorded = marker.read_text(encoding="utf-8").split()[0]
    actual = sha256(questions)
    if recorded != actual:
        raise MemoryError(f"{questions.name} changed after freezing; make a new question file")
    return actual


def prompt(questions: Path) -> str:
    cases = load_questions(questions)
    listed = [{"id": item["id"], "query": item["query"]} for item in cases]  # no expected IDs
    return PROMPT + yaml.safe_dump(listed, allow_unicode=True, sort_keys=False)


def code_commit() -> str:
    try:
        commit = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True,
                                text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--", "src"],
                               capture_output=True, text=True, check=True).stdout.strip()
        return commit + (" (src modified)" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def searches(row: dict) -> int:
    return len(row["queries"])


def summarize(meta: dict, compared: dict[str, dict]) -> str:
    first = next(iter(compared.values()))
    baseline = {row["id"]: row["baseline"] for row in first["results"]}
    lines = ["# 検索方式の比較", "",
             f"- 実行: {meta['run_at']}",
             f"- コード: {meta['code_commit']}",
             f"- 質問ファイル: {meta['questions']}（sha256 {meta['questions_sha256'][:16]}…、"
             f"{meta['cases']}問うち未収録 {meta['unknown_cases']}問）",
             f"- 索引: {meta['index']}",
             f"- scope={meta['scope']} limit={meta['limit']} include_candidates={meta['include_candidates']}",
             "", "| 方式 | hit | miss | false_hit | unknown_as_expected | 検索回数 |",
             "| --- | --- | --- | --- | --- | --- |"]
    counts = {outcome: sum(row["outcome"] == outcome for row in baseline.values()) for outcome in OUTCOMES}
    lines.append("| baseline | " + " | ".join(str(counts[o]) for o in OUTCOMES) + f" | {len(baseline)} |")
    for method, result in compared.items():
        summary = result["summary"]["combined"]
        total = sum(searches(row) for row in result["results"])
        lines.append(f"| {method} | " + " | ".join(str(summary[o]) for o in OUTCOMES) + f" | {total} |")
    for method, result in compared.items():
        changes = []
        for row in result["results"]:
            before, after = baseline[row["id"]]["outcome"], row["combined"]["outcome"]
            if before != after:
                extra = f"（語: {', '.join(row['terms'])}）" if "terms" in row else ""
                changes.append(f"- {row['id']}: {before} → {after}{extra}")
        lines += ["", f"## {method} で結果が変わった質問", ""] + (changes or ["- なし"])
    lines += ["", "## 読み方", "",
              "- hit/miss は期待IDが上位limit件に入ったかどうかで、回答の正しさではない。",
              "- false_hit は未収録の質問で何かが返ったこと。語分割・別表記で増えやすい。",
              "- この質問セットの結果を見てから語分割の規則や別表記を直した場合、同じセットでの再測定は"
              "改善の証拠にしない。新しい質問セットを作って測る。"]
    return "\n".join(lines) + "\n"


def run(args) -> Path:
    out = args.out
    if inside_repo(out):
        raise MemoryError("--out must be outside the code repository")
    if inside_repo(args.questions) and not args.allow_repo_questions:
        raise MemoryError("real questions belong outside the code repository "
                          "(--allow-repo-questions is only for the synthetic template)")
    digest = check_frozen(args.questions)
    if args.variants and inside_repo(args.variants) and not args.allow_repo_questions:
        raise MemoryError("variants belong outside the code repository")
    cases = load_questions(args.questions)
    out.mkdir(parents=True, exist_ok=True)
    common = dict(include_candidates=args.include_candidates, limit=args.limit)
    compared = {"split_query": compare_queries(args.db, args.questions, None, args.scope,
                                               split_query=True, **common)}
    if args.variants:
        compared["variants"] = compare_queries(args.db, args.questions, args.variants, args.scope,
                                               **common)
        # Both runs read the same frozen queries; differing baselines mean the index changed.
        if ([r["baseline"] for r in compared["variants"]["results"]]
                != [r["baseline"] for r in compared["split_query"]["results"]]):
            raise MemoryError("baseline differed between methods; rerun on an unchanged index")
    info = index_meta(args.db)
    meta = {"run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "code_commit": code_commit(), "questions": args.questions.name,
            "questions_sha256": digest, "cases": len(cases),
            "unknown_cases": sum(item.get("expect") == "unknown" for item in cases),
            "index": ", ".join(f"{k}={v}" for k, v in sorted(info.items())
                               if k in ("schema_version", "indexed_at")),
            "scope": args.scope, "limit": args.limit, "include_candidates": args.include_candidates,
            "variants": args.variants.name if args.variants else None,
            "variants_sha256": sha256(args.variants) if args.variants else None}
    for method, result in compared.items():
        (out / f"{method}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                                            encoding="utf-8")
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = out / "summary.md"
    summary.write_text(summarize(meta, compared), encoding="utf-8")
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("freeze", "prompt"):
        sub.add_parser(name).add_argument("questions", type=Path)
    command = sub.add_parser("run")
    command.add_argument("--db", type=Path, required=True)
    command.add_argument("--scope", required=True)
    command.add_argument("--questions", type=Path, required=True)
    command.add_argument("--variants", type=Path)
    command.add_argument("--out", type=Path, required=True)
    command.add_argument("--include-candidates", action="store_true")
    command.add_argument("--limit", type=int, default=10)
    command.add_argument("--allow-repo-questions", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.command == "freeze":
            print(freeze(args.questions))
        elif args.command == "prompt":
            print(prompt(args.questions), end="")
        else:
            summary = run(args)
            print(summary.read_text(encoding="utf-8"), end="")
    except (MemoryError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
