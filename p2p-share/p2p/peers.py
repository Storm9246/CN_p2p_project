"""The table of peers this node currently knows about."""
import dataclasses
import threading
import time
from dataclasses import dataclass, field

from .config import PEER_TIMEOUT


@dataclass
class Peer:
    peer_id: str
    name: str
    ip: str
    tcp_port: int
    via: str = "udp"          # udp | tcp | manual | gossip
    file_count: int = 0
    last_seen: float = field(default_factory=time.time)

    def to_dict(self):
        d = dataclasses.asdict(self)
        d["last_seen_ago"] = round(time.time() - self.last_seen, 1)
        return d


class PeerTable:
    def __init__(self, self_id, events):
        self.self_id = self_id
        self.events = events
        self._lock = threading.Lock()
        self._peers = {}

    def upsert(self, peer_id, name, ip, tcp_port, via, file_count=None):
        if not peer_id or peer_id == self.self_id:
            return False
        with self._lock:
            p = self._peers.get(peer_id)
            if p is None:
                self._peers[peer_id] = Peer(peer_id, name, ip, int(tcp_port), via, int(file_count or 0))
                new = True
            else:
                p.name, p.tcp_port, p.last_seen = name, int(tcp_port), time.time()
                if via == "udp":
                    p.ip = ip
                if file_count is not None:
                    p.file_count = int(file_count)
                new = False
        if new:
            self.events.add(f"{name} joined ({ip}:{tcp_port}, found via {via})", "good")
        return new

    def touch(self, peer_id, file_count=None):
        with self._lock:
            p = self._peers.get(peer_id)
            if p:
                p.last_seen = time.time()
                if file_count is not None:
                    p.file_count = int(file_count)

    def remove(self, peer_id, reason):
        with self._lock:
            p = self._peers.pop(peer_id, None)
        if p:
            self.events.add(f"{p.name} left ({reason})", "warn")

    def reap(self):
        cutoff = time.time() - PEER_TIMEOUT
        with self._lock:
            stale = [pid for pid, p in self._peers.items() if p.last_seen < cutoff]
        for pid in stale:
            self.remove(pid, "timed out")

    def alive(self):
        with self._lock:
            return sorted((dataclasses.replace(p) for p in self._peers.values()), key=lambda p: p.name.lower())

    def get(self, peer_id):
        with self._lock:
            p = self._peers.get(peer_id)
            return dataclasses.replace(p) if p else None
