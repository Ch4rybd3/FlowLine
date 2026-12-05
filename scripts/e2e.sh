#!/usr/bin/env bash
# End-to-end check of the Phase 1 and Phase 2 exit criteria on a RUNNING stack
# (after ./install.sh and `docker compose up -d --wait`):
#   - create and view a case; upload a (synthetic) evidence item
#   - create a test job (inventory profile), follow its asynchronous status
#   - download a native output and verify its SHA-256
#   - cancel a job while the worker is stopped
#   - restart every service: metadata persists and new jobs still complete
#   - Phase 2: a SYNTHETIC zip archive is extracted and inventoried; an encrypted
#     (AES) zip fails without password and succeeds on retry with the password
# The evidence used is random synthetic data, not real evidence.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
chmod 700 "$work"

info() { printf '==> %s\n' "$*"; }
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
json() { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)"; }

base="http://$(docker compose port api 8000)/api/v1"

info "creating an admin token (stdout of the CLI, kept in a 0600 file)"
token="$(docker compose exec -T api flowline admin token create --name "e2e-$(date +%s)" --scope admin 2>/dev/null | tr -d '\r')"
[[ "$token" == flt_* ]] || die "token creation failed"
# The token goes in a header file, never on a command line.
printf 'Authorization: Bearer %s\n' "$token" > "$work/auth"
unset token

api() {  # api METHOD PATH [curl args...]
  local method="$1" path="$2"; shift 2
  curl -fsS -X "$method" -H @"$work/auth" "$@" "$base$path"
}

wait_status() {  # wait_status JOB_ID EXPECTED TIMEOUT
  local status deadline=$((SECONDS + $3))
  while (( SECONDS < deadline )); do
    status="$(api GET "/jobs/$1" | json 'd["job"]["status"]')"
    [[ "$status" == "$2" ]] && return 0
    case "$status" in succeeded|partial|failed|cancelled|timed_out) die "job $1 ended $status, expected $2";; esac
    sleep 1
  done
  die "job $1 still $status after $3 s (expected $2)"
}

info "readiness"
curl -fsS "$base/ready" | json 'd["checks"]'

info "case"
case_id="$(api POST /cases -H 'Content-Type: application/json' \
  -d "{\"reference\": \"E2E-$(date +%s)\", \"title\": \"End-to-end test\"}" | json 'd["id"]')"
api GET "/cases/$case_id" | json 'd["reference"]'

info "evidence (synthetic random data)"
head -c 5000000 /dev/urandom > "$work/sample.bin"
local_sha="$(sha256sum "$work/sample.bin" | cut -d' ' -f1)"
evidence="$(api POST "/cases/$case_id/evidence?filename=sample.bin" \
  -H 'Content-Type: application/octet-stream' --data-binary @"$work/sample.bin")"
evidence_id="$(json 'd["id"]' <<<"$evidence")"
[[ "$(json 'd["sha256"]' <<<"$evidence")" == "$local_sha" ]] || die "server SHA-256 differs"

new_job() {
  api POST "/cases/$case_id/jobs" -H 'Content-Type: application/json' \
    -d "{\"evidence_ids\": [\"$evidence_id\"], \"profile\": \"inventory\"}" | json 'd["id"]'
}

info "integrity job"
job_id="$(new_job)"
wait_status "$job_id" succeeded 120
api GET "/jobs/$job_id" | json '[(t["engine_id"], a["status"], a["engine_version"]) for t in d["tasks"] for a in t["attempts"]]'

info "native output download"
artifact="$(api GET "/jobs/$job_id/artifacts" | json '[a["id"] + " " + a["sha256"] for a in d if a["storage_key"].endswith("stdout.log")][0]')"
api GET "/artifacts/${artifact% *}/content" -o "$work/stdout.log"
[[ "$(sha256sum "$work/stdout.log" | cut -d' ' -f1)" == "${artifact#* }" ]] || die "artifact SHA-256 mismatch"
grep -q "$local_sha" "$work/stdout.log" || die "native output does not contain the evidence hash"

info "cancellation while the worker is stopped"
docker compose stop worker-core >/dev/null 2>&1
job_id="$(new_job)"
wait_status "$job_id" queued 30
api POST "/jobs/$job_id/cancel" | json 'd["status"]'
wait_status "$job_id" cancelled 30
docker compose start worker-core >/dev/null 2>&1

info "restart of every service"
docker compose restart >/dev/null 2>&1
docker compose up -d --wait --wait-timeout 180 >/dev/null 2>&1 || docker compose ps
api GET "/cases/$case_id" >/dev/null || die "case lost after restart"
[[ "$(api GET "/jobs/$job_id" | json 'd["job"]["status"]')" == cancelled ]] || die "job state lost"
job_id="$(new_job)"
wait_status "$job_id" succeeded 180

info "archive ingestion (synthetic zip)"
python3 - "$work" <<'PY'
import sys, zipfile
from pathlib import Path
work = Path(sys.argv[1])
with zipfile.ZipFile(work / "collection.zip", "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("C/Windows/System32/winevt/Logs/System.evtx", b"ElfFile\x00" + b"\x00" * 4096)
    z.writestr("notes/readme.txt", b"synthetic, unrecognized\n")
    z.writestr("../../escape.txt", b"path traversal attempt\n")
PY
zip_id="$(api POST "/cases/$case_id/evidence?filename=collection.zip" \
  -H 'Content-Type: application/octet-stream' --data-binary @"$work/collection.zip" | json 'd["id"]')"
job_id="$(api POST "/cases/$case_id/jobs" -H 'Content-Type: application/json' \
  -d "{\"evidence_ids\": [\"$zip_id\"], \"profile\": \"inventory\"}" | json 'd["id"]')"
wait_status "$job_id" partial 180  # the traversal entry is refused: never "succeeded"
inventory="$(api GET "/evidence/$zip_id/inventory")"
grep -q "windows_evtx" <<<"$(json 'd["extraction"]["family_counts"]' <<<"$inventory")" \
  || die "evtx not classified"
[[ "$(json 'd["extraction"]["unrecognized_files"]' <<<"$inventory")" == 1 ]] || die "unrecognized file not reported"
json '[i["status"] for i in d["items"]]' <<<"$inventory"
docker compose exec -T orchestrator sh -c 'test ! -e /data/escape.txt && test ! -e /escape.txt' \
  || die "traversal entry escaped"

info "encrypted archive (synthetic AES zip): missing then correct password"
docker compose exec -T worker-ingest python -c 'import pyzipper' >/dev/null 2>&1 \
  || die "pyzipper missing from the worker-ingest image"
{
  docker compose exec -T worker-ingest python -I -c '
import io, sys, pyzipper
buf = io.BytesIO()
with pyzipper.AESZipFile(buf, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES) as z:
    z.setpassword(b"e2e-synthetic-pw")
    z.writestr("a.txt", b"synthetic")
sys.stdout.buffer.write(buf.getvalue())' > "$work/enc.zip"
  enc_id="$(api POST "/cases/$case_id/evidence?filename=enc.zip" \
    -H 'Content-Type: application/octet-stream' --data-binary @"$work/enc.zip" | json 'd["id"]')"
  job_id="$(api POST "/cases/$case_id/jobs" -H 'Content-Type: application/json' \
    -d "{\"evidence_ids\": [\"$enc_id\"], \"profile\": \"inventory\"}" | json 'd["id"]')"
  wait_status "$job_id" partial 120
  printf '{"archive_passwords": {"%s": "e2e-synthetic-pw"}}' "$enc_id" > "$work/retry.json"
  api POST "/jobs/$job_id/retry" -H 'Content-Type: application/json' --data-binary @"$work/retry.json" >/dev/null
  rm -f "$work/retry.json"
  wait_status "$job_id" succeeded 120
  if grep -q "e2e-synthetic-pw" <<<"$(docker compose logs --no-color 2>/dev/null)"; then
    die "password found in logs"
  fi
}

info "end-to-end checks passed"
