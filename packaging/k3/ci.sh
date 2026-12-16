#!/bin/sh
set -eu
export PYTHONDONTWRITEBYTECODE=1
python3 -B packaging/k3/test_session.py
python3 -I -B packaging/k3/test_file_drop.py
python3 -I -B packaging/k3/test_semantic.py
python3 -I -B scripts/tests/k3-compositor-audit-test.py
go -C apps/OpenComputerUseLinux test -buildvcs=false -count=1 ./...
go -C apps/OpenComputerUseLinux vet -buildvcs=false ./...
for test in client rollback-dropin boot-units board-trial; do
    PYTHONPATH="$PWD/scripts/tests:$PWD/scripts" python3 -B "scripts/tests/linux-labwc-$test-test.py"
done
if [ "$#" -gt 0 ]; then
    dir=docs/verification/k3-board-mcp-formal
    tmp=$(mktemp "${TMPDIR:?}/k3-report.XXXXXXXX")
    trap 'rm -f -- "$tmp"' EXIT
    python3 -I -B "$1/scripts/python/k3_mcp_report.py" "$dir-tasks-20261215.json" "$dir-runs-20261215.jsonl" > "$tmp"
    cmp "$tmp" "$dir-report-20261215.json"
fi
