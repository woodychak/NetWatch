from collector.syslog_parse import FrameDecoder, parse


def test_rfc5424():
    r = parse(b'<165>1 2026-12-08T11:00:00.003Z hk-esx01-idrac idrac 1234 PSU0003 [meta x="1"] \xef\xbb\xbfPSU failure detected',
              "10.89.0.13")
    assert r["facility"] == 20 and r["severity"] == 5
    assert r["hostname"] == "hk-esx01-idrac" and r["app_name"] == "idrac"
    assert r["message"].startswith("PSU failure detected") and '[meta x="1"]' in r["message"]


def test_rfc3164_with_host_and_tag():
    r = parse("<34>Oct 11 22:14:15 mymachine su[230]: 'su root' failed for lonvick on /dev/pts/8", "1.2.3.4")
    assert (r["facility"], r["severity"]) == (4, 2)
    assert r["hostname"] == "mymachine" and r["app_name"] == "su"
    assert r["message"].startswith("'su root' failed")
    assert r["device_time"] == "Oct 11 22:14:15"


def test_cisco_ios():
    r = parse("<187>2741: hk-core-sw01: *Dec  8 11:00:00.123: %LINK-3-UPDOWN: Interface GigabitEthernet1/0/5, "
              "changed state to down", "10.89.0.11")
    assert r["severity"] == 3 and r["hostname"] == "hk-core-sw01"
    assert r["app_name"] == "LINK-3-UPDOWN"
    assert "changed state to down" in r["message"]


def test_fortigate_kv():
    r = parse('<185>date=2026-12-08 time=11:00:00 devname="hk-fw01" devid="FG200F" logid="0108037893" '
              'type="event" subtype="ha" level="critical" logdesc="HA failover" msg="HA failover: member became primary"',
              "10.89.0.12")
    assert r["hostname"] == "hk-fw01" and r["app_name"] == "fortigate"
    assert r["severity"] == 1  # PRI wins over level
    assert "HA failover" in r["message"] and "subtype=ha" in r["message"]


def test_no_pri_plain_text():
    r = parse("hello world", "127.0.0.1")
    assert r["message"] == "hello world" and r["severity"] == 5


def test_frame_decoder_octet_and_lf():
    d = FrameDecoder()
    a = b"<13>1 - h a - - - hi"
    frames = d.feed(f"{len(a)} ".encode() + a + b"<13>plain line\n<14>par")
    assert frames == [a, b"<13>plain line"]
    assert d.feed(b"tial\n") == [b"<14>partial"]


def test_fortigate_traffic_readable():
    r = parse('<189>date=2026-12-08 time=11:00:00 devname="hk-fw01" logid="0000000013" type="traffic" '
              'subtype="forward" level="notice" srcip=10.10.1.5 srcport=50000 dstip=203.0.113.10 dstport=443 '
              'action="deny" service="HTTPS"', "10.89.0.12")
    assert r["message"].startswith("traffic deny: 10.10.1.5:50000 -> 203.0.113.10:443 HTTPS")
