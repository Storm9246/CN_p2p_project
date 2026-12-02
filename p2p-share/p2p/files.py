"""Files this peer shares.

A file is identified by the SHA-256 of its content (file_id), so the same file
on two peers has the same id even if the names differ. Files in shared/ are
shared, and so are completed downloads (like seeding in BitTorrent).
"""
import hashlib
import json
import math
import threading
from pathlib import Path

from .config import CHUNK_SIZE

SKIP_SUFFIXES = (".part", ".meta.json")


def safe_name(name):
    """Strip any path and characters Windows does not allow in file names."""
    name = Path(str(name).replace("\\", "/")).name
    name = "".join("_" if c in '<>:"/\\|?*' or ord(c) < 32 else c for c in name).strip(" .")
    return name or "file"


def unique_path(directory, name):
    p = Path(directory) / name
    i = 1
    while p.exists():
        p = Path(directory) / f"{Path(name).stem} ({i}){Path(name).suffix}"
        i += 1
    return p


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class SharedFile:
    def __init__(self, path, origin, size, mtime):
        self.path = Path(path)
        self.name = self.path.name
        self.origin = origin          # shared | downloaded
        self.size = size
        self.mtime = mtime
        self.file_id = None
        self.state = "hashing"        # hashing | ready | error

    @property
    def n_chunks(self):
        return max(1, math.ceil(self.size / CHUNK_SIZE))

    def meta(self):
        return {"file_id": self.file_id, "name": self.name, "size": self.size,
                "chunk_size": CHUNK_SIZE, "n_chunks": self.n_chunks}

    def to_dict(self):
        return dict(self.meta(), state=self.state, origin=self.origin)


class SharedRegistry:
    def __init__(self, config, events):
        self.config = config
        self.events = events
        self.dirs = [(config.shared_dir, "shared"), (config.downloads_dir, "downloaded")]
        self._lock = threading.Lock()
        self._files = {}              # resolved path -> SharedFile
        try:
            self._cache = json.loads(config.registry_path.read_text())
        except (OSError, ValueError):
            self._cache = {}

    # ------------------------------------------------------------ scanning
    def scan(self):
        seen = set()
        for directory, origin in self.dirs:
            for p in directory.iterdir():
                if not p.is_file() or p.name.startswith(".") or p.name.endswith(SKIP_SUFFIXES):
                    continue
                key = str(p.resolve())
                seen.add(key)
                st = p.stat()
                with self._lock:
                    old = self._files.get(key)
                if old and old.size == st.st_size and old.mtime == st.st_mtime:
                    continue
                sf = SharedFile(p, origin, st.st_size, st.st_mtime)
                cached = self._cache.get(key)
                if cached and cached["size"] == sf.size and cached["mtime"] == sf.mtime:
                    sf.file_id, sf.state = cached["file_id"], "ready"
                with self._lock:
                    self._files[key] = sf
                if sf.state == "hashing":
                    threading.Thread(target=self._hash, args=(key, sf), daemon=True).start()
        with self._lock:
            for key in [k for k in self._files if k not in seen]:
                del self._files[key]

    def _hash(self, key, sf):
        try:
            sf.file_id = sha256_file(sf.path)
            sf.state = "ready"
            self._remember(key, sf.size, sf.mtime, sf.file_id)
            self.events.add(f"Now sharing {sf.name}", "good")
        except OSError:
            sf.state = "error"

    def _remember(self, key, size, mtime, file_id):
        with self._lock:
            self._cache[key] = {"size": size, "mtime": mtime, "file_id": file_id}
            self.config.registry_path.write_text(json.dumps(self._cache, indent=1))

    def register_known(self, path, file_id):
        """A finished download was already verified, so skip hashing it again."""
        st = Path(path).stat()
        self._remember(str(Path(path).resolve()), st.st_size, st.st_mtime, file_id)
        self.scan()

    # ------------------------------------------------------------ queries
    def files(self):
        with self._lock:
            return sorted(self._files.values(), key=lambda f: f.name.lower())

    def ready(self):
        return [f for f in self.files() if f.state == "ready"]

    def get(self, file_id):
        return next((f for f in self.ready() if f.file_id == file_id), None)

    def search(self, query):
        q = (query or "").lower()
        return [f.meta() for f in self.ready() if q in f.name.lower()]

    def read_chunk(self, file_id, index):
        sf = self.get(file_id)
        if sf is None or not 0 <= index < sf.n_chunks:
            return None
        with open(sf.path, "rb") as f:
            f.seek(index * CHUNK_SIZE)
            return f.read(CHUNK_SIZE)

    # ------------------------------------------------------------ changes
    def add_upload(self, filename, save):
        path = unique_path(self.config.shared_dir, safe_name(filename))
        save(str(path))
        self.scan()
        return path.name

    def remove(self, file_id):
        sf = self.get(file_id)
        if sf is None:
            return False
        sf.path.unlink(missing_ok=True)
        self.scan()
        self.events.add(f"Stopped sharing {sf.name}")
        return True
