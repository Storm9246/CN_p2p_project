"""Constants and per-peer configuration."""
import json
import secrets
import socket
import uuid
from pathlib import Path

# Network
UDP_PORT = 50000            # discovery port, shared by every peer on the LAN
HELLO_INTERVAL = 5          # seconds between HELLO broadcasts
PEER_TIMEOUT = 15           # a peer silent this long is considered offline
REAPER_INTERVAL = 2         # how often offline peers are removed
PING_INTERVAL = 5           # how often quiet peers are pinged over TCP
CONNECT_TIMEOUT = 2
REQUEST_TIMEOUT = 10
SERVER_IDLE_TIMEOUT = 60

# Files
CHUNK_SIZE = 256 * 1024     # 256 KiB
RESCAN_INTERVAL = 10        # rescan shared/ for files added by hand
MAX_WORKERS = 4             # max peers used at once for one download
META_SAVE_EVERY = 8         # save resume info every N chunks


class Config:
    """Everything stored in data/<name>/ for one peer."""

    def __init__(self, data_dir, name=None, downloads_dir=None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "config.json"
        data = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.peer_id = data.get("peer_id") or uuid.uuid4().hex[:8]
        self.name = name or data.get("name") or socket.gethostname()
        self.flask_secret = data.get("flask_secret") or secrets.token_hex(32)
        self.save()

        self.shared_dir = self.data_dir / "shared"
        # Downloads go to the computer's normal Downloads folder, one subfolder per peer name.
        self.downloads_dir = Path(downloads_dir) if downloads_dir else default_downloads_dir(self.name, self.data_dir)
        for d in (self.shared_dir, self.downloads_dir):
            d.mkdir(parents=True, exist_ok=True)

        self.users_path = self.data_dir / "users.json"
        self.registry_path = self.data_dir / "registry.json"
        self.cert_path = self.data_dir / "cert.pem"
        self.key_path = self.data_dir / "key.pem"

    def save(self):
        self.path.write_text(json.dumps({
            "peer_id": self.peer_id,
            "name": self.name,
            "flask_secret": self.flask_secret,
        }, indent=2))


def default_downloads_dir(name, data_dir):
    home_downloads = Path.home() / "Downloads"
    if home_downloads.is_dir():
        return home_downloads / "P2P Share" / name
    return Path(data_dir) / "downloads"


def local_ip():
    """Best guess at this machine's LAN IP (no packets are actually sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()
