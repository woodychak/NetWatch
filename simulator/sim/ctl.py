"""Control a running simulator from inside its container:

    docker compose exec sim-fortigate python -m sim.ctl fault     # inject the profile's fault now
    docker compose exec sim-idrac python -m sim.ctl offline       # stop answering SNMP/Redfish/syslog
    docker compose exec sim-idrac python -m sim.ctl online
    docker compose exec sim-idrac python -m sim.ctl status
    docker compose exec sim-idrac python -m sim.ctl psu-fail      # psu-ok / disk-fail / disk-ok (stay until reset)
    docker compose exec sim-apc-ups python -m sim.ctl on-battery  # on-mains
"""
import json
import sys
import urllib.request

cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
req = urllib.request.Request(f"http://127.0.0.1:9100/sim/{cmd}", method="GET" if cmd == "status" else "POST")
print(json.dumps(json.loads(urllib.request.urlopen(req).read()), indent=2))
