"""Redfish poller (mock HTTP: DMTF Storage and HPE SmartStorage) and SNMPv3 auth parameters."""
import asyncio

import httpx
import pytest

from collector import redfish_poller, snmp_poller

SYS = "/redfish/v1/Systems/System.Embedded.1"


def dell_tree(disk_health="OK"):
    st = f"{SYS}/Storage/RAID.SL.3-1"
    return {
        "/redfish/v1/Systems": {"Members": [{"@odata.id": SYS}]},
        "/redfish/v1/Chassis": {"Members": [{"@odata.id": "/redfish/v1/Chassis/1"}]},
        SYS: {"Manufacturer": "Dell Inc.", "Model": "PowerEdge R440", "SerialNumber": "CN7016", "SKU": "7XYZ123",
              "BiosVersion": "2.19.1", "PowerState": "On", "Status": {"Health": "OK", "HealthRollup": "Critical"},
              "ProcessorSummary": {"Count": 2, "Status": {"HealthRollup": "OK"}},
              "MemorySummary": {"TotalSystemMemoryGiB": 64, "Status": {"HealthRollup": "Warning"}},
              "Storage": {"@odata.id": f"{SYS}/Storage"}},
        "/redfish/v1/Chassis/1/Thermal": {"Temperatures": [{"Name": "Inlet", "ReadingCelsius": 22,
                                                            "Status": {"Health": "OK"}}],
                                          "Fans": [{"Name": "Fan1", "Reading": 6000, "Status": {"Health": "OK"}},
                                                   {"Name": "Fan9", "Status": {"State": "Absent"}}]},
        "/redfish/v1/Chassis/1/Power": {"PowerControl": [{"PowerConsumedWatts": 150}],
                                        "PowerSupplies": [{"Name": "PS1", "Status": {"State": "Enabled",
                                                                                     "Health": "OK"}}]},
        f"{SYS}/Storage": {"Members": [{"@odata.id": st}]},
        st: {"Name": "PERC H730P", "Status": {"HealthRollup": "Critical"},
             "StorageControllers": [{"Name": "PERC H730P", "FirmwareVersion": "25.5", "Status": {"Health": "OK"}}],
             "Drives": [{"@odata.id": f"{st}/Drives/0"}, {"@odata.id": f"{st}/Drives/1"}],
             "Volumes": {"@odata.id": f"{st}/Volumes"}},
        f"{st}/Drives/0": {"Name": "Disk 0", "Model": "ST600", "CapacityBytes": 600, "Status": {"Health": "OK"}},
        f"{st}/Drives/1": {"Name": "Disk 1", "Status": {"State": "Enabled", "Health": disk_health}},
        f"{st}/Volumes": {"Members": [{"@odata.id": f"{st}/Volumes/0"}]},
        f"{st}/Volumes/0": {"Name": "VD0", "RAIDType": "RAID1", "Status": {"Health": "Warning"}},
        "/redfish/v1/Managers": {"Members": [{"@odata.id": "/redfish/v1/Managers/iDRAC.Embedded.1"}]},
        "/redfish/v1/Managers/iDRAC.Embedded.1": {"FirmwareVersion": "6.10.30.00"},
    }


def poll_with(tree, dev_id=1):
    calls = []

    def handler(req: httpx.Request):
        calls.append(req.url.path)
        body = tree.get(req.url.path)
        return httpx.Response(200, json=body) if body is not None else httpx.Response(404)

    real = httpx.AsyncClient

    class Client(real):
        def __init__(self, **kw):
            kw.pop("verify", None)
            super().__init__(transport=httpx.MockTransport(handler), **kw)

    redfish_poller.httpx.AsyncClient = Client
    try:
        r = asyncio.run(redfish_poller.poll({"id": dev_id, "redfish": {"url": "https://bmc", "username": "u",
                                                                        "password": "p"}}))
    finally:
        redfish_poller.httpx.AsyncClient = real
    return r, calls


def test_redfish_dell_storage_health_and_inventory():
    redfish_poller._detail.clear()
    r, _ = poll_with(dell_tree(disk_health="Critical"))
    d = r["data"]
    assert r["reachable"] and d["service_tag"] == "7XYZ123" and d["serial"] == "CN7016"
    assert (d["bios_version"], d["firmware"]) == ("2.19.1", "6.10.30.00")
    assert (d["health"], d["cpu_health"], d["memory_health"], d["storage_health"]) == ("Critical", "OK", "Warning",
                                                                                        "Critical")
    assert d["controllers"] == [{"name": "PERC H730P", "health": "OK", "firmware": "25.5"}]
    assert [(x["name"], x["health"]) for x in d["disks"]] == [("Disk 0", "OK"), ("Disk 1", "Critical")]
    assert d["volumes"] == [{"name": "VD0", "health": "Warning", "raid": "RAID 1"}]
    assert [f["name"] for f in d["fans"]] == ["Fan1"]  # absent fan slot left out


def test_redfish_storage_detail_is_cached():
    redfish_poller._detail.clear()
    _, first = poll_with(dell_tree(), dev_id=7)
    _, second = poll_with(dell_tree(), dev_id=7)
    assert any("Drives" in c for c in first) and not any("Drives" in c for c in second)
    assert len(second) < len(first)


def test_redfish_hpe_smartstorage_fallback():
    redfish_poller._detail.clear()
    s = "/redfish/v1/Systems/1"
    ac = f"{s}/SmartStorage/ArrayControllers"
    tree = {
        "/redfish/v1/Systems": {"Members": [{"@odata.id": s}]},
        "/redfish/v1/Chassis": {"Members": []},
        s: {"Manufacturer": "HPE", "Model": "ProLiant DL380 Gen10", "SerialNumber": "CZJ1", "Status": {"Health": "OK"},
            "Oem": {"Hpe": {"Links": {"SmartStorage": {"@odata.id": f"{s}/SmartStorage"}}}}},
        f"{s}/SmartStorage": {"Links": {"ArrayControllers": {"@odata.id": ac}}},
        ac: {"Members": [{"@odata.id": f"{ac}/0"}]},
        f"{ac}/0": {"Model": "HPE Smart Array P408i-a SR Gen10", "Status": {"Health": "OK"},
                    "Links": {"PhysicalDrives": {"@odata.id": f"{ac}/0/DiskDrives"},
                              "LogicalDrives": {"@odata.id": f"{ac}/0/LogicalDrives"}}},
        f"{ac}/0/DiskDrives": {"Members": [{"@odata.id": f"{ac}/0/DiskDrives/0"}]},
        f"{ac}/0/DiskDrives/0": {"Location": "1I:1:1", "CapacityMiB": 572325, "Status": {"Health": "Warning"}},
        f"{ac}/0/LogicalDrives": {"Members": [{"@odata.id": f"{ac}/0/LogicalDrives/1"}]},
        f"{ac}/0/LogicalDrives/1": {"LogicalDriveNumber": 1, "Raid": "1", "Status": {"Health": "OK"}},
    }
    d = poll_with(tree)[0]["data"]
    assert d["controllers"][0]["name"] == "HPE Smart Array P408i-a SR Gen10"
    assert d["disks"] == [{"name": "1I:1:1", "health": "Warning", "size_bytes": 572325 * 1024 * 1024}]
    assert d["volumes"] == [{"name": "Logical drive 1", "health": "OK", "raid": "RAID 1"}]
    assert "service_tag" not in d  # only Dell reports the service tag in SKU


def test_redfish_http_error_is_unreachable():
    redfish_poller._detail.clear()
    r, _ = poll_with({})
    assert r == {"reachable": False, "error": "Redfish HTTP 404", "data": {}}


# ------------------------------------------------------------------ SNMPv3 auth parameters
def usm(v3):
    return snmp_poller.auth_data({"version": "3", "v3": v3})


@pytest.mark.parametrize("auth,priv,auth_oid,priv_oid", [
    ("SHA", "AES", snmp_poller.usmHMACSHAAuthProtocol, snmp_poller.usmAesCfb128Protocol),
    ("MD5", "DES", snmp_poller.usmHMACMD5AuthProtocol, snmp_poller.usmDESPrivProtocol),
    ("SHA256", "AES", snmp_poller.usmHMAC192SHA256AuthProtocol, snmp_poller.usmAesCfb128Protocol),
])
def test_snmpv3_auth_priv(auth, priv, auth_oid, priv_oid):
    u = usm({"username": "nw", "auth_protocol": auth, "auth_key": "authkey123", "priv_protocol": priv,
             "priv_key": "privkey123"})
    assert (str(u.userName), u.authentication_protocol, u.privacy_protocol) == ("nw", auth_oid, priv_oid)


def test_snmpv3_auth_no_priv_and_no_auth():
    u = usm({"username": "nw", "auth_protocol": "SHA", "auth_key": "authkey123", "priv_protocol": "NONE",
             "priv_key": "leftover1"})
    assert u.privacy_protocol == snmp_poller.usmNoPrivProtocol and u.authentication_protocol == snmp_poller.usmHMACSHAAuthProtocol
    u = usm({"username": "nw", "auth_protocol": "SHA", "priv_protocol": "AES"})
    assert u.authentication_protocol == snmp_poller.usmNoAuthProtocol and u.privacy_protocol == snmp_poller.usmNoPrivProtocol


def test_snmpv2c_community():
    c = snmp_poller.auth_data({"version": "2c", "community": "s3cret"})
    assert str(c.communityName) == "s3cret" and c.message_processing_model == 1
