#!/usr/bin/env bash
# Run the persistence suite against a fresh, Unix-socket-only PostgreSQL cluster.
set -euo pipefail
umask 077
source "$(dirname -- "${BASH_SOURCE[0]}")/../lib/project_root.sh"
root="$(sim_platform_root "${BASH_SOURCE[0]}")"
cd "$root"
bindir="${PG_BINDIR:-$(pg_config --bindir)}"
export PG_BINDIR="$bindir"
python="${SIM_PLATFORM_PYTHON_BIN:-$root/.venv/bin/python}"
"$python" -c 'import psycopg'
for tool in initdb pg_ctl; do
    if [[ ! -x "$bindir/$tool" ]]; then
        printf 'PostgreSQL test requires executable %s\n' "$bindir/$tool" >&2
        exit 1
    fi
done
scratch="$(mktemp -d /tmp/sim-platform-pg.XXXXXXXX)"
cleanup() {
    if [[ -s "$scratch/data/postmaster.pid" ]]; then
        if ! "$bindir/pg_ctl" -D "$scratch/data" -m fast -w stop >/dev/null; then
            echo "Could not stop test PostgreSQL. Preserving $scratch" >&2
            return 1
        fi
    fi
    rm -rf -- "$scratch"
}
trap cleanup EXIT
mkdir "$scratch/socket"
share=()
if [[ -n "${PG_SHAREDIR:-}" ]]; then
    share=(-L "$PG_SHAREDIR")
fi
"$bindir/initdb" -D "$scratch/data" "${share[@]}" --no-locale -E UTF8 --auth-local=peer --auth-host=scram-sha-256 >/dev/null
cat >> "$scratch/data/postgresql.conf" <<EOF
listen_addresses = ''
unix_socket_directories = '$scratch/socket'
unix_socket_permissions = 0700
port = 5432
EOF
"$bindir/pg_ctl" -D "$scratch/data" -l "$scratch/postgres.log" -w start >/dev/null
printf 'host=%s port=5432 dbname=postgres\n' "$scratch/socket" > "$scratch/test-db-credential"
export SIM_PLATFORM_TEST_POSTGRES_CREDENTIAL_FILE="$scratch/test-db-credential"
export SIM_PLATFORM_DATA="$scratch/platform" SIM_PLATFORM_RUNTIME_HOME="$scratch/runtime-home" XDG_CACHE_HOME="$scratch/cache"
"$python" -B -m pytest -p no:cacheprovider -q -rs tests/*/test_postgres_*.py --basetemp="$scratch/pytest"
