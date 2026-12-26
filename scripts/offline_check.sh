#!/bin/sh
# Install knowledge-memory from a prebuilt wheelhouse with no package index, then run the
# test suite, the CLI smoke commands and (if mcpo is in the wheelhouse) an mcpo smoke test.
#
#   sh scripts/offline_check.sh WHEELHOUSE CHECKOUT [WORKDIR]
#
# Run it where the network is already cut off (CI uses `docker run --network none`); it
# stops if pypi.org is reachable, so a passing run shows that nothing was downloaded.
# WHEELHOUSE and CHECKOUT are only read. WORKDIR (default: a new temporary directory)
# receives a copy of the checkout, the venv and the demo index. Standard tools only.
set -eu

if [ "$#" -lt 2 ] || [ "$#" -gt 3 ]; then
    echo "usage: sh scripts/offline_check.sh WHEELHOUSE CHECKOUT [WORKDIR]" >&2
    exit 64
fi
WHEELHOUSE=$1
CHECKOUT=$2
WORK=${3:-$(mktemp -d)}
PYTHON=${PYTHON:-python3}

echo "== network must be unavailable"
if "$PYTHON" -I -c 'import socket; socket.create_connection(("pypi.org", 443), timeout=5)' 2>/dev/null; then
    echo "pypi.org is reachable; run this check with the network disabled" >&2
    exit 1
fi

echo "== copy the checkout (tests and examples) to $WORK/src"
mkdir -p "$WORK/src"
(cd "$CHECKOUT" && tar -cf - --exclude=./.git --exclude=./.venv --exclude=./.state \
    --exclude=./dist --exclude=./build .) | (cd "$WORK/src" && tar -xf -)

echo "== install from the wheelhouse with --no-index"
"$PYTHON" -m venv "$WORK/venv"
BIN=$WORK/venv/bin
PIP_OPTIONS="--disable-pip-version-check --no-index --find-links $WHEELHOUSE"
# shellcheck disable=SC2086
"$BIN/python" -m pip install $PIP_OPTIONS 'knowledge-memory[mcp]'

cd "$WORK/src"
# The package must come from site-packages, not from the copied src/ directory.
"$BIN/python" -I -c 'import knowledge_memory, sys; p = knowledge_memory.__file__; print(p); sys.exit("site-packages" not in p)'

echo "== unit tests"
"$BIN/python" -m unittest discover -s tests

echo "== CLI smoke"
"$BIN/km" validate --vault examples/vault
"$BIN/km" index --vault examples/vault --db "$WORK/state/demo.sqlite3"
"$BIN/km" search --db "$WORK/state/demo.sqlite3" --scope demo 育種
"$BIN/km" get --db "$WORK/state/demo.sqlite3" --scope demo note-search-example >/dev/null
"$BIN/python" examples/demo.py

if ls "$WHEELHOUSE"/mcpo-*.whl >/dev/null 2>&1; then
    echo "== mcpo smoke (OpenAPI proxy in front of km-mcp, loopback only)"
    # shellcheck disable=SC2086
    "$BIN/python" -m pip install -q $PIP_OPTIONS mcpo
    PORT=${KM_OFFLINE_MCPO_PORT:-8765}
    "$BIN/mcpo" --host 127.0.0.1 --port "$PORT" -- \
        "$BIN/km-mcp" --vault examples/vault --db "$WORK/state/demo.sqlite3" --scope demo \
        >"$WORK/mcpo.log" 2>&1 &
    MCPO=$!
    trap 'kill "$MCPO" 2>/dev/null || true' EXIT
    "$BIN/python" -I - "$PORT" <<'EOF'
import json, sys, time, urllib.request

base = f"http://127.0.0.1:{sys.argv[1]}"
for _ in range(60):
    try:
        spec = json.load(urllib.request.urlopen(base + "/openapi.json", timeout=2))
        break
    except OSError:
        time.sleep(1)
else:
    sys.exit("mcpo did not start")
paths = sorted(spec["paths"])
assert {"/search_memory", "/get_memory", "/build_context"} <= set(paths), paths
request = urllib.request.Request(base + "/search_memory",
                                 data=json.dumps({"query": "育種"}).encode(),
                                 headers={"Content-Type": "application/json"})
result = json.load(urllib.request.urlopen(request, timeout=30))
ids = [r["id"] for r in result]
assert "note-search-example" in ids, result
print(json.dumps({"mcpo_paths": paths, "search_ids": ids}, ensure_ascii=False))
EOF
fi

echo "offline check passed"
