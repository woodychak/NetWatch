"""SNMP vendor profiles: sysObjectID auto-detection and value mapping for every profile (fake MIB, no
network)."""
import asyncio

import pytest

from collector import snmp_profiles as sp
from collector.snmp_profiles import CRIT, OK, UNKNOWN, WARN


class FakeClient:
    """get/walk over a dict MIB {oid: value}; ``fail`` = table bases that time out."""

    def __init__(self, mib: dict, fail: tuple = ()):
        self.mib = {k.strip("."): v for k, v in mib.items()}
        self.fail = fail
        self.walks: list[str] = []

    async def get(self, oids):
        return {o: self.mib[o] for o in oids if o in self.mib}

    async def walk(self, base, columns):
        self.walks.append(base)
        if base in self.fail:
            raise sp.SnmpError("timeout")
        rows = {}
        for field, col in columns.items():
            prefix = f"{base}.{col}."
            for oid, v in self.mib.items():
                if oid.startswith(prefix):
                    rows.setdefault(oid[len(prefix):], {})[field] = v
        return rows


def run(profile_key: str, mib: dict, **kw) -> dict:
    return asyncio.run(sp.collect(FakeClient(mib, **kw), sp.BY_KEY[profile_key]))


def by_name(items):
    return {i["name"]: i for i in items}


# ------------------------------------------------------------------ detection
SYS_OIDS = {
    "dell_idrac": "1.3.6.1.4.1.674.10892.5",
    "hpe_ilo": "1.3.6.1.4.1.232.9.4.10",
    "lenovo": "1.3.6.1.4.1.19046.11.1",
    "supermicro": "1.3.6.1.4.1.21317.1.1",
    "cisco": "1.3.6.1.4.1.9.1.2694",
    "fortigate": "1.3.6.1.4.1.12356.101.1.2005",
    "aruba": "1.3.6.1.4.1.11.2.3.7.11.160",
    "juniper": "1.3.6.1.4.1.2636.1.1.1.2.164",
    "mikrotik": "1.3.6.1.4.1.14988.1",
    "ubiquiti": "1.3.6.1.4.1.41112",
    "paloalto": "1.3.6.1.4.1.25461.2.3.38",
    "huawei": "1.3.6.1.4.1.2011.2.23.519",
    "synology": "1.3.6.1.4.1.6574.1",
    "qnap": "1.3.6.1.4.1.24681.1",
    "apc": "1.3.6.1.4.1.318.1.3.27",
    "printer": "1.3.6.1.4.1.11.2.3.9.1",
}


@pytest.mark.parametrize("key,oid", sorted(SYS_OIDS.items()))
def test_auto_detect_by_sysobjectid(key, oid):
    assert sp.profile_for("auto", oid, "", {}).key == key


def test_every_profile_is_detectable():
    detectable = set(SYS_OIDS) | {p.key for p in sp.PROFILES if p.probe} | {"generic"}
    assert detectable == {p.key for p in sp.PROFILES}


def test_longest_prefix_wins_procurve_vs_hp_printer():
    assert sp.detect("1.3.6.1.4.1.11.2.3.7.11.160", "").key == "aruba"
    assert sp.detect("1.3.6.1.4.1.11.2.3.9.1", "").key == "printer"
    assert sp.detect("1.3.6.1.4.1.99.1", "").key == "generic"


@pytest.mark.parametrize("descr,key", [
    ("Cisco IOS Software, C2960X Software", "cisco"), ("EdgeOS v2.0.9-hotfix.7", "ubiquiti"),
    ("RouterOS CCR2004-16G-2S+", "mikrotik"), ("Juniper Networks, Inc. ex4300 JUNOS 21.4R3", "juniper"),
    ("Linux UniFi-USW 4.4.153 #1 SMP", "ubiquiti"), ("Palo Alto Networks PA-440 series firewall", "paloalto"),
    ("Huawei Versatile Routing Platform Software VRP (R) software", "huawei"),
])
def test_auto_detect_by_sysdescr_for_net_snmp_based_devices(descr, key):
    assert sp.profile_for("auto", "1.3.6.1.4.1.8072.3.2.10", descr, {}).key == key


@pytest.mark.parametrize("probe,key", [("synology", "synology"), ("qnap", "qnap"), ("apc", "apc"),
                                       ("ups", "ups"), ("printer", "printer")])
def test_auto_detect_by_probe(probe, key):
    assert sp.profile_for("auto", "1.3.6.1.4.1.8072.3.2.10", "Linux nas 4.4", {probe: "x"}).key == key


def test_auto_detect_apc_probe_wins_over_generic_ups():
    assert sp.detect("1.3.6.1.4.1.8072.3.2.10", "", {"apc": "Smart-UPS", "ups": "Smart-UPS"}).key == "apc"


def test_manual_vendor_overrides_detection():
    assert sp.profile_for("dell", "1.3.6.1.4.1.9.1.1", "Cisco IOS", {}).key == "dell_idrac"
    assert sp.profile_for("ibm", "", "", {}).key == "lenovo"
    assert sp.profile_for("other", "1.3.6.1.4.1.674.10892.5", "", {}).key == "generic"
    assert sp.profile_for("unknown-vendor", "1.3.6.1.4.1.674.10892.5", "", {}).key == "generic"
    assert sp.profile_for("auto", "", "", {}).key == "generic"
    assert set(sp.VENDORS) >= {"auto", "dell", "hpe", "lenovo", "ibm", "cisco", "fortinet", "other"}


# ------------------------------------------------------------------ value mapping per profile
IDRAC = "1.3.6.1.4.1.674.10892.5"


def idrac_mib(psu2=3, disk3=3, vdisk=2):
    m = {f"{IDRAC}.2.1.0": 3, f"{IDRAC}.2.3.0": 3, f"{IDRAC}.2.4.0": 4, f"{IDRAC}.1.3.2.0": "ABC1234",
         f"{IDRAC}.1.3.12.0": "PowerEdge R440", f"{IDRAC}.1.1.8.0": "7.00.30.00",
         f"{IDRAC}.4.600.12.1.5.1.1": 3, f"{IDRAC}.4.600.12.1.8.1.1": "PS1 Status",
         f"{IDRAC}.4.600.12.1.5.1.2": psu2, f"{IDRAC}.4.600.12.1.8.1.2": "PS2 Status",
         f"{IDRAC}.4.700.12.1.5.1.1": 3, f"{IDRAC}.4.700.12.1.6.1.1": 7200, f"{IDRAC}.4.700.12.1.8.1.1": "Fan1",
         f"{IDRAC}.4.700.20.1.5.1.1": 4, f"{IDRAC}.4.700.20.1.6.1.1": 452, f"{IDRAC}.4.700.20.1.8.1.1": "CPU1 Temp",
         f"{IDRAC}.4.600.20.1.5.1.1": 3, f"{IDRAC}.4.600.20.1.6.1.1": 12100, f"{IDRAC}.4.600.20.1.8.1.1": "PS1 V",
         f"{IDRAC}.4.1100.50.1.5.1.1": 3, f"{IDRAC}.4.1100.50.1.8.1.1": "DIMM.Socket.A1",
         f"{IDRAC}.4.1100.50.1.5.1.2": 6, f"{IDRAC}.4.1100.50.1.8.1.2": "DIMM.Socket.A2",
         f"{IDRAC}.4.1100.30.1.5.1.1": 3,
         f"{IDRAC}.5.1.20.130.1.1.2.1": "PERC H730P", f"{IDRAC}.5.1.20.130.1.1.38.1": 3,
         f"{IDRAC}.5.1.20.140.1.1.2.1": "VD0", f"{IDRAC}.5.1.20.140.1.1.4.1": vdisk,
         f"{IDRAC}.5.1.20.140.1.1.6.1": 1024, f"{IDRAC}.5.1.20.140.1.1.13.1": 3}
    for i, st in ((1, 3), (2, 3), (3, disk3)):
        m.update({f"{IDRAC}.5.1.20.130.4.1.2.{i}": f"Physical Disk 0:1:{i - 1}",
                  f"{IDRAC}.5.1.20.130.4.1.4.{i}": 7 if st == 5 else 3, f"{IDRAC}.5.1.20.130.4.1.11.{i}": 953344,
                  f"{IDRAC}.5.1.20.130.4.1.24.{i}": st})
    return m


def test_dell_idrac_mapping():
    d = run("dell_idrac", idrac_mib(psu2=5, disk3=5, vdisk=4))
    assert d["health"] == OK and d["power_state"] == "On" and d["model"] == "PowerEdge R440"
    assert d["service_tag"] == "ABC1234" and d["firmware"] == "7.00.30.00"
    assert by_name(d["psus"])["PS2 Status"]["health"] == CRIT
    assert by_name(d["fans"])["Fan1"] == {"name": "Fan1", "health": OK, "rpm": 7200}
    assert by_name(d["temperatures"])["CPU1 Temp"] == {"name": "CPU1 Temp", "health": WARN, "c": 45.2}
    assert by_name(d["voltages"])["PS1 V"]["volts"] == 12.1
    assert by_name(d["dimms"])["DIMM.Socket.A2"]["health"] == CRIT and d["memory_health"] == CRIT
    assert d["cpu_health"] == OK and d["controllers"][0] == {"name": "PERC H730P", "health": OK}
    disk = by_name(d["disks"])["Physical Disk 0:1:2"]
    assert disk["health"] == CRIT and disk["state"] == "failed" and disk["size_bytes"] == 953344 * 1024 * 1024
    assert d["volumes"][0] == {"name": "VD0", "health": CRIT, "state": "degraded", "raid": "RAID 1",
                               "size_bytes": 1024 * 1024 * 1024}
    assert d["temp_c"] == 45.2


def test_failed_table_is_left_out_not_reported_empty():
    d = run("dell_idrac", idrac_mib(), fail=(f"{IDRAC}.4.600.12.1",))
    assert "psus" not in d and d["fans"] and "poll_warnings" in d


CPQ = "1.3.6.1.4.1.232"


def test_hpe_ilo_mapping():
    d = run("hpe_ilo", {
        f"{CPQ}.6.1.3.0": 3, f"{CPQ}.2.2.4.2.0": "ProLiant DL360 Gen10", f"{CPQ}.2.2.2.1.0": "CZ1234",
        f"{CPQ}.6.2.6.7.1.3.0.1": 3, f"{CPQ}.6.2.6.7.1.4.0.1": 3, f"{CPQ}.6.2.6.7.1.9.0.1": 2,
        f"{CPQ}.6.2.6.7.1.3.0.2": 3, f"{CPQ}.6.2.6.7.1.4.0.2": 2, f"{CPQ}.6.2.6.7.1.9.0.2": 1,  # absent fan
        f"{CPQ}.6.2.6.8.1.3.0.1": 11, f"{CPQ}.6.2.6.8.1.4.0.1": 21, f"{CPQ}.6.2.6.8.1.6.0.1": 2,
        f"{CPQ}.6.2.6.8.1.3.0.2": 6, f"{CPQ}.6.2.6.8.1.4.0.2": -99, f"{CPQ}.6.2.6.8.1.6.0.2": 1,  # no reading
        f"{CPQ}.6.2.9.3.1.2.0.1": 1, f"{CPQ}.6.2.9.3.1.3.0.1": 3, f"{CPQ}.6.2.9.3.1.4.0.1": 4,
        f"{CPQ}.6.2.9.3.1.7.0.1": 180,
        f"{CPQ}.3.2.2.1.1.6.0": 2,
        f"{CPQ}.3.2.5.1.1.3.0.1": "EG000600JWJNP", f"{CPQ}.3.2.5.1.1.6.0.1": 4, f"{CPQ}.3.2.5.1.1.45.0.1": 572325,
        f"{CPQ}.3.2.5.1.1.51.0.1": "S0K1", f"{CPQ}.3.2.5.1.1.64.0.1": "Port 1I Box 1 Bay 1",
        f"{CPQ}.3.2.3.1.1.3.0.1": 3, f"{CPQ}.3.2.3.1.1.4.0.1": 7, f"{CPQ}.3.2.3.1.1.9.0.1": 572293,
    })
    assert d["health"] == WARN and d["model"] == "ProLiant DL360 Gen10" and d["serial"] == "CZ1234"
    assert [f["name"] for f in d["fans"]] == ["Fan 0.1 (System)"]
    assert d["temperatures"] == [{"name": "Ambient 0.1", "health": OK, "c": 21}]
    assert d["psus"] == [{"name": "PSU 1", "health": CRIT, "watts": 180}]
    assert d["controllers"][0]["health"] == OK
    assert d["disks"][0]["name"] == "Port 1I Box 1 Bay 1" and d["disks"][0]["health"] == WARN
    assert d["disks"][0]["state"] == "predictive failure"
    assert d["volumes"][0]["state"] == "rebuilding" and d["volumes"][0]["raid"] == "RAID 1/10"


IMM = "1.3.6.1.4.1.2.3.51.3"


def test_lenovo_imm_mapping():
    d = run("lenovo", {f"{IMM}.1.4.1.0": 4,
                       f"{IMM}.1.1.2.1.2.1": "Ambient Temp", f"{IMM}.1.1.2.1.3.1": 24,
                       f"{IMM}.1.3.2.1.2.1": "Fan 1", f"{IMM}.1.3.2.1.3.1": "36 %", f"{IMM}.1.3.2.1.10.1": "Normal",
                       f"{IMM}.1.11.2.1.2.1": "Power Supply 2", f"{IMM}.1.11.2.1.6.1": "Critical"})
    assert d["health"] == WARN
    assert d["temperatures"] == [{"name": "Ambient Temp", "health": OK, "c": 24}]
    assert d["fans"] == [{"name": "Fan 1", "health": OK, "speed": "36 %"}]
    assert d["psus"] == [{"name": "Power Supply 2", "health": CRIT}]


ENT = "1.3.6.1.2.1.47.1.1.1.1"
SENS = "1.3.6.1.2.1.99.1.1.1"


def entity_sensor_mib():
    return {f"{ENT}.5.1": 3, f"{ENT}.7.1": "Chassis", f"{ENT}.11.1": "SN-CHASSIS", f"{ENT}.13.1": "X-1000",
            f"{ENT}.10.1": "5.2.1", f"{ENT}.7.10": "Inlet", f"{ENT}.7.11": "Fan 1", f"{ENT}.7.12": "12V rail",
            f"{SENS}.1.10": 8, f"{SENS}.2.10": 9, f"{SENS}.3.10": 1, f"{SENS}.4.10": 245, f"{SENS}.5.10": 1,
            f"{SENS}.1.11": 10, f"{SENS}.2.11": 9, f"{SENS}.3.11": 0, f"{SENS}.4.11": 5400, f"{SENS}.5.11": 3,
            f"{SENS}.1.12": 4, f"{SENS}.2.12": 8, f"{SENS}.3.12": 0, f"{SENS}.4.12": 12050, f"{SENS}.5.12": 1,
            f"{SENS}.1.13": 8, f"{SENS}.2.13": 9, f"{SENS}.3.13": 0, f"{SENS}.4.13": 99, f"{SENS}.5.13": 2}


def test_supermicro_and_generic_use_entity_sensor_fallback():
    for key in ("supermicro", "generic"):
        d = run(key, entity_sensor_mib())
        assert d["temperatures"] == [{"name": "Inlet", "health": OK, "c": 24.5}]
        assert d["fans"] == [{"name": "Fan 1", "health": CRIT, "rpm": 5400}]
        assert d["voltages"] == [{"name": "12V rail", "health": OK, "volts": 12.05}]
        assert (d["model"], d["serial"], d["firmware"]) == ("X-1000", "SN-CHASSIS", "5.2.1")
        assert d["health"] == CRIT  # derived from components when the device has no overall status


def test_entity_names_not_walked_without_sensors():
    c = FakeClient({"1.3.6.1.2.1.25.3.3.1.2.1": 5})
    asyncio.run(sp.collect(c, sp.BY_KEY["generic"]))
    assert c.walks.count(ENT) == 1  # inventory only, not again for (absent) sensors


def test_entity_inventory_is_cached_between_polls():
    c, cache = FakeClient(entity_sensor_mib()), {}
    asyncio.run(sp.collect(c, sp.BY_KEY["generic"], cache))
    asyncio.run(sp.collect(c, sp.BY_KEY["generic"], cache))
    assert c.walks.count(ENT) == 1 and c.walks.count(SENS) == 2


def test_host_resources_cpu_memory_storage():
    hr = "1.3.6.1.2.1.25"
    d = run("generic", {
        f"{hr}.3.3.1.2.196608": 10, f"{hr}.3.3.1.2.196609": 30,
        f"{hr}.2.3.1.2.1": f"{hr}.2.1.2", f"{hr}.2.3.1.3.1": "Physical memory", f"{hr}.2.3.1.4.1": 1024,
        f"{hr}.2.3.1.5.1": 8000000, f"{hr}.2.3.1.6.1": 2000000,
        f"{hr}.2.3.1.2.31": f"{hr}.2.1.4", f"{hr}.2.3.1.3.31": "/", f"{hr}.2.3.1.4.31": 4096,
        f"{hr}.2.3.1.5.31": 1000, f"{hr}.2.3.1.6.31": 250,
        f"{hr}.2.3.1.2.32": f"{hr}.2.1.4", f"{hr}.2.3.1.3.32": "/empty", f"{hr}.2.3.1.4.32": 4096,
        f"{hr}.2.3.1.5.32": 0, f"{hr}.2.3.1.6.32": 0,
    })
    assert d["cpu_pct"] == 20.0 and d["mem_pct"] == 25.0 and d["mem_total_bytes"] == 8000000 * 1024
    assert d["storage"] == [{"name": "/", "size_bytes": 4096000, "used_bytes": 1024000, "pct": 25.0}]


def test_ucd_memory_preferred_for_linux():
    d = run("ubiquiti", {"1.3.6.1.4.1.2021.4.5.0": 1000000, "1.3.6.1.4.1.2021.4.6.0": 100000,
                         "1.3.6.1.4.1.2021.4.14.0": 50000, "1.3.6.1.4.1.2021.4.15.0": 350000,
                         "1.3.6.1.4.1.2021.11.11.0": 93})
    assert d["mem_pct"] == 50.0 and d["cpu_pct"] == 7


def test_cisco_envmon_and_fru_fallback():
    env, fru = "1.3.6.1.4.1.9.9.13.1", "1.3.6.1.4.1.9.9.117.1"
    d = run("cisco", {
        "1.3.6.1.4.1.9.9.109.1.1.1.1.6.1": 50, "1.3.6.1.4.1.9.9.109.1.1.1.1.7.1": 12,
        "1.3.6.1.4.1.9.9.48.1.1.1.2.1": "Processor", "1.3.6.1.4.1.9.9.48.1.1.1.5.1": 300,
        "1.3.6.1.4.1.9.9.48.1.1.1.6.1": 700,
        f"{env}.3.1.2.1": "Inlet", f"{env}.3.1.3.1": 31, f"{env}.3.1.6.1": 2,
        f"{env}.3.1.2.2": "absent", f"{env}.3.1.3.2": 0, f"{env}.3.1.6.2": 5,
        f"{env}.4.1.2.1": "FAN 1", f"{env}.4.1.3.1": 6,
        # no ENVMON PSU table: CISCO-ENTITY-FRU-CONTROL power status of class powerSupply entities
        f"{fru}.1.2.1.2.1001": 2, f"{fru}.1.2.1.2.1002": 8, f"{fru}.1.2.1.2.1003": 2,
        f"{ENT}.5.1001": 6, f"{ENT}.7.1001": "PS A", f"{ENT}.5.1002": 6, f"{ENT}.7.1002": "PS B",
        f"{ENT}.5.1003": 9, f"{ENT}.7.1003": "Linecard",
    })
    assert d["cpu_pct"] == 12 and d["mem_pct"] == 30.0
    assert d["temperatures"] == [{"name": "Inlet", "health": WARN, "c": 31}]
    assert d["fans"] == [{"name": "FAN 1", "health": CRIT}]
    assert d["psus"] == [{"name": "PS A", "health": OK}, {"name": "PS B", "health": CRIT}]


def test_fortigate_sensors_ha_and_resources():
    fg, hw, ha = "1.3.6.1.4.1.12356.101", "1.3.6.1.4.1.12356.101.4.3.2.1", "1.3.6.1.4.1.12356.101.13.2.1.1"
    d = run("fortigate", {
        f"{fg}.4.1.3.0": 7, f"{fg}.4.1.4.0": 41, f"{fg}.4.1.5.0": 4194304, f"{fg}.4.1.6.0": 100,
        f"{fg}.4.1.7.0": 1000, f"{fg}.4.1.8.0": 1234, f"{fg}.4.1.1.0": "v7.4.5", f"{fg}.13.1.1.0": 3,
        "1.3.6.1.4.1.12356.100.1.1.1.0": "FGT60F123",
        f"{hw}.2.1": "CPU ON-DIE Temp", f"{hw}.3.1": "48", f"{hw}.4.1": 0,
        f"{hw}.2.2": "FAN1", f"{hw}.3.2": "5100", f"{hw}.4.2": 1,
        f"{hw}.2.3": "PS2 Status", f"{hw}.3.3": "0", f"{hw}.4.3": 1,
        f"{hw}.2.4": "+3.3V", f"{hw}.3.4": "3.31", f"{hw}.4.4": 0,
        f"{ha}.2.1": "FGT60F123", f"{ha}.11.1": "fw-a", f"{ha}.12.1": 1,
        f"{ha}.2.2": "FGT60F456", f"{ha}.11.2": "fw-b", f"{ha}.12.2": 0,
    })
    assert (d["cpu_pct"], d["mem_pct"], d["sessions"], d["ha_mode"]) == (7, 41, 1234, "active-passive")
    assert d["mem_total_bytes"] == 4194304 * 1024 and d["storage"][0]["pct"] == 10.0
    assert d["serial"] == "FGT60F123" and d["firmware"] == "v7.4.5"
    assert d["temperatures"] == [{"name": "CPU ON-DIE Temp", "health": OK, "c": 48}]
    assert d["fans"] == [{"name": "FAN1", "health": CRIT, "rpm": 5100}]
    assert d["psus"] == [{"name": "PS2 Status", "health": CRIT}]
    assert d["voltages"] == [{"name": "+3.3V", "health": OK, "volts": 3.31}]
    assert by_name(d["ha_members"])["fw-b"]["health"] == WARN


def test_aruba_procurve():
    d = run("aruba", {"1.3.6.1.4.1.11.2.14.11.5.1.9.6.1.0": 9,
                      "1.3.6.1.4.1.11.2.14.11.5.1.1.2.1.1.1.5.1": 1000, "1.3.6.1.4.1.11.2.14.11.5.1.1.2.1.1.1.6.1": 400,
                      "1.3.6.1.4.1.11.2.14.11.1.2.6.1.4.1": 4, "1.3.6.1.4.1.11.2.14.11.1.2.6.1.7.1": "Fan Sensor",
                      "1.3.6.1.4.1.11.2.14.11.1.2.6.1.4.2": 2, "1.3.6.1.4.1.11.2.14.11.1.2.6.1.7.2": "Power Supply Sensor",
                      "1.3.6.1.4.1.11.2.14.11.1.2.6.1.4.3": 5, "1.3.6.1.4.1.11.2.14.11.1.2.6.1.7.3": "Power Supply 2",
                      "1.3.6.1.4.1.11.2.14.11.1.2.6.1.4.4": 3, "1.3.6.1.4.1.11.2.14.11.1.2.6.1.7.4": "Over-temperature Sensor"})
    assert d["cpu_pct"] == 9 and d["mem_pct"] == 60.0
    assert d["fans"] == [{"name": "Fan Sensor", "health": OK}]
    assert d["psus"] == [{"name": "Power Supply Sensor", "health": CRIT}]  # not-present sensor skipped
    assert d["temperatures"] == [{"name": "Over-temperature Sensor", "health": WARN}]


def test_juniper():
    op = "1.3.6.1.4.1.2636.3.1.13.1"
    d = run("juniper", {"1.3.6.1.4.1.2636.3.1.2.0": "Juniper EX4300-48T", "1.3.6.1.4.1.2636.3.1.3.0": "PE3714",
                        "1.3.6.1.4.1.2636.3.4.2.2.1.0": 3, "1.3.6.1.4.1.2636.3.4.2.3.1.0": 2,
                        f"{op}.5.9.1.0.0": "Routing Engine 0", f"{op}.6.9.1.0.0": 2, f"{op}.7.9.1.0.0": 44,
                        f"{op}.8.9.1.0.0": 17, f"{op}.11.9.1.0.0": 61,
                        f"{op}.5.4.1.1.0": "Fan Tray 0", f"{op}.6.4.1.1.0": 6, f"{op}.7.4.1.1.0": 0,
                        f"{op}.5.2.1.0.0": "Power Supply 0", f"{op}.6.2.1.0.0": 2, f"{op}.7.2.1.0.0": 30})
    assert (d["cpu_pct"], d["mem_pct"], d["serial"], d["health"]) == (17, 61, "PE3714", WARN)
    assert d["fans"] == [{"name": "Fan Tray 0", "health": CRIT}]
    assert d["psus"] == [{"name": "Power Supply 0", "health": OK}]
    assert {t["name"] for t in d["temperatures"]} == {"Routing Engine 0", "Power Supply 0"}


def test_mikrotik_gauges():
    g = "1.3.6.1.4.1.14988.1.1.3.100.1"
    d = run("mikrotik", {"1.3.6.1.4.1.14988.1.1.7.3.0": "HE108XYZ", "1.3.6.1.4.1.14988.1.1.7.4.0": "7.14.3",
                         f"{g}.2.1": "cpu-temperature", f"{g}.3.1": 52, f"{g}.4.1": 1,
                         f"{g}.2.2": "fan1-speed", f"{g}.3.2": 3200, f"{g}.4.2": 2,
                         f"{g}.2.3": "voltage", f"{g}.3.3": 241, f"{g}.4.3": 3,
                         f"{g}.2.4": "psu1-state", f"{g}.3.4": 0, f"{g}.4.4": 6})
    assert d["serial"] == "HE108XYZ" and d["firmware"] == "7.14.3"
    assert d["temperatures"] == [{"name": "cpu-temperature", "health": OK, "c": 52}]
    assert d["fans"] == [{"name": "fan1-speed", "health": OK, "rpm": 3200}]
    assert d["voltages"] == [{"name": "voltage", "health": OK, "volts": 24.1}]
    d2 = run("mikrotik", {"1.3.6.1.4.1.14988.1.1.3.10.0": 415})  # RouterOS 6: scalar in 0.1 C
    assert d2["temperatures"] == [{"name": "Board", "health": OK, "c": 41.5}]


def test_paloalto():
    pan = "1.3.6.1.4.1.25461.2.1.2"
    d = run("paloalto", {f"{pan}.1.1.0": "11.1.2", f"{pan}.1.3.0": "0123456789", f"{pan}.1.11.0": "active",
                         f"{pan}.1.12.0": "suspended", f"{pan}.1.13.0": "Active-Passive",
                         f"{pan}.3.1.0": 3, f"{pan}.3.3.0": 4521})
    assert (d["firmware"], d["serial"], d["sessions"], d["session_util_pct"]) == ("11.1.2", "0123456789", 4521, 3)
    assert by_name(d["ha_members"]) == {"local": {"name": "local", "health": OK, "state": "active"},
                                        "peer": {"name": "peer", "health": WARN, "state": "suspended"}}


def test_huawei():
    hw = "1.3.6.1.4.1.2011.5.25.31.1.1"
    d = run("huawei", {f"{hw}.1.1.5.67108867": 23, f"{hw}.1.1.7.67108867": 48, f"{hw}.1.1.11.67108867": 41,
                       f"{hw}.1.1.5.67108868": 0, f"{hw}.1.1.11.67108868": 0, f"{ENT}.7.67108867": "MPU Board 0",
                       f"{hw}.10.1.5.0.1": 40, f"{hw}.10.1.7.0.1": 1, f"{hw}.10.1.7.0.2": 2})
    assert (d["cpu_pct"], d["mem_pct"]) == (23, 48)
    assert d["temperatures"] == [{"name": "MPU Board 0", "health": OK, "c": 41}]
    assert [f["health"] for f in d["fans"]] == [OK, CRIT]


def test_synology():
    syn = "1.3.6.1.4.1.6574"
    d = run("synology", {f"{syn}.1.1.0": 1, f"{syn}.1.2.0": 41, f"{syn}.1.3.0": 1, f"{syn}.1.4.1.0": 2,
                         f"{syn}.1.4.2.0": 1, f"{syn}.1.5.1.0": "DS920+", f"{syn}.1.5.2.0": "21A0QBR",
                         f"{syn}.1.5.3.0": "DSM 7.2.1",
                         f"{syn}.2.1.1.2.0": "Disk 1", f"{syn}.2.1.1.3.0": "WD40EFRX", f"{syn}.2.1.1.5.0": 1,
                         f"{syn}.2.1.1.6.0": 33, f"{syn}.2.1.1.2.1": "Disk 2", f"{syn}.2.1.1.5.1": 5,
                         f"{syn}.3.1.1.2.0": "Volume 1", f"{syn}.3.1.1.3.0": 11, f"{syn}.3.1.1.4.0": 10 ** 12,
                         f"{syn}.3.1.1.5.0": 4 * 10 ** 12})
    assert (d["health"], d["model"], d["serial"], d["firmware"]) == (OK, "DS920+", "21A0QBR", "DSM 7.2.1")
    assert by_name(d["fans"])["System fan"]["health"] == CRIT
    assert by_name(d["disks"])["Disk 1"] == {"name": "Disk 1", "health": OK, "state": "normal", "model": "WD40EFRX",
                                             "temp_c": 33}
    assert by_name(d["disks"])["Disk 2"]["health"] == CRIT
    assert d["volumes"][0]["health"] == CRIT and d["volumes"][0]["state"] == "degraded"
    assert d["temperatures"][0]["c"] == 41 and d["psus"] == [{"name": "Power", "health": OK}]


def test_qnap_parses_unit_strings():
    q = "1.3.6.1.4.1.24681.1.2"
    d = run("qnap", {f"{q}.1.0": "7.5 %", f"{q}.2.0": "3.8 GB", f"{q}.3.0": "1945.6 MB", f"{q}.6.0": "41 C/105 F",
                     f"{q}.12.0": "TS-453D", f"{q}.11.1.2.1": "HDD1", f"{q}.11.1.3.1": "35 C/95 F",
                     f"{q}.11.1.5.1": "ST4000VN008", f"{q}.11.1.7.1": "GOOD",
                     f"{q}.11.1.2.2": "HDD2", f"{q}.11.1.7.2": "--", f"{q}.11.1.2.3": "HDD3", f"{q}.11.1.7.3": "Abnormal",
                     f"{q}.15.1.2.1": "System FAN", f"{q}.15.1.3.1": "1080 RPM"})
    assert d["cpu_pct"] == 7.5 and d["model"] == "TS-453D" and d["mem_pct"] == 50.0
    assert d["temperatures"] == [{"name": "System", "health": OK, "c": 41}]
    assert [(x["name"], x["health"]) for x in d["disks"]] == [("HDD1", OK), ("HDD3", CRIT)]  # empty bay skipped
    assert d["disks"][0]["temp_c"] == 35 and d["fans"][0]["rpm"] == 1080


APC = "1.3.6.1.4.1.318.1.1.1"


def apc_mib(out_status=2, batt=2, replace=1, capacity=100):
    return {f"{APC}.1.1.1.0": "Smart-UPS 1500", f"{APC}.1.2.1.0": "UPS 09.3", f"{APC}.1.2.3.0": "AS123",
            f"{APC}.2.1.1.0": batt, f"{APC}.2.2.1.0": capacity, f"{APC}.2.2.2.0": 25, f"{APC}.2.2.3.0": 252000,
            f"{APC}.2.2.4.0": replace, f"{APC}.3.2.1.0": 231, f"{APC}.4.1.1.0": out_status, f"{APC}.4.2.1.0": 230,
            f"{APC}.4.2.3.0": 34}


def test_apc_ups_on_line():
    d = run("apc", apc_mib())
    assert d["ups"] == {"battery_pct": 100, "runtime_minutes": 42, "load_pct": 34, "input_v": 231, "output_v": 230,
                        "on_battery": False, "battery_status": "normal", "replace_battery": False,
                        "output_status": "on line", "temp_c": 25, "health": OK}
    assert (d["model"], d["serial"], d["firmware"], d["health"]) == ("Smart-UPS 1500", "AS123", "UPS 09.3", OK)


@pytest.mark.parametrize("kw,health", [({"out_status": 3}, WARN), ({"replace": 2}, WARN),
                                       ({"out_status": 3, "batt": 3}, CRIT), ({"out_status": 10}, CRIT)])
def test_apc_ups_alarms(kw, health):
    d = run("apc", apc_mib(**kw))
    assert d["ups"]["health"] == health and d["health"] == health


def test_generic_ups_mib():
    u = "1.3.6.1.2.1.33.1"
    d = run("ups", {f"{u}.1.2.0": "Eaton 5PX", f"{u}.2.1.0": 2, f"{u}.2.3.0": 30, f"{u}.2.4.0": 87,
                    f"{u}.4.1.0": 5, f"{u}.3.3.1.3.1": 0, f"{u}.4.4.1.2.1": 229, f"{u}.4.4.1.5.1": 41})
    assert d["ups"]["on_battery"] is True and d["ups"]["battery_pct"] == 87 and d["ups"]["runtime_minutes"] == 30
    assert d["ups"]["output_v"] == 229 and d["ups"]["load_pct"] == 41 and d["ups"]["health"] == WARN
    assert d["model"] == "Eaton 5PX"


def test_printer_supplies():
    s = "1.3.6.1.2.1.43.11.1.1"
    d = run("printer", {"1.3.6.1.2.1.25.3.5.1.1.1": 3, "1.3.6.1.2.1.25.3.2.1.5.1": 3,
                        "1.3.6.1.2.1.43.5.1.1.17.1": "VNB3K12345",
                        f"{s}.4.1.1": 3, f"{s}.6.1.1": "Black Toner", f"{s}.8.1.1": 100, f"{s}.9.1.1": 8,
                        f"{s}.4.1.2": 3, f"{s}.6.1.2": "Cyan Toner", f"{s}.8.1.2": 100, f"{s}.9.1.2": 64,
                        f"{s}.4.1.3": 3, f"{s}.6.1.3": "Drum", f"{s}.8.1.3": -2, f"{s}.9.1.3": -3,
                        f"{s}.4.1.4": 4, f"{s}.6.1.4": "Waste Toner Box", f"{s}.8.1.4": 100, f"{s}.9.1.4": 95})
    sup = by_name(d["supplies"])
    assert sup["Black Toner"] == {"name": "Black Toner", "health": WARN, "level_pct": 8, "kind": "supply"}
    assert sup["Cyan Toner"]["health"] == OK and sup["Drum"]["state"] == "some remaining"
    assert sup["Waste Toner Box"]["health"] == WARN and sup["Waste Toner Box"]["kind"] == "waste"
    assert (d["printer_status"], d["health"], d["serial"]) == ("idle", WARN, "VNB3K12345")


def test_vendor_module_wins_over_fallback_modules():
    d = run("dell_idrac", {**idrac_mib(), **entity_sensor_mib()})
    assert d["model"] == "PowerEdge R440"            # vendor scalar beats ENTITY-MIB inventory
    assert {t["name"] for t in d["temperatures"]} == {"CPU1 Temp"}  # ENTITY-SENSOR only fills gaps


def test_deadline_skips_remaining_tables():
    d = asyncio.run(sp.collect(FakeClient(idrac_mib()), sp.BY_KEY["dell_idrac"], deadline=0))
    assert "psus" not in d and d["service_tag"] == "ABC1234" and "poll_warnings" in d


@pytest.mark.parametrize("v,n", [("45 C/113 F", 45), ("1.8 %", 1.8), (" -3 ", -3), ("n/a", None), (None, None)])
def test_num(v, n):
    assert sp.num(v) == n


def test_health_text_and_worst():
    assert [sp.health_text(x) for x in ("Normal", "GOOD", "Warning", "Critical", "Abnormal", "--", "Foo")] == \
        [OK, OK, WARN, CRIT, CRIT, None, UNKNOWN]
    assert sp.worst(None, OK, WARN, UNKNOWN) == WARN and sp.worst(UNKNOWN) == UNKNOWN and sp.worst() is None
