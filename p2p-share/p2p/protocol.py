"""TCP message framing.

Every message on the wire is:
    [4-byte big-endian header length][header JSON][body bytes]
The header always carries "body_len" (0 when there is no body).
"""
import json
import struct

MAX_HEADER = 1 << 20   # 1 MiB
MAX_BODY = 4 << 20     # 4 MiB


class ProtocolError(Exception):
    pass


def send_msg(sock, header, body=b""):
    header = dict(header, body_len=len(body))
    raw = json.dumps(header).encode()
    sock.sendall(struct.pack(">I", len(raw)) + raw + body)


def recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        part = sock.recv(min(n - len(buf), 65536))
        if not part:
            raise ConnectionError("connection closed by peer")
        buf += part
    return bytes(buf)


def recv_msg(sock):
    (hlen,) = struct.unpack(">I", recv_exact(sock, 4))
    if hlen > MAX_HEADER:
        raise ProtocolError("header too large")
    header = json.loads(recv_exact(sock, hlen))
    blen = int(header.get("body_len", 0))
    if blen > MAX_BODY:
        raise ProtocolError("body too large")
    body = recv_exact(sock, blen) if blen else b""
    return header, body


def error(code, message=""):
    """code: not_found | bad_request | busy | auth_failed | internal"""
    return {"type": "ERROR", "code": code, "message": message}
