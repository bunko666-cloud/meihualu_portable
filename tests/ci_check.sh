#!/usr/bin/env bash
# Functional check for meihualu_portable on one PostgreSQL major version (used by GitHub Actions and locally).
# Installs the extension three ways (plain install_plain.sql, filesystem CREATE EXTENSION, pg_tle) and
# compares each installation with the pure-Python reference in tests/oracle_meihualu.py.
# Needs neither the Rust extension nor network access. Functional check only (no timing).
#
# The Python reference uses exact arithmetic. The 117 cases whose timestamps contain 'infinity' or
# '-infinity' differ from it in the same way in Rust meihualu 0.1.0 and in meihualu_portable (int64 wrap of
# the +/-infinity representation); they are listed as known differences. Any other difference fails.
#
# Environment:
#   PG       PostgreSQL major version (required), e.g. 16; binaries are taken from /usr/lib/postgresql/$PG/bin
#   PGPORT   port for the temporary cluster (default 55432)
#   WORKDIR  directory for the temporary cluster and socket (default: a new directory under TMPDIR)
# Usage: PG=16 tests/ci_check.sh [OUTDIR]
set -euo pipefail
EXPECT=3203
EXPECT_PY=3086
: "${PG:?set PG to the PostgreSQL major version}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT=${1:-ci-results}
mkdir -p "$OUT"
BIN=/usr/lib/postgresql/$PG/bin
EXTDIR=$("$BIN/pg_config" --sharedir)/extension
PORT=${PGPORT:-55432}
WORK=${WORKDIR:-$(mktemp -d)}
mkdir -p "$WORK"
DATA="$WORK/pgdata_$PG"
RUNUSER=$(id -un)
SUDO=""; [ "$(id -u)" -eq 0 ] || SUDO="sudo"

cleanup() { "$BIN/pg_ctl" -D "$DATA" stop -m fast >/dev/null 2>&1 || true; }
trap cleanup EXIT

"$BIN/initdb" -D "$DATA" -E UTF8 --locale=C.UTF-8 --auth=trust > "$OUT/initdb.log" 2>&1
"$BIN/pg_ctl" -D "$DATA" -l "$OUT/postgres.log" -w \
  -o "-p $PORT -k $WORK -c listen_addresses='' -c shared_preload_libraries=pg_tle" start >/dev/null
PSQL="$BIN/psql -X -q -h $WORK -p $PORT"
$PSQL -d postgres -Atc "SELECT version()"
$PSQL -d postgres -Atc "SELECT 1 FROM pg_roles WHERE rolname = '$RUNUSER'" | grep -q 1 || \
  $PSQL -d postgres -c "CREATE ROLE \"$RUNUSER\" SUPERUSER LOGIN"

$SUDO cp "$ROOT/meihualu_portable.control" "$ROOT"/meihualu_portable--*.sql "$EXTDIR/"

fail=0
printf "pg\tmode\tinstall\tcases\tpy_vs_portable_pass\tknown_infinity_differences\tunexpected_differences\tresult\n" > "$OUT/ci_summary.tsv"
for m in plain fs tle; do
  db="ci_$m"
  $PSQL -d postgres -c "DROP DATABASE IF EXISTS $db" -c "CREATE DATABASE $db" > /dev/null
  L="$OUT/install_$m.log"
  irc=0; sch=meihualu_portable
  case $m in
    plain) $PSQL -d $db -v ON_ERROR_STOP=1 -f "$ROOT/install_plain.sql" > "$L" 2>&1 || irc=$? ;;
    fs) sch=mp; $PSQL -d $db -v ON_ERROR_STOP=1 -c "CREATE SCHEMA mp" \
          -c "CREATE EXTENSION meihualu_portable SCHEMA mp" > "$L" 2>&1 || irc=$? ;;
    tle) sch=mp; $SUDO mv "$EXTDIR/meihualu_portable.control" "$WORK/meihualu_portable.control.saved"
         { $PSQL -d $db -v ON_ERROR_STOP=1 -c "CREATE EXTENSION pg_tle" \
             -f "$ROOT/pgtle_install_meihualu_portable.sql" -c "CREATE SCHEMA mp" \
             -c "CREATE EXTENSION meihualu_portable SCHEMA mp"; } > "$L" 2>&1 || irc=$?
         $SUDO mv "$WORK/meihualu_portable.control.saved" "$EXTDIR/meihualu_portable.control" ;;
  esac
  tag="meihualu_${m}"
  python3 "$ROOT/tests/oracle_meihualu.py" --psql "$BIN/psql" --host "$WORK" --port "$PORT" --db "$db" \
    --rust-schema none --port-schema "$sch" --outdir "$OUT" --tag "$tag" > "$OUT/oracle_$tag.log" 2>&1 || true
  read -r c p <<< "$(awk -F'\t' '$1=="TOTAL"{print $2,$4}' "$OUT/oracle_${tag}_summary.tsv" 2>/dev/null || echo "0 0")"
  known=$(awk -F'\t' 'NR>1 && $1=="py_vs_portable" && $3 ~ /^inf_/' "$OUT/oracle_${tag}_failures.tsv" 2>/dev/null | wc -l)
  unexp=$(awk -F'\t' 'NR>1 && $1=="py_vs_portable" && $3 !~ /^inf_/' "$OUT/oracle_${tag}_failures.tsv" 2>/dev/null | wc -l)
  # uninstall check
  if [ "$m" = plain ]; then U="$ROOT/uninstall_plain.sql"; else U="$ROOT/uninstall_extension.sql"; fi
  $PSQL -d $db -v ON_ERROR_STOP=1 -f "$U" > "$OUT/uninstall_$m.log" 2>&1 || irc=$?
  left=$($PSQL -d $db -Atc "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE p.proname LIKE 'meihualu\\_%' AND n.nspname <> 'pgtle'")
  inst=ok; [ "$irc" -eq 0 ] || inst="FAIL(rc=$irc)"
  res=PASS
  if [ "$irc" -ne 0 ] || [ "$c" != "$EXPECT" ] || [ "$p" != "$EXPECT_PY" ] || [ "$unexp" -ne 0 ] || [ "$left" -ne 0 ]; then res=FAIL; fail=1; fi
  printf "%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n" "$PG" "$m" "$inst" "$c" "$p" "$known" "$unexp" "$res" >> "$OUT/ci_summary.tsv"
  echo "PG $PG mode $m: install=$inst py_vs_portable=$p/$c known_infinity_differences=$known unexpected=$unexp remaining_functions_after_uninstall=$left -> $res"
done
cat "$OUT/ci_summary.tsv"
exit $fail
