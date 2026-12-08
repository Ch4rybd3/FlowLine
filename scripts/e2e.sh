#!/usr/bin/env bash
# End-to-end check of the Phase 1, 2 and 3 exit criteria on a RUNNING stack
# (after ./install.sh and `docker compose up -d --wait`):
#   - create and view a case; upload a (synthetic) evidence item
#   - create a test job (inventory profile), follow its asynchronous status
#   - download a native output and verify its SHA-256
#   - cancel a job while the worker is stopped
#   - restart every service: metadata persists and new jobs still complete
#   - Phase 2: a SYNTHETIC zip archive is extracted and inventoried; an encrypted
#     (AES) zip fails without password and succeeds on retry with the password
#   - Phase 3: Plaso processes a SYNTHETIC Linux collection (tar.gz) with known
#     content; the expected events are checked in the JSONL export, and the
#     native outputs (timeline.plaso, exports, run report) are kept with hashes
# The evidence used is synthetic data, not real evidence.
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

info "Plaso timeline (synthetic Linux collection with known events)"
python3 - "$work" <<'PY'
import io, sys, tarfile
from pathlib import Path
work = Path(sys.argv[1])
files = {
    # bash history with timestamps: 2 events (1700000000, 1700000060)
    "[root]/home/analyst/.bash_history": b"#1700000000\nls -la\n#1700000060\ncat /etc/passwd\n",
    # zsh extended history: 2 events
    "[root]/home/analyst/.zsh_history": b": 1700000100:0;whoami\n: 1700000160:0;id\n",
    # syslog line with an explicit time zone: 1 event
    "[root]/var/log/auth.log": b"2023-11-14T22:15:00.000000+00:00 host sshd[42]: "
                              b"Accepted password for analyst from 10.0.0.5 port 2222 ssh2\n",
    # SleuthKit 3 bodyfile line: 4 events (atime, mtime, ctime, crtime)
    "bodyfile/bodyfile.txt": b"0|/etc/passwd|123|-rw-r--r--|0|0|100|1700000200|1700000300|"
                             b"1700000400|1700000500\n",
    # no parser for this one: no event
    "notes/readme.txt": b"synthetic test collection\n",
}
with tarfile.open(work / "linux.tar.gz", "w:gz") as tar:
    for name, data in files.items():
        info = tarfile.TarInfo(name)
        info.size, info.mtime = len(data), 1700000000
        tar.addfile(info, io.BytesIO(data))
PY
linux_id="$(api POST "/cases/$case_id/evidence?filename=linux.tar.gz" \
  -H 'Content-Type: application/octet-stream' --data-binary @"$work/linux.tar.gz" | json 'd["id"]')"
job_id="$(api POST "/cases/$case_id/jobs" -H 'Content-Type: application/json' \
  -d "{\"evidence_ids\": [\"$linux_id\"], \"profile\": \"timeline\"}" | json 'd["id"]')"
wait_status "$job_id" succeeded 900
api GET "/jobs/$job_id" | json '[(t["engine_id"], a["status"], a["engine_version"]) for t in d["tasks"] for a in t["attempts"]]'
api GET "/jobs/$job_id/artifacts" > "$work/artifacts.json"
for name in timeline.plaso timeline.jsonl timeline.csv pinfo.json plaso_run.json; do
  grep -q "/$name\"" "$work/artifacts.json" || die "Plaso output $name not kept"
done
jsonl="$(json '[a["id"] + " " + a["sha256"] for a in d if a["storage_key"].endswith("/timeline.jsonl")][0]' < "$work/artifacts.json")"
api GET "/artifacts/${jsonl% *}/content" -o "$work/timeline.jsonl"
[[ "$(sha256sum "$work/timeline.jsonl" | cut -d' ' -f1)" == "${jsonl#* }" ]] || die "timeline.jsonl SHA-256 mismatch"
python3 - "$work/timeline.jsonl" <<'PY' || die "unexpected Plaso events"
import collections, json, sys
events = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]
by_parser = collections.Counter(e["parser"] for e in events)
expected = {"text/bash_history": 2, "text/zsh_extended_history": 2, "text/syslog": 1, "bodyfile": 4}
print(dict(by_parser))
assert dict(by_parser) == expected, f"events by parser {dict(by_parser)} != {expected}"
commands = {(e["timestamp"], e.get("command")) for e in events if e["parser"] == "text/bash_history"}
assert (1700000060000000, "cat /etc/passwd") in commands, commands
PY

info "end-to-end checks passed"
