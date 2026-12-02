"""TCP server: answers other peers' requests."""
import os
import secrets
import socket
import threading
import zlib

from .config import SERVER_IDLE_TIMEOUT
from .protocol import ProtocolError, error, recv_msg, send_msg
from .security import check_proof


class Server:
    def __init__(self, node):
        self.node = node
        self._warned = set()

    def start(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name != "nt":     # on Windows this flag would let two peers grab the same port
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("0.0.0.0", self.node.tcp_port))
        self.sock.listen(32)
        self.sock.settimeout(1)
        threading.Thread(target=self._accept_loop, daemon=True, name="tcp-accept").start()

    def _accept_loop(self):
        while not self.node.stop_event.is_set():
            try:
                conn, addr = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn, addr), daemon=True).start()

    def _handle(self, raw, addr):
        conn = raw
        try:
            raw.settimeout(SERVER_IDLE_TIMEOUT)
            if self.node.tls_server:
                conn = self.node.tls_server.wrap_socket(raw, server_side=True)
            if not self._handshake(conn, addr[0]):
                return
            while True:
                header, _ = recv_msg(conn)
                reply, body = self._dispatch(header)
                send_msg(conn, reply, body)
        except (OSError, ConnectionError, ProtocolError, ValueError):
            pass        # peer went away, timed out, or sent garbage
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _handshake(self, conn, ip):
        nonce = secrets.token_hex(16)
        send_msg(conn, {"type": "CHALLENGE", "nonce": nonce})
        hdr, _ = recv_msg(conn)
        if hdr.get("type") != "AUTH" or not check_proof(self.node.key, nonce, hdr.get("peer_id", ""), hdr.get("proof", "")):
            send_msg(conn, error("auth_failed", "wrong network passphrase"))
            if ip not in self._warned:
                self._warned.add(ip)
                self.node.events.add(f"Rejected connection from {ip}: wrong network passphrase", "warn")
            return False
        send_msg(conn, {"type": "AUTH_OK", **self.node.identity()})
        self.node.peers.upsert(hdr["peer_id"], hdr.get("name", "?"), ip, hdr.get("tcp_port", 0),
                               via="tcp", file_count=hdr.get("file_count"))
        return True

    def _dispatch(self, h):
        t = h.get("type")
        reg = self.node.registry
        if t == "PING":
            return {"type": "PONG", "file_count": len(reg.ready())}, b""
        if t == "PEERS":
            return {"type": "PEERS", "peers": [
                {"peer_id": p.peer_id, "name": p.name, "ip": p.ip, "tcp_port": p.tcp_port}
                for p in self.node.peers.alive()]}, b""
        if t == "LIST":
            return {"type": "FILES", "files": reg.search("")}, b""
        if t == "SEARCH":
            return {"type": "FILES", "files": reg.search(h.get("query", ""))}, b""
        if t == "INFO":
            sf = reg.get(h.get("file_id"))
            return ({"type": "FILE_INFO", "file": sf.meta()} if sf else error("not_found", "no such file")), b""
        if t == "CHUNK":
            index = int(h.get("index", -1))
            data = reg.read_chunk(h.get("file_id"), index)
            if data is None:
                return error("not_found", "no such file or chunk"), b""
            payload, compressed = data, False
            if h.get("accept_compression") and data:
                packed = zlib.compress(data, 3)
                if len(packed) < len(data):         # only worth it if it actually shrinks
                    payload, compressed = packed, True
            self.node.record_served(len(data), len(payload), compressed)
            return {"type": "CHUNK_DATA", "index": index, "raw_len": len(data),
                    "compressed": compressed, "crc32": zlib.crc32(data)}, payload
        return error("bad_request", f"unknown request {t!r}"), b""
