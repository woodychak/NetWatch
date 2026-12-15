"""Minimal dynamic SNMP v1/v2c agent (GET / GETNEXT / GETBULK) built on pysnmp's low-level API.

Values are callables so CPU, temperature, uptime and interface states change over time.
"""
import asyncio
import logging
from bisect import bisect_right

from pyasn1.codec.ber import decoder, encoder
from pysnmp.proto import api

log = logging.getLogger("sim.snmp")
v2c = api.v2c


def oid(s: str) -> tuple[int, ...]:
    return tuple(int(x) for x in s.strip(".").split("."))


class Mib:
    def __init__(self) -> None:
        self.entries: dict[tuple, callable] = {}
        self._sorted: list[tuple] = []

    def set(self, o: str, fn) -> None:
        self.entries[oid(o)] = fn if callable(fn) else (lambda v=fn: v)
        self._sorted = sorted(self.entries)

    def get(self, o: tuple):
        fn = self.entries.get(o)
        return fn() if fn else None

    def next(self, o: tuple):
        i = bisect_right(self._sorted, o)
        if i >= len(self._sorted):
            return None, None
        k = self._sorted[i]
        return k, self.entries[k]()


class SnmpAgent(asyncio.DatagramProtocol):
    def __init__(self, mib: Mib, community: str, is_online) -> None:
        self.mib, self.community, self.is_online = mib, community, is_online
        self.transport = None

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        if not self.is_online():
            return  # simulate an unreachable device: no answer at all
        try:
            rsp = self.handle(data)
        except Exception:  # noqa: BLE001
            log.exception("bad SNMP request from %s", addr)
            return
        if rsp:
            self.transport.sendto(rsp, addr)

    def handle(self, data: bytes) -> bytes | None:
        ver = int(api.decodeMessageVersion(data))
        if ver not in api.PROTOCOL_MODULES:
            return None
        p = api.PROTOCOL_MODULES[ver]
        req, _ = decoder.decode(data, asn1Spec=p.Message())
        if str(p.apiMessage.get_community(req)) != self.community:
            return None  # wrong community: real agents stay silent
        rsp = p.apiMessage.get_response(req)
        req_pdu, rsp_pdu = p.apiMessage.get_pdu(req), p.apiMessage.get_pdu(rsp)
        out = []
        if req_pdu.isSameTypeWith(p.GetRequestPDU()):
            for o, _ in p.apiPDU.get_varbinds(req_pdu):
                val = self.mib.get(tuple(o))
                out.append((o, val if val is not None else v2c.NoSuchInstance("")))
        elif req_pdu.isSameTypeWith(p.GetNextRequestPDU()):
            for o, _ in p.apiPDU.get_varbinds(req_pdu):
                k, val = self.mib.next(tuple(o))
                out.append((v2c.ObjectIdentifier(k), val) if k else (o, v2c.EndOfMibView("")))
        elif ver == api.SNMP_VERSION_2C and req_pdu.isSameTypeWith(p.GetBulkRequestPDU()):
            # RFC 3416 4.2.3: non-repeaters first, then the repeaters interleaved row by row
            non_rep = max(0, int(p.apiBulkPDU.get_non_repeaters(req_pdu)))
            max_rep = min(int(p.apiBulkPDU.get_max_repetitions(req_pdu)), 50)
            vbs = [tuple(o) for o, _ in p.apiPDU.get_varbinds(req_pdu)]
            for cur in vbs[:non_rep]:
                k, val = self.mib.next(cur)
                out.append((v2c.ObjectIdentifier(k), val) if k else (v2c.ObjectIdentifier(cur), v2c.EndOfMibView("")))
            cursors = vbs[non_rep:]
            ended = [False] * len(cursors)
            for _ in range(max_rep):
                if not cursors or all(ended) or len(out) > 400:
                    break
                for i, cur in enumerate(cursors):
                    k, val = (None, None) if ended[i] else self.mib.next(cur)
                    if not k:
                        ended[i] = True
                        out.append((v2c.ObjectIdentifier(cur), v2c.EndOfMibView("")))
                    else:
                        out.append((v2c.ObjectIdentifier(k), val))
                        cursors[i] = k
        else:
            p.apiPDU.set_error_status(rsp_pdu, 5)  # genErr
        p.apiPDU.set_varbinds(rsp_pdu, out)
        return encoder.encode(rsp)


async def serve(mib: Mib, community: str, is_online, port: int = 161):
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(lambda: SnmpAgent(mib, community, is_online),
                                                       local_addr=("0.0.0.0", port))
    log.info("SNMP agent on udp/%d (community %s)", port, community)
    return transport
