"""PeerNode: one running peer. The web UI only ever talks to this object."""
import threading
import time

from .client import PeerClient
from .config import (MAX_WORKERS, PING_INTERVAL, REAPER_INTERVAL, RESCAN_INTERVAL,
                     Config, local_ip)
from .discovery import Discovery
from .downloader import DownloadManager
from .events import EventLog
from .files import SharedRegistry
from .peers import PeerTable
from .security import client_context, derive_key, ensure_cert, fingerprint, server_context
from .server import Server


class PeerNode:
    def __init__(self, name, tcp_port, data_dir, secret, use_tls=True,
                 manual_peers=(), broadcast=(), downloads_dir=None):
        self.config = Config(data_dir, name, downloads_dir)
        self.tcp_port = tcp_port
        self.key = derive_key(secret)
        self.network_code = fingerprint(self.key)
        # Sender-side totals: chunks this peer has served to others.
        self.served = {"chunks": 0, "compressed": 0, "raw": 0, "wire": 0}
        self._served_lock = threading.Lock()
        self.ip = local_ip()
        self.events = EventLog()
        self.stop_event = threading.Event()
        self.settings = {"compression": True, "max_workers": MAX_WORKERS}

        self.tls_server = self.tls_client = None
        if use_tls:
            ensure_cert(self.config.cert_path, self.config.key_path)
            self.tls_server = server_context(self.config.cert_path, self.config.key_path)
            self.tls_client = client_context()

        self.peers = PeerTable(self.config.peer_id, self.events)
        self.registry = SharedRegistry(self.config, self.events)
        self.server = Server(self)
        self.discovery = Discovery(self, broadcast)
        self.downloads = DownloadManager(self)
        self.manual_addrs = list(manual_peers)       # [(host, port)], retried until they answer
        self._stopped = False

    @property
    def name(self):
        return self.config.name

    @property
    def peer_id(self):
        return self.config.peer_id

    @property
    def tls(self):
        return self.tls_server is not None

    def identity(self):
        return {"peer_id": self.peer_id, "name": self.name, "tcp_port": self.tcp_port,
                "file_count": len(self.registry.ready())}

    def record_served(self, raw_len, wire_len, compressed):
        with self._served_lock:
            self.served["chunks"] += 1
            self.served["compressed"] += int(compressed)
            self.served["raw"] += raw_len
            self.served["wire"] += wire_len

    def served_stats(self):
        with self._served_lock:
            return dict(self.served)

    # ------------------------------------------------------------ lifecycle
    def start(self):
        self.registry.scan()
        self.server.start()
        self.discovery.start()
        self.downloads.load_existing()
        for target in (self._reaper_loop, self._pinger_loop, self._rescan_loop):
            threading.Thread(target=target, daemon=True, name=target.__name__).start()
        self.events.add(f"{self.name} is online at {self.ip}:{self.tcp_port} "
                        f"({'TLS on' if self.tls else 'TLS off'})", "good")
        for host, port in self.manual_addrs:
            threading.Thread(target=self._try_add, args=(host, port), daemon=True).start()

    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        self.downloads.stop_all()
        self.discovery.send_bye()
        self.stop_event.set()

    # ------------------------------------------------------------ peers
    def add_peer(self, host, port, remember=True):
        """Manual add: connect directly, then learn the peers that peer knows."""
        port = int(port)
        with PeerClient(self, host, port) as c:
            r = c.remote
        if r["peer_id"] == self.peer_id:
            raise ValueError("That address is this peer")
        self.peers.upsert(r["peer_id"], r["name"], host, r["tcp_port"], via="manual",
                          file_count=r.get("file_count"))
        if remember and (host, port) not in self.manual_addrs:
            self.manual_addrs.append((host, port))
        threading.Thread(target=self._gossip, daemon=True).start()
        return self.peers.get(r["peer_id"])

    def _try_add(self, host, port):
        try:
            self.add_peer(host, port, remember=False)
        except Exception:
            pass

    def _gossip(self):
        """Ask known peers who they know, and connect to anyone new."""
        known = {p.peer_id for p in self.peers.alive()} | {self.peer_id}
        candidates = {}
        for p in self.peers.alive():
            try:
                with PeerClient(self, p.ip, p.tcp_port) as c:
                    for e in c.peers():
                        if e["peer_id"] not in known:
                            candidates[e["peer_id"]] = e
            except Exception:
                pass
        for e in candidates.values():
            try:
                with PeerClient(self, e["ip"], e["tcp_port"]) as c:
                    r = c.remote
                self.peers.upsert(r["peer_id"], r["name"], e["ip"], r["tcp_port"], via="gossip",
                                  file_count=r.get("file_count"))
            except Exception:
                pass

    # ------------------------------------------------------------ background loops
    def _reaper_loop(self):
        while not self.stop_event.wait(REAPER_INTERVAL):
            self.peers.reap()

    def _pinger_loop(self):
        tick = 0
        while not self.stop_event.wait(PING_INTERVAL):
            now = time.time()
            for p in self.peers.alive():
                if now - p.last_seen > PING_INTERVAL + 1:   # no HELLO lately: check over TCP
                    try:
                        with PeerClient(self, p.ip, p.tcp_port) as c:
                            self.peers.touch(p.peer_id, c.ping().get("file_count"))
                    except Exception:
                        pass
            known = {(p.ip, p.tcp_port) for p in self.peers.alive()}
            for host, port in self.manual_addrs:
                if (host, port) not in known:
                    self._try_add(host, port)
            tick += 1
            if tick % 2 == 0:
                self._gossip()

    def _rescan_loop(self):
        while not self.stop_event.wait(RESCAN_INTERVAL):
            self.registry.scan()
