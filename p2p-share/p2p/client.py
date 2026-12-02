"""TCP client: connects to another peer and makes requests."""
import socket
import zlib
from concurrent.futures import ThreadPoolExecutor

from .config import CONNECT_TIMEOUT, REQUEST_TIMEOUT
from .protocol import recv_msg, send_msg
from .security import make_proof


class RemoteError(Exception):
    def __init__(self, code, message=""):
        super().__init__(f"{code}: {message}")
        self.code = code


class AuthError(RemoteError):
    pass


class ChunkError(Exception):
    pass


class PeerClient:
    """Use as: with PeerClient(node, ip, port) as c: c.search("notes")"""

    def __init__(self, node, ip, port):
        self.node, self.ip, self.port = node, ip, int(port)
        self.sock = None
        self.remote = None          # the other peer's identity, from AUTH_OK

    def connect(self):
        # Connecting with a short timeout doubles as the "is this peer available?" check.
        raw = socket.create_connection((self.ip, self.port), timeout=CONNECT_TIMEOUT)
        try:
            raw.settimeout(REQUEST_TIMEOUT)
            self.sock = self.node.tls_client.wrap_socket(raw) if self.node.tls_client else raw
            hdr, _ = recv_msg(self.sock)
            if hdr.get("type") != "CHALLENGE":
                raise RemoteError("bad_request", "expected CHALLENGE")
            me = self.node.identity()
            send_msg(self.sock, {"type": "AUTH", **me,
                                 "proof": make_proof(self.node.key, hdr["nonce"], me["peer_id"])})
            hdr, _ = recv_msg(self.sock)
            if hdr.get("type") != "AUTH_OK":
                raise AuthError(hdr.get("code", "auth_failed"), hdr.get("message", "wrong network passphrase"))
            self.remote = hdr
        except Exception:
            raw.close()
            raise
        return self

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass

    def __enter__(self):
        return self.connect()

    def __exit__(self, *exc):
        self.close()

    def request(self, header):
        send_msg(self.sock, header)
        hdr, body = recv_msg(self.sock)
        if hdr.get("type") == "ERROR":
            raise RemoteError(hdr.get("code"), hdr.get("message", ""))
        return hdr, body

    def ping(self):
        return self.request({"type": "PING"})[0]

    def peers(self):
        return self.request({"type": "PEERS"})[0]["peers"]

    def search(self, query):
        return self.request({"type": "SEARCH", "query": query})[0]["files"]

    def info(self, file_id):
        return self.request({"type": "INFO", "file_id": file_id})[0]["file"]

    def chunk(self, file_id, index, accept_compression):
        """Returns (raw_bytes, bytes_on_wire, was_compressed)."""
        hdr, body = self.request({"type": "CHUNK", "file_id": file_id, "index": index,
                                  "accept_compression": accept_compression})
        compressed = bool(hdr.get("compressed"))
        data = zlib.decompress(body) if compressed else body
        if len(data) != hdr.get("raw_len") or zlib.crc32(data) != hdr.get("crc32"):
            raise ChunkError(f"chunk {index} failed its CRC check")
        return data, len(body), compressed


def search_all(node, query):
    """Ask every online peer in parallel and merge results by file_id."""
    peers = node.peers.alive()

    def ask(p):
        try:
            with PeerClient(node, p.ip, p.tcp_port) as c:
                return p, c.search(query)
        except Exception:
            return p, []

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(ask, peers))

    merged = {}
    for peer, files in results:
        for f in files:
            entry = merged.setdefault(f["file_id"], dict(f, sources=[]))
            entry["sources"].append({"peer_id": peer.peer_id, "name": peer.name})
    out = sorted(merged.values(), key=lambda f: f["name"].lower())
    for f in out:
        f["have"] = node.registry.get(f["file_id"]) is not None
    return out
