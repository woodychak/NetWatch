#!/usr/bin/env bash
# End-to-end smoke test against the running local stack (docker compose up).
# Usage: ./scripts/smoke.sh   (needs curl + python3; everything stays on 127.0.0.1)
set -uo pipefail
BASE=${BASE:-http://127.0.0.1:8080}
MAILPIT=${MAILPIT:-http://127.0.0.1:8025}
PASS=0; FAIL=0
ok()   { echo "  ✔ $*"; PASS=$((PASS+1)); }
bad()  { echo "  ✘ $*"; FAIL=$((FAIL+1)); }
check(){ if eval "$2"; then ok "$1"; else bad "$1"; fi; }
json() { python3 -c "import sys,json; d=json.load(sys.stdin); print($1)"; }

login() { curl -s "$BASE/api/auth/login" -H 'content-type: application/json' \
  -d "{\"email\":\"$1\",\"password\":\"$2\"}" | json 'd.get("access_token","")'; }

echo "NetWatch smoke test → $BASE"
check "API health" '[ "$(curl -s $BASE/api/health | json "d[\"status\"]")" = ok ]'
ADMIN=$(login admin@netwatch.example.com 'Admin123!')
VIEWER=$(login viewer@acme.example.com 'Viewer123!')
check "admin login" '[ -n "$ADMIN" ]'
check "viewer login" '[ -n "$VIEWER" ]'
bad_login_code() { curl -s -o /dev/null -w '%{http_code}' "$BASE/api/auth/login" -H 'content-type: application/json' \
  -d '{"email":"admin@netwatch.example.com","password":"wrong"}'; }
check "wrong password rejected" '[ "$(bad_login_code)" = 401 ]'
A="Authorization: Bearer $ADMIN"; V="Authorization: Bearer $VIEWER"

DEV=$(curl -s "$BASE/api/devices" -H "$A")
check "6 devices in inventory" '[ "$(echo "$DEV" | json "len(d)")" = 6 ]'
UP=$(echo "$DEV" | json 'sum(1 for x in d if x["status"] in ("up","degraded"))')
check "devices polled and up/degraded ($UP/6)" '[ "$UP" -ge 5 ]'
check "viewer sees only own tenant (4 devices)" '[ "$(curl -s $BASE/api/devices -H "$V" | json "len(d)")" = 4 ]'
check "viewer cannot open other tenant device" '[ "$(curl -s -o /dev/null -w %{http_code} $BASE/api/devices/5 -H "$V")" = 404 ]'
check "viewer cannot change settings" '[ "$(curl -s -o /dev/null -w %{http_code} $BASE/api/settings/smtp -H "$V")" = 403 ]'

AG=$(curl -s "$BASE/api/agents" -H "$A")
check "2 collectors online (mTLS heartbeat)" '[ "$(echo "$AG" | json "sum(1 for x in d if x[\"status\"]==\"online\")")" = 2 ]'

LOGS=$(curl -s "$BASE/api/logs?limit=1" -H "$A" | json 'd["total"]')
check "syslog arriving in ClickHouse ($LOGS rows)" '[ "${LOGS:-0}" -gt 0 ]'
for ip in 10.89.0.11 10.89.0.12 10.89.0.13 10.89.0.14; do
  n=$(curl -s "$BASE/api/logs?limit=1&ip=$ip" -H "$A" | json 'd["total"]')
  check "logs from simulated device $ip ($n)" '[ "${n:-0}" -gt 0 ]'
done

# upload_logs: Acme/HK-DC1 uploads, Globex/SG-DC1 is local-only (seed defaults)
SITES=$(curl -s "$BASE/api/sites" -H "$A")
check "HK-DC1 effective mode = upload" '[ "$(echo "$SITES" | json "[s[\"effective_upload_logs\"] for s in d if s[\"name\"]==\"HK-DC1\"][0]")" = True ]'
check "SG-DC1 effective mode = local-only" '[ "$(echo "$SITES" | json "[s[\"effective_upload_logs\"] for s in d if s[\"name\"]==\"SG-DC1\"][0]")" = False ]'
SINCE=$(python3 -c "from datetime import datetime,timedelta,timezone; print((datetime.now(timezone.utc)-timedelta(minutes=2)).strftime('%Y-%m-%dT%H:%M:%SZ'))")
for ip in 10.89.0.21 10.89.0.22; do  # (older rows may exist from before a switch to local-only)
  n=$(curl -s "$BASE/api/logs?limit=1&ip=$ip&from=$SINCE" -H "$A" | json 'd["total"]')
  check "local-only device $ip: 0 raw logs in central, last 2 min ($n)" '[ "${n:-1}" = 0 ]'
done
check "collector-sg reports log_mode=local" '[ "$(echo "$AG" | json "[a[\"info\"].get(\"log_mode\") for a in d if a[\"site_name\"]==\"SG-DC1\"][0]")" = local ]'
LOCAL=$(docker compose exec -T collector-sg python -m collector.locallogs stats 2>/dev/null | awk '/^rows:/{print $2}')
check "SG-DC1 logs kept on collector ($LOCAL rows)" '[ "${LOCAL:-0}" -gt 0 ]'
SGUP=$(curl -s "$BASE/api/devices?site_id=2" -H "$A" | json 'sum(1 for x in d if x["status"] in ("up","degraded"))')
check "local-only site still reports device status ($SGUP/2 up)" '[ "${SGUP:-0}" -ge 1 ]'
# live search of the SG collector's local store (long-poll over mTLS; nothing stored centrally)
RQ=$(curl -s -X POST "$BASE/api/sites/2/local-logs/query" -H "$A" -H 'content-type: application/json' \
  -d '{"since_minutes":1440,"limit":5}')
check "remote search of SG-DC1 collector returns rows ($(echo "$RQ" | json 'd.get("count")'))" \
  '[ "$(echo "$RQ" | json "d.get(\"count\",0) > 0 and d.get(\"stored_centrally\") is False")" = True ]'
check "remote search scoped (Acme viewer cannot query SG-DC1)" \
  '[ "$(curl -s -o /dev/null -w %{http_code} -X POST $BASE/api/sites/2/local-logs/query -H "$V" -H content-type:application/json -d "{}")" = 404 ]'
# per-site local-log retention managed centrally (collector reports effective values in its heartbeat)
RET=$(curl -s "$BASE/api/sites/2/local-log-retention" -H "$A")
check "collector-sg reports its local-log retention ($(echo "$RET" | json '[(r["retention_days"], r["max_rows"], r["source"]) for r in d["reported"]]'))" \
  '[ "$(echo "$RET" | json "all(r[\"retention_days\"] and r[\"max_rows\"] for r in d[\"reported\"]) and len(d[\"reported\"]) > 0")" = True ]'
put_ret() { curl -s -o /dev/null -w '%{http_code}' -X PUT "$BASE/api/sites/2/local-log-retention" -H "$1" \
  -H 'content-type: application/json' -d "$2"; }
OLD_RET=$(echo "$RET" | json 'json.dumps({"local_log_retention_days": d["local_log_retention_days"], "local_log_max_rows": d["local_log_max_rows"]})')
RET_NEW='{"local_log_retention_days":14,"local_log_max_rows":100000}'; RET_BAD='{"local_log_retention_days":0}'; RET_V='{"local_log_retention_days":3}'
check "admin sets local-log retention (14 d / 100000 rows)" '[ "$(put_ret "$A" "$RET_NEW")" = 200 ]'
check "retention out of range rejected" '[ "$(put_ret "$A" "$RET_BAD")" = 422 ]'
check "viewer cannot change retention" '[ "$(put_ret "$V" "$RET_V")" = 403 ]'
check "viewer cannot read other tenant retention" '[ "$(curl -s -o /dev/null -w %{http_code} $BASE/api/sites/2/local-log-retention -H "$V")" = 404 ]'
check "retention restored" '[ "$(put_ret "$A" "$OLD_RET")" = 200 ]'
# per-site host mappings (hostname -> IP), applied in-process by the collector (mock-web is 10.89.0.30)
HM_BODY='{"hostname":"smoke-intranet.globex.test","ip":"10.89.0.30","note":"smoke"}'
HM=$(curl -s -X POST "$BASE/api/sites/2/hosts" -H "$A" -H 'content-type: application/json' -d "$HM_BODY")
HM_ID=$(echo "$HM" | json 'd.get("id","")')
check "admin adds host mapping ($HM_ID)" '[ -n "$HM_ID" ]'
HM_BAD='{"hostname":"bad_name","ip":"10.0.0.300"}'
check "invalid host mapping rejected" '[ "$(curl -s -o /dev/null -w %{http_code} -X POST $BASE/api/sites/2/hosts -H "$A" -H content-type:application/json -d "$HM_BAD")" = 422 ]'
check "duplicate hostname rejected" '[ "$(curl -s -o /dev/null -w %{http_code} -X POST $BASE/api/sites/2/hosts -H "$A" -H content-type:application/json -d "$HM_BODY")" = 409 ]'
HM_PASTE='{"text":"# hosts\n10.89.0.30  a.globex.test  b.globex.test  # web\n\nnot-an-ip x.globex.test","dry_run":true}'
check "hosts-file paste parsed (dry run: 2 added, 1 problem)" \
  '[ "$(curl -s -X POST $BASE/api/sites/2/hosts/import -H "$A" -H content-type:application/json -d "$HM_PASTE" | json "(len(d[\"added\"]), len(d[\"problems\"]))")" = "(2, 1)" ]'
check "viewer cannot change host mappings" '[ "$(curl -s -o /dev/null -w %{http_code} -X POST $BASE/api/sites/2/hosts -H "$V" -H content-type:application/json -d "$HM_BODY")" = 403 ]'
check "viewer cannot read other tenant host mappings" '[ "$(curl -s -o /dev/null -w %{http_code} $BASE/api/sites/2/hosts -H "$V")" = 404 ]'
HM_APPLIED=False
for _ in $(seq 1 12); do  # collector pulls config on its next heartbeat (≈15 s)
  HM_APPLIED=$(curl -s "$BASE/api/sites/2/hosts" -H "$A" | json 'all(r["applied"] for r in d["reported"]) and len(d["reported"]) > 0')
  [ "$HM_APPLIED" = True ] && break; sleep 5
done
check "collector-sg reports host mappings applied" '[ "$HM_APPLIED" = True ]'
check "host mapping removed again" '[ "$(curl -s -o /dev/null -w %{http_code} -X DELETE $BASE/api/sites/2/hosts/$HM_ID -H "$A")" = 204 ]'
# IT asset register (Globex asset; the Acme viewer must not see or change it)
GX_TID=$(curl -s "$BASE/api/tenants" -H "$A" | json '[t["id"] for t in d if t["name"].startswith("Globex")][0]')
AS_TAG="SMOKE-$RANDOM$RANDOM"
AS_WARRANTY=$(python3 -c "import datetime; print(datetime.date.today() + datetime.timedelta(days=30))")
AS_BODY="{\"tenant_id\":$GX_TID,\"site_id\":2,\"asset_tag\":\"$AS_TAG\",\"name\":\"Smoke server\",\"asset_type\":\"server\",\"ip\":\"10.89.0.22\",\"mac\":\"aa-bb-cc-00-11-22\",\"purchase_date\":\"2025-01-15\",\"warranty_expiry\":\"$AS_WARRANTY\"}"
AS_ID=$(curl -s -X POST "$BASE/api/assets" -H "$A" -H 'content-type: application/json' -d "$AS_BODY" | json 'd.get("id","")')
check "admin creates asset ($AS_TAG)" '[ -n "$AS_ID" ]'
AS_BAD="{\"tenant_id\":$GX_TID,\"asset_tag\":\"$AS_TAG-X\",\"name\":\"x\",\"mac\":\"not-a-mac\"}"
check "invalid asset MAC rejected" '[ "$(curl -s -o /dev/null -w %{http_code} -X POST $BASE/api/assets -H "$A" -H content-type:application/json -d "$AS_BAD")" = 422 ]'
check "duplicate asset tag rejected" '[ "$(curl -s -o /dev/null -w %{http_code} -X POST $BASE/api/assets -H "$A" -H content-type:application/json -d "$AS_BODY")" = 409 ]'
check "asset list filter (warranty expiring)" '[ "$(curl -s "$BASE/api/assets?q=$AS_TAG&warranty=expiring" -H "$A" | json "d[\"total\"]")" = 1 ]'
check "viewer cannot create asset" '[ "$(curl -s -o /dev/null -w %{http_code} -X POST $BASE/api/assets -H "$V" -H content-type:application/json -d "$AS_BODY")" = 403 ]'
check "viewer cannot see other tenant asset (list)" '[ "$(curl -s "$BASE/api/assets?q=$AS_TAG" -H "$V" | json "d[\"total\"]")" = 0 ]'
check "viewer cannot open other tenant asset" '[ "$(curl -s -o /dev/null -w %{http_code} $BASE/api/assets/$AS_ID -H "$V")" = 404 ]'
check "asset CSV export" 'curl -s "$BASE/api/assets/export.csv?q=$AS_TAG" -H "$A" | grep -q "$AS_TAG,Smoke server,Server"'
xlsx_has_tag() { curl -s "$BASE/api/assets/export.xlsx?q=$AS_TAG" -H "$1" | python3 -c "
import io, sys, zipfile
z = zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read()))
print(any('$AS_TAG' in z.read(n).decode() for n in z.namelist() if n.startswith('xl/')))"; }
check "asset Excel export (.xlsx contains the asset)" '[ "$(xlsx_has_tag "$A")" = True ]'
check "viewer Excel export is tenant-scoped" '[ "$(xlsx_has_tag "$V")" = False ]'
check "asset deleted again" '[ "$(curl -s -o /dev/null -w %{http_code} -X DELETE $BASE/api/assets/$AS_ID -H "$A")" = 204 ]'
# network discovery: collector-sg scans the simulated LAN (10.89.0.0/27, docker-internal only)
DS_BODY='{"enabled":true,"subnets":["10.89.0.0/27"],"interval_minutes":0,"snmp_community":"public-sim"}'
DS=$(curl -s -X PUT "$BASE/api/sites/2/discovery" -H "$A" -H 'content-type: application/json' -d "$DS_BODY")
check "admin enables discovery on SG-DC1 (community masked, never returned)" \
  '[ "$(echo "$DS" | json "d[\"snmp_community_set\"] and d[\"snmp_community_masked\"] == \"••••••••\"")" = True ] && ! echo "$DS" | grep -q public-sim'
DS_BAD='{"enabled":true,"subnets":["10.0.0.0/21"]}'
check "discovery subnet larger than /22 rejected" '[ "$(curl -s -o /dev/null -w %{http_code} -X PUT $BASE/api/sites/2/discovery -H "$A" -H content-type:application/json -d "$DS_BAD")" = 422 ]'
check "viewer cannot read other tenant discovery settings" '[ "$(curl -s -o /dev/null -w %{http_code} $BASE/api/sites/2/discovery -H "$V")" = 404 ]'
check "viewer cannot request a scan" '[ "$(curl -s -o /dev/null -w %{http_code} -X POST $BASE/api/sites/2/discovery/scan -H "$V")" = 403 ]'
curl -s -X POST "$BASE/api/sites/2/discovery/scan" -H "$A" >/dev/null
DS_PENDING=True
for _ in $(seq 1 24); do  # config pull (≈15 s) + scan of 30 addresses
  DS_PENDING=$(curl -s "$BASE/api/sites/2/discovery" -H "$A" | json 'd["scan_pending"]')
  [ "$DS_PENDING" = False ] && break; sleep 5
done
check "scan now: collector-sg reported" '[ "$DS_PENDING" = False ]'
DD=$(curl -s "$BASE/api/discovery?site_id=2&status=&limit=100" -H "$A")
check "discovered live hosts with MACs ($(echo "$DD" | json 'd["total"]'))" \
  '[ "$(echo "$DD" | json "d[\"total\"] >= 5 and sum(1 for x in d[\"items\"] if x[\"mac\"]) >= 5")" = True ]'
check "SNMP discovery: FortiGate sim identified as firewall" \
  '[ "$(echo "$DD" | json "[(x[\"snmp\"] or {}).get(\"sys_name\") + \"/\" + x[\"guessed_type\"] for x in d[\"items\"] if x[\"ip\"] == \"10.89.0.12\"][0]")" = hk-fw01/firewall ]'
check "viewer cannot see other tenant discovered devices" '[ "$(curl -s "$BASE/api/discovery?site_id=2&status=" -H "$V" | json "d[\"total\"]")" = 0 ]'
check "SNMP community not in collector / central logs" \
  '[ "$(docker compose logs --since 10m collector-sg central-api 2>&1 | grep -c public-sim)" = 0 ]'
DD_ID=$(echo "$DD" | json '[x["id"] for x in d["items"] if x["ip"] == "10.89.0.12"][0]')
DD_TAG="SMOKEDISC$RANDOM-"
DD_BULK="{\"ids\":[$DD_ID],\"tag_prefix\":\"$DD_TAG\"}"
DD_ASSET=$(curl -s -X POST "$BASE/api/discovery/bulk-add" -H "$A" -H 'content-type: application/json' -d "$DD_BULK" | json 'd["created"][0]["asset_id"] if d.get("created") else ""')
check "add discovered device to assets (bulk add)" '[ -n "$DD_ASSET" ] && [ "$(curl -s $BASE/api/assets/$DD_ASSET -H "$A" | json "d[\"asset_type\"]")" = firewall ]'
# clean up: asset, discovered devices, discovery off (community cleared)
curl -s -o /dev/null -X DELETE "$BASE/api/assets/$DD_ASSET" -H "$A"
curl -s -o /dev/null -X DELETE "$BASE/api/sites/2/discovery/devices" -H "$A"
DS_OFF='{"enabled":false,"subnets":[],"interval_minutes":1440,"snmp_community":""}'
check "discovery switched off again" '[ "$(curl -s -X PUT $BASE/api/sites/2/discovery -H "$A" -H content-type:application/json -d "$DS_OFF" | json "d[\"enabled\"]")" = False ]'

# vendor profiles: SNMP auto-detect (iDRAC + APC simulators), Redfish storage, component alerts, SNMPv3
IDRAC_ID=$(echo "$DEV" | json '[x["id"] for x in d if x["name"]=="hk-esx01-idrac"][0]')
IDRAC_ORIG=$(curl -s "$BASE/api/devices/$IDRAC_ID" -H "$A")
dev_body() { echo "$1" | python3 -c "import sys,json; d=json.load(sys.stdin); o=json.loads(sys.argv[1]); keep=['site_id','name','ip','vendor','device_type','model','poll_snmp','snmp_version','snmp_port','poll_redfish','redfish_url','redfish_username','redfish_verify_tls']; b={k:d[k] for k in keep}; b.update(o); print(json.dumps(b))" "$2"; }
IDRAC_SNMP=$(dev_body "$IDRAC_ORIG" '{"vendor":"auto","poll_snmp":true,"snmp_version":"2c","snmp_community":"public-sim"}')
check "iDRAC: SNMP polling on with vendor auto (Redfish kept)" '[ "$(curl -s -X PUT $BASE/api/devices/$IDRAC_ID -H "$A" -H content-type:application/json -d "$IDRAC_SNMP" | json "d[\"vendor\"]+str(d[\"poll_redfish\"])")" = autoTrue ]'
UPS_BODY='{"site_id":1,"name":"smoke-ups01","ip":"10.89.0.15","device_type":"other","model":"","poll_snmp":true,"snmp_version":"2c","snmp_port":161,"snmp_community":"public-sim"}'
UPS_ID=$(curl -s -X POST "$BASE/api/devices" -H "$A" -H 'content-type: application/json' -d "$UPS_BODY" | json 'd.get("id","")')
check "new device defaults to vendor auto" '[ "$(curl -s $BASE/api/devices/$UPS_ID -H "$A" | json "d[\"vendor\"]")" = auto ]'
for _ in $(seq 1 30); do  # config pull (≈15 s) + one SNMP poll (30 s)
  P=$(curl -s "$BASE/api/devices/$IDRAC_ID" -H "$A" | json 'd["metrics"].get("profile","")')
  U=$(curl -s "$BASE/api/devices/$UPS_ID" -H "$A" | json 'd["metrics"].get("profile","")')
  [ "$P" = dell_idrac ] && [ "$U" = apc ] && break; sleep 4
done
check "auto-detect: iDRAC simulator → Dell iDRAC profile" '[ "$P" = dell_idrac ]'
check "auto-detect: UPS simulator → APC profile" '[ "$U" = apc ]'
IM=$(curl -s "$BASE/api/devices/$IDRAC_ID" -H "$A")
check "iDRAC SNMP: service tag, 2 PSUs, 6 fans, 4 disks, RAID 10 volume" \
  '[ "$(echo "$IM" | json "bool(d[\"metrics\"][\"service_tag\"]) and len(d[\"metrics\"][\"psus\"])==2 and len(d[\"metrics\"][\"fans\"]) in (4,6) and len(d[\"metrics\"][\"disks\"])==4 and d[\"metrics\"][\"volumes\"][0][\"raid\"].startswith(\"RAID 10\")")" = True ]'
for _ in $(seq 1 12); do
  IM=$(curl -s "$BASE/api/devices/$IDRAC_ID" -H "$A")
  [ "$(echo "$IM" | json "sorted(d[\"metrics\"].get(\"sources\",{}))")" = "['redfish', 'snmp']" ] && break; sleep 5
done
check "iDRAC: SNMP + Redfish merged (BIOS, BMC firmware, storage health)" \
  '[ "$(echo "$IM" | json "sorted(d[\"metrics\"][\"sources\"])==[\"redfish\",\"snmp\"] and bool(d[\"metrics\"].get(\"bios_version\")) and d[\"metrics\"].get(\"storage_health\")==\"OK\"")" = True ]'
UM=$(curl -s "$BASE/api/devices/$UPS_ID" -H "$A")
check "APC UPS: battery 100%, on line, runtime + load reported" \
  '[ "$(echo "$UM" | json "d[\"metrics\"][\"ups\"][\"battery_pct\"]==100 and not d[\"metrics\"][\"ups\"][\"on_battery\"] and d[\"metrics\"][\"ups\"][\"runtime_minutes\"]>0 and d[\"metrics\"][\"ups\"][\"load_pct\"]>0")" = True ]'
CRULE=$(curl -s "$BASE/api/alert-rules" -H "$A" | python3 -c "import sys,json; r=[x for x in json.load(sys.stdin) if x['rule_type']=='component_health' and x['enabled']]; print(json.dumps(r[0]) if r else '')")
check "component alert rule present (migration default)" '[ -n "$CRULE" ]'
# the test must be repeatable: no cooldown while it runs (restored below), only alerts raised after this point
rule_put() { echo "$CRULE" | python3 -c "import sys,json; r=json.load(sys.stdin); b={k:r[k] for k in ('tenant_id','name','rule_type','keyword','max_severity','severity','cooldown_seconds','enabled')}; b.update(json.loads(sys.argv[1])); print(json.dumps(b))" "$1"; }
CRULE_ID=$(echo "$CRULE" | json 'd["id"]')
curl -s -o /dev/null -X PUT "$BASE/api/alert-rules/$CRULE_ID" -H "$A" -H 'content-type: application/json' -d "$(rule_put '{"cooldown_seconds":0}')"
ALERT_MARK=$(curl -s "$BASE/api/alerts?limit=1" -H "$A" | json 'd[0]["id"] if d else 0')
# alerts after the mark: alerts_since <title prefix> <text that must appear in title or message>
alerts_since() { curl -s "$BASE/api/alerts?limit=100" -H "$A" | python3 -c "import sys,json; print(sorted({e['severity'] for e in json.load(sys.stdin) if e['id']>$ALERT_MARK and e['title'].startswith(sys.argv[1]) and sys.argv[2] in e['title']+e['message']}))" "$1" "$2"; }
docker compose exec -T sim-idrac python -m sim.ctl disk-fail >/dev/null
docker compose exec -T sim-apc-ups python -m sim.ctl on-battery >/dev/null
for _ in $(seq 1 25); do
  FAULT=$(alerts_since "Hardware FAULT: hk-esx01-idrac" "Physical Disk 0:1:2")
  UPSF=$(alerts_since "Hardware FAULT: smoke-ups01" "on battery")
  UPS_ST=$(curl -s "$BASE/api/devices/$UPS_ID" -H "$A" | json 'd["status"]')
  [ "$FAULT" = "['critical']" ] && [ "$UPSF" = "['warning']" ] && [ "$UPS_ST" = degraded ] && break; sleep 4
done
check "disk failure on iDRAC → Hardware FAULT alert (critical)" '[ "$FAULT" = "['"'"'critical'"'"']" ]'
check "UPS on battery → warning alert + device degraded" '[ "$UPSF" = "['"'"'warning'"'"']" ] && [ "$UPS_ST" = degraded ]'
check "iDRAC status degraded with fault list" \
  '[ "$(curl -s $BASE/api/devices/$IDRAC_ID -H "$A" | json "d[\"status\"]==\"degraded\" and any(f[\"label\"]==\"Physical Disk 0:1:2\" for f in d[\"component_faults\"])")" = True ]'
check "viewer (Acme) sees HK-DC1 hardware health" '[ "$(curl -s $BASE/api/devices/$IDRAC_ID -H "$V" | json "len(d[\"component_faults\"])>0")" = True ]'
docker compose exec -T sim-idrac python -m sim.ctl disk-ok >/dev/null
docker compose exec -T sim-apc-ups python -m sim.ctl on-mains >/dev/null
REC="[]"
for _ in $(seq 1 25); do
  REC=$(alerts_since "Hardware RECOVERED: hk-esx01-idrac" "Physical Disk 0:1:2")
  OPEN=$(curl -s "$BASE/api/devices/$IDRAC_ID" -H "$A" | json 'sum(1 for f in d["component_faults"] if "Disk" in f["label"])')
  [ "$REC" = "['info']" ] && [ "$OPEN" = 0 ] && break; sleep 4
done
check "disk replaced → RECOVERED info alert, disk fault closed" '[ "$REC" = "['"'"'info'"'"']" ] && [ "$OPEN" = 0 ]'
curl -s -o /dev/null -X PUT "$BASE/api/alert-rules/$CRULE_ID" -H "$A" -H 'content-type: application/json' -d "$(rule_put '{}')"
V3_BODY='{"site_id":1,"name":"smoke-v3","ip":"10.89.0.99","vendor":"dell","poll_snmp":true,"snmp_version":"3","snmp_v3":{"username":"nw-ro","auth_protocol":"SHA256","auth_key":"SmokeAuth#123","priv_protocol":"AES","priv_key":"SmokePriv#456"}}'
V3=$(curl -s -X POST "$BASE/api/devices" -H "$A" -H 'content-type: application/json' -d "$V3_BODY")
V3_ID=$(echo "$V3" | json 'd.get("id","")')
check "SNMPv3 SHA-256/AES saved; keys never returned" \
  '[ "$(echo "$V3" | json "d[\"snmp_v3_auth_protocol\"]+d[\"snmp_v3_priv_protocol\"]+str(d[\"snmp_v3_auth_key_set\"])")" = SHA256AESTrue ] && ! (curl -s $BASE/api/devices -H "$A"; echo "$V3") | grep -q "Smoke\(Auth\|Priv\)"'
check "SNMPv3 keys not in central logs" '[ "$(docker compose logs --since 10m central-api 2>&1 | grep -c "Smoke\(Auth\|Priv\)")" = 0 ]'
# clean up: test devices, iDRAC back to its previous settings
curl -s -o /dev/null -X DELETE "$BASE/api/devices/$V3_ID" -H "$A"
curl -s -o /dev/null -X DELETE "$BASE/api/devices/$UPS_ID" -H "$A"
IDRAC_BACK=$(dev_body "$IDRAC_ORIG" '{}')
check "test devices removed, iDRAC settings restored" '[ "$(curl -s -X PUT $BASE/api/devices/$IDRAC_ID -H "$A" -H content-type:application/json -d "$IDRAC_BACK" | json "d[\"vendor\"]+str(d[\"poll_snmp\"])")" = "$(echo "$IDRAC_ORIG" | json "d[\"vendor\"]+str(d[\"poll_snmp\"])")" ] && [ "$(curl -s $BASE/api/devices -H "$A" | json "len(d)")" = 6 ]'

check "CIDR search" '[ "$(curl -s "$BASE/api/logs?limit=1&ip=10.89.0.0/24" -H "$A" | json "d[\"total\"]")" -gt 0 ]'
check "viewer log search scoped (no SG-DC1 IPs)" '[ "$(curl -s "$BASE/api/logs?limit=1&ip=10.89.0.21" -H "$V" | json "d[\"total\"]")" = 0 ]'
MARK="smoke-$RANDOM-$RANDOM"
python3 "$(dirname "$0")/send-syslog.py" --proto udp "$MARK udp" >/dev/null
python3 "$(dirname "$0")/send-syslog.py" --proto tcp "$MARK tcp" >/dev/null
python3 "$(dirname "$0")/send-syslog.py" --proto tls "$MARK tls" >/dev/null
sleep 6
check "Mac → 5514/udp, 5514/tcp, 6514/tls → keyword search" '[ "$(curl -s "$BASE/api/logs?limit=5&q=$MARK" -H "$A" | json "d[\"total\"]")" = 3 ]'
check "CSV export" 'curl -s "$BASE/api/logs/export.csv?q=$MARK" -H "$A" | head -1 | grep -q timestamp_utc'

MON=$(curl -s "$BASE/api/monitors" -H "$A")
check "4 URL monitors" '[ "$(echo "$MON" | json "len(d)")" = 4 ]'
check "URL checks running (status known)" '[ "$(echo "$MON" | json "sum(1 for x in d if x[\"status\"]!=\"unknown\")")" = 4 ]'
check "SSL expiry recorded for HTTPS monitors" '[ "$(echo "$MON" | json "sum(1 for x in d if x[\"ssl_expires_at\"])")" = 2 ]'

smtp_real_host_code() { curl -s -o /dev/null -w '%{http_code}' -X PUT "$BASE/api/settings/smtp" -H "$A" \
  -H 'content-type: application/json' -d '{"host":"smtp.example.com","port":25,"from_addr":"a@example.com"}'; }
check "SMTP locked to Mailpit (real host refused)" '[ "$(smtp_real_host_code)" = 400 ]'
SUBJ_BEFORE=$(curl -s "$MAILPIT/api/v1/messages" | json 'd["total"]')
check "send test email" '[ "$(curl -s -X POST $BASE/api/settings/smtp/test -H "$A" -H content-type:application/json -d "{\"to\":\"smoke@example.com\"}" | json "d.get(\"ok\")")" = True ]'
sleep 1
check "test email captured by Mailpit" '[ "$(curl -s "$MAILPIT/api/v1/messages" | json "d[\"total\"]")" -gt "${SUBJ_BEFORE:-0}" ]'

# Telegram: fake token only, notifications stay disabled and no message is sent (never contacts api.telegram.org).
TG="$BASE/api/settings/telegram"
tg_code() { curl -s -o /dev/null -w '%{http_code}' -X "$1" "$2" -H "$3" -H 'content-type: application/json' ${4:+-d "$4"}; }
check "viewer cannot read Telegram settings" '[ "$(tg_code GET $TG "$V")" = 403 ]'
check "viewer cannot send Telegram test" '[ "$(tg_code POST $TG/test "$V" "{\"chat_id\":\"1\"}")" = 403 ]'
tg_bad_chat() { tg_code POST "$BASE/api/telegram-recipients" "$A" '{"scope":"tenant","scope_id":1,"chat_id":"not a chat"}'; }
check "invalid Telegram chat ID refused" '[ "$(tg_bad_chat)" = 422 ]'
if [ "$(curl -s "$TG" -H "$A" | json 'd["token_set"]')" = False ]; then
  FAKE="123456789:$(printf 'smokeFAKE%.0s' 1 2 3 4)"
  check "Telegram test without a token refused" '[ "$(tg_code POST $TG/test "$A" "{\"chat_id\":\"1\"}")" = 400 ]'
  TG_OUT=$(curl -s -X PUT "$TG" -H "$A" -H 'content-type: application/json' -d "{\"enabled\":false,\"bot_token\":\"$FAKE\"}"; curl -s "$TG" -H "$A")
  check "Telegram token stored write-only" 'echo "$TG_OUT" | grep -q "\"token_set\":true" && ! echo "$TG_OUT" | grep -q smokeFAKE'
  check "Telegram token cleared" '[ "$(curl -s -X PUT "$TG" -H "$A" -H "content-type: application/json" -d "{\"clear_token\":true}" | json "d[\"token_set\"]")" = False ]'
else
  echo "  - Telegram token already configured: token checks skipped, settings left unchanged"
fi

check "nothing listens on host port 514" '! (nc -z -w1 127.0.0.1 514 2>/dev/null)'
check "agent API not exposed on UI port" '[ "$(curl -s -o /dev/null -w %{http_code} $BASE/agent/v1/config)" = 404 ]'

echo; echo "passed: $PASS  failed: $FAIL"
[ "$FAIL" -eq 0 ]
