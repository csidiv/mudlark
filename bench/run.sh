set -euo pipefail

repo="$(git rev-parse --show-toplevel)"
cd "$repo"

python="$repo/.venv/bin/python"
mudlark="$repo/.venv/bin/mudlark"

work="${BENCH:?BENCH is unset}"
repeats="${REPEATS:-5}"

run="$(mktemp -d "$work/run.XXXXXX")"
results="${1:-$run/baseline.tsv}"

test -x "$python"
test -x "$mudlark"
test -f "$work/32.bin"
test -f "$work/128.bin"

mkdir -p "$run/archive"
mkdir -p "$(dirname "$results")"

if [[ -e "$results" ]]; then
    printf 'results already exist: %s\n' "$results" >&2
    exit 1
fi

commit="$(git rev-parse --short HEAD)"
kernel="$(uname -r)"
arch="$(uname -m)"
python_version="$("$python" -c 'import platform; print(platform.python_version())')"
buffer="$("$python" -c 'from mudlark.main import STREAM_CHUNK_BYTES; print(STREAM_CHUNK_BYTES)')"

source_fs="$(findmnt -n -o FSTYPE -T "$work/32.bin")"
archive_fs="$(findmnt -n -o FSTYPE -T "$run/archive")"

wsl=false

if grep -qi microsoft /proc/version; then
    wsl=true
fi

if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
    commit="$commit-dirty"
fi

printf 'commit\tpython\tkernel\tarch\twsl\tsource_fs\tarchive_fs\tbytes\tbuffer\tmode\trepeat\twall_s\tuser_s\tsystem_s\trss_kib\tdigest_ok\n' > "$results"

for mib in 32 128; do
    input="$work/$mib.bin"
    bytes="$(stat -c %s "$input")"
    expected="$(sha256sum "$input" | cut -d ' ' -f1)"

    test "$bytes" -eq "$((mib * 1024 * 1024))"

    for ((repeat = 1; repeat <= repeats; repeat++)); do
        root="$run/archive/$mib-$repeat"
        config="$run/job.yaml"

        "$python" - "$input" "$root" "$config" "$bytes" <<'PY'
import sys
from pathlib import Path

import yaml

job = {
    "case": "bench",
    "name": "payload",
    "source_name": "synthetic",
    "archive_root": sys.argv[2],
    "licence": "synthetic",
    "licence_url": "https://example.org/licence",
    "source": {
        "transport": "file",
        "path": sys.argv[1],
        "max_bytes": int(sys.argv[4]),
    },
}

Path(sys.argv[3]).write_text(yaml.safe_dump(job))
PY

        for mode in whole incremental verify sha256sum fresh held; do
            case "$mode" in
                whole|incremental)
                    cmd=("$python" bench/hash.py "$mode" "$input")
                    ;;
                verify)
                    cmd=("$python" bench/hash.py verify "$input" --digest "$expected")
                    ;;
                sha256sum)
                    cmd=(sha256sum "$input")
                    ;;
                fresh|held)
                    cmd=("$mudlark" collect --config "$config" --json)
                    ;;
            esac

            LC_ALL=C /usr/bin/time \
                -f '%e\t%U\t%S\t%M' \
                -o "$run/time" \
                "${cmd[@]}" > "$run/output"

            case "$mode" in
                fresh|held)
                    "$python" - "$run/output" "$expected" "$mode" "$root" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

entry = json.loads(Path(sys.argv[1]).read_text())

assert entry["digest"] == sys.argv[2]
assert entry["held"] == (sys.argv[3] == "held")

blob = Path(sys.argv[4]) / entry["archive_key"]

with blob.open("rb") as f:
    assert hashlib.file_digest(f, "sha256").hexdigest() == sys.argv[2]
PY

                    "$mudlark" verify \
                        --archive-root "$root" \
                        --case bench \
                        --json > /dev/null
                    ;;
                *)
                    actual="$(cut -d ' ' -f1 "$run/output")"
                    test "$actual" = "$expected"
                    ;;
            esac

            timing="$(cat "$run/time")"

            printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\ttrue\n' \
                "$commit" \
                "$python_version" \
                "$kernel" \
                "$arch" \
                "$wsl" \
                "$source_fs" \
                "$archive_fs" \
                "$bytes" \
                "$buffer" \
                "$mode" \
                "$repeat" \
                "$timing" >> "$results"

            printf '%3s MiB   %-12s %s/%s\n' \
                "$mib" "$mode" "$repeat" "$repeats"
        done
    done
done

printf '\nresults: %s\n' "$results"
printf 'archive: %s\n' "$run/archive"
