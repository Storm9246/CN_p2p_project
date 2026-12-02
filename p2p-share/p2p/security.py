"""Passphrase key, HMAC signing, and TLS.

- The network passphrase is turned into a 32-byte key with PBKDF2.
- UDP HELLO/BYE datagrams are signed with HMAC-SHA256 using that key.
- Every TCP connection starts with a challenge-response: the server sends a
  random nonce, the client answers HMAC(key, nonce + peer_id). The passphrase
  itself never travels over the network.
- TCP connections are wrapped in TLS with a self-signed certificate. This
  encrypts traffic; identity is proven by the passphrase handshake instead.
"""
import datetime
import hashlib
import hmac
import json
import ssl

SALT = b"p2p-cn-project"


def derive_key(passphrase):
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode(), SALT, 100_000)


def fingerprint(key):
    """A short code derived from the passphrase. Same code on two peers = same passphrase."""
    return sign(key, b"network-fingerprint")[:6].upper()


def sign(key, data):
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def _canonical(d):
    return json.dumps(d, sort_keys=True, separators=(",", ":")).encode()


def sign_datagram(key, msg):
    body = {k: v for k, v in msg.items() if k != "sig"}
    return json.dumps(dict(body, sig=sign(key, _canonical(body)))).encode()


def verify_datagram(key, raw):
    """Return the message dict if its signature is valid, else None."""
    try:
        msg = json.loads(raw)
        sig = msg.pop("sig")
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return msg if hmac.compare_digest(sign(key, _canonical(msg)), str(sig)) else None


def make_proof(key, nonce, peer_id):
    return sign(key, (nonce + peer_id).encode())


def check_proof(key, nonce, peer_id, proof):
    return hmac.compare_digest(make_proof(key, nonce, peer_id), str(proof))


# ---------------------------------------------------------------- TLS

def ensure_cert(cert_path, key_path):
    """Create a self-signed certificate on first run."""
    if cert_path.exists() and key_path.exists():
        return
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "p2p-peer")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .sign(key, hashes.SHA256())
    )
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def server_context(cert_path, key_path):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert_path), str(key_path))
    return ctx


def client_context():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE   # self-signed certs; identity comes from the passphrase
    return ctx
