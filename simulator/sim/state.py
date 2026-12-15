import math
import random
import time
import zlib


class DeviceState:
    def __init__(self, name: str, profile: str) -> None:
        self.name, self.profile = name, profile
        self.started = time.time()
        self.online = True
        self.psu_failed = False
        self.disk_failed = False
        self.on_battery = False      # UPS: mains lost
        self.battery_started = 0.0
        self.if_down: set[int] = set()
        self.ha_primary = "FGT-A"
        self.cpu_spike_until = 0.0
        self.seq = random.randint(1000, 5000)
        self.base_cpu = random.uniform(8, 25)
        self.base_temp = random.uniform(32, 42)

    def stable_id(self) -> int:
        """Same value on every start (hash() is randomised per process)."""
        return zlib.crc32(self.name.encode())

    def uptime_ticks(self) -> int:
        return int((time.time() - self.started + 86400 * 23) * 100)

    def cpu(self) -> int:
        t = time.time()
        v = self.base_cpu + 8 * math.sin(t / 300) + random.uniform(-3, 3)
        if t < self.cpu_spike_until:
            v += 55
        return max(1, min(100, int(v)))

    def temp(self) -> int:
        return int(self.base_temp + 3 * math.sin(time.time() / 900) + random.uniform(-1, 1)
                   + (6 if self.psu_failed else 0))

    def next_seq(self) -> int:
        self.seq += 1
        return self.seq
