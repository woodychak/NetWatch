"""On-demand search of logs kept on a local-only site's collector.

Collectors are outbound-only, so central cannot call them. Instead:

  UI   POST /api/sites/{id}/local-logs/query  -> broker.create() then waits for the answers
  agent GET  /agent/v1/log-queries             (long-poll) -> broker.wait_for_agent() hands over the query
  agent POST /agent/v1/log-queries/{id}/result -> broker.submit() wakes the waiting UI request

Everything here is in memory only (single uvicorn process). Rows are never written to ClickHouse or
Postgres; a query and its result are discarded as soon as the UI request returns, or after QUERY_TTL.
"""
import asyncio
import time
import uuid
from dataclasses import dataclass, field

QUERY_TTL = 60.0         # a query nobody picked up / nobody collected is forgotten after this
MAX_LIMIT = 500


@dataclass
class LocalLogQuery:
    id: str
    site_id: int
    filters: dict
    agents: dict[int, str]                       # expected agent id -> name (online at creation)
    created: float = field(default_factory=time.monotonic)
    delivered: set[int] = field(default_factory=set)
    results: dict[int, dict] = field(default_factory=dict)
    done: asyncio.Event = field(default_factory=asyncio.Event)

    def wire(self) -> dict:
        return {"id": self.id, **self.filters}


class Broker:
    def __init__(self, ttl: float = QUERY_TTL) -> None:
        self.ttl = ttl
        self.queries: dict[str, LocalLogQuery] = {}
        self._changed = asyncio.Event()
        self.seen: dict[int, float] = {}   # agent id -> last long-poll (monotonic): supports remote search

    # ------------------------------------------------------------------ UI side
    def create(self, site_id: int, filters: dict, agents: dict[int, str]) -> LocalLogQuery:
        self.expire()
        q = LocalLogQuery(id=uuid.uuid4().hex, site_id=site_id, filters=filters, agents=dict(agents))
        self.queries[q.id] = q
        self._wake()
        return q

    async def wait_result(self, q: LocalLogQuery, timeout: float) -> LocalLogQuery:
        try:
            await asyncio.wait_for(q.done.wait(), timeout)
        except asyncio.TimeoutError:
            pass
        return q

    def discard(self, q: LocalLogQuery) -> None:
        self.queries.pop(q.id, None)

    # ------------------------------------------------------------------ agent side
    def pending_for(self, site_id: int, agent_id: int) -> list[LocalLogQuery]:
        self.expire()
        return [q for q in self.queries.values()
                if q.site_id == site_id and agent_id in q.agents and agent_id not in q.delivered]

    async def wait_for_agent(self, site_id: int, agent_id: int, timeout: float) -> list[dict]:
        """Long-poll: return (and mark delivered) the queries for this agent, waiting up to timeout."""
        deadline = time.monotonic() + timeout
        self.seen[agent_id] = time.monotonic()
        while True:
            ev = self._changed
            found = self.pending_for(site_id, agent_id)
            if found:
                for q in found:
                    q.delivered.add(agent_id)
                return [q.wire() for q in found]
            remaining = deadline - time.monotonic()
            self.seen[agent_id] = time.monotonic()
            if remaining <= 0:
                return []
            try:
                await asyncio.wait_for(ev.wait(), remaining)
            except asyncio.TimeoutError:
                return []

    def submit(self, query_id: str, agent_id: int, result: dict) -> bool:
        q = self.queries.get(query_id)
        if q is None or agent_id not in q.agents:
            return False
        q.results[agent_id] = result
        if set(q.results) >= set(q.agents):
            q.done.set()
        return True

    def polling(self, agent_id: int, within: float = 90.0) -> bool:
        """Has this agent long-polled recently (i.e. runs a collector that supports remote search)?"""
        t = self.seen.get(agent_id)
        return t is not None and time.monotonic() - t < within

    # ------------------------------------------------------------------ housekeeping
    def expire(self) -> None:
        cutoff = time.monotonic() - self.ttl
        for qid in [qid for qid, q in self.queries.items() if q.created < cutoff]:
            self.queries.pop(qid, None)

    def _wake(self) -> None:
        ev, self._changed = self._changed, asyncio.Event()
        ev.set()


broker = Broker()
