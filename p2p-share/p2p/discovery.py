"""UDP peer discovery.

Every peer broadcasts a signed HELLO every few seconds and a BYE when it shuts
down. Datagrams with a bad signature (wrong passphrase) are ignored.
"""
import json
import socket
import threading
import time

from .config import HELLO_INTERVAL, UDP_PORT, local_ip
from .security import sign_datagram, verify_datagram


class Discovery:
    def __init__(self, node, extra_broadcast=()):
        self.node = node
        self.extra = list(extra_broadcast)
        self._warned = set()

    def start(self):
        self.rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):          # Linux/macOS: lets several local peers share the port
            try:
                self.rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        self.rx.bind(("", UDP_PORT))
        self.rx.settimeout(1)

        self.tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.tx.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

        threading.Thread(target=self._announce_loop, daemon=True, name="udp-announce").start()
        threading.Thread(target=self._listen_loop, daemon=True, name="udp-listen").start()

    def _targets(self):
        addrs = ["255.255.255.255"]
        ip = local_ip()
        if not ip.startswith("127."):
            addrs.append(ip.rsplit(".", 1)[0] + ".255")   # directed broadcast for a /24 LAN
        return list(dict.fromkeys(addrs + self.extra))

    def _send(self, kind):
        msg = {"v": 1, "type": kind, **self.node.identity()}
        data = sign_datagram(self.node.key, msg)
        for addr in self._targets():
            try:
                self.tx.sendto(data, (addr, UDP_PORT))
            except OSError:
                pass

    def _announce_loop(self):
        while not self.node.stop_event.is_set():
            self._send("HELLO")
            self.node.stop_event.wait(HELLO_INTERVAL)

    def _listen_loop(self):
        while not self.node.stop_event.is_set():
            try:
                data, (ip, _) = self.rx.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            msg = verify_datagram(self.node.key, data)
            if msg is None:
                self._warn_bad(data, ip)
                continue
            if msg.get("peer_id") == self.node.peer_id:
                continue
            if msg.get("type") == "HELLO":
                self.node.peers.upsert(msg["peer_id"], msg.get("name", "?"), ip, msg["tcp_port"],
                                       via="udp", file_count=msg.get("file_count"))
            elif msg.get("type") == "BYE":
                self.node.peers.remove(msg["peer_id"], "said goodbye")

    def _warn_bad(self, data, ip):
        try:
            name = json.loads(data).get("name", "?")
        except ValueError:
            name = "?"
        if ip not in self._warned:
            self._warned.add(ip)
            self.node.events.add(f"Ignored announcement from '{name}' at {ip}: wrong network passphrase", "warn")

    def send_bye(self):
        for _ in range(3):          # UDP can drop packets, so say it a few times
            self._send("BYE")
            time.sleep(0.05)
