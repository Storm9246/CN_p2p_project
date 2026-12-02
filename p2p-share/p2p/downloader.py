"""Downloads: chunked, resumable, from several peers at once.

How a download runs:
1. Ask every online peer INFO(file_id). Every peer that has it is a source.
2. Put every missing chunk index in a queue.
3. Start one worker per source (up to max_workers). Each worker pops an index,
   fetches the chunk, checks its CRC, and writes it at index * chunk_size.
4. If a worker's peer disappears, its chunk goes back in the queue and another
   worker picks it up.
5. When every chunk is in, hash the whole file and compare with file_id.

Resume: <file_id>.meta.json next to the .part file lists the chunks already
done, so a paused or interrupted download only fetches what is missing.
"""
import itertools
import json
import math
import os
import queue
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from .client import ChunkError, PeerClient
from .config import META_SAVE_EVERY, REQUEST_TIMEOUT
from .files import safe_name, sha256_file, unique_path

EARLIER = 255       # chunk_src marker: downloaded before the app was restarted


def _mb(n):
    return f"{n / 1048576:.1f} MB"


class DownloadJob:
    def __init__(self, job_id, meta, downloads_dir, done=(), part_name=None):
        self.job_id = job_id
        self.file_id = meta["file_id"]
        self.name = safe_name(meta["name"])
        self.size = int(meta["size"])
        self.chunk_size = int(meta["chunk_size"])
        self.n_chunks = int(meta["n_chunks"])
        self.done = set(done)
        self.part_path = downloads_dir / (part_name or f"{self.name}.{self.file_id[:8]}.part")
        self.meta_path = downloads_dir / f"{self.file_id}.meta.json"
        self.final_path = None
        self.state = "queued"       # queued downloading paused verifying done failed cancelled
        self.error = ""
        self.raw_bytes = 0          # this session, for the compression figure
        self.wire_bytes = 0
        self.sources = {}           # peer_id -> name, peers currently sending chunks
        self.lost = set()           # peers already reported as lost (log once)
        self.lock = threading.Lock()
        self.file_lock = threading.Lock()
        self.stop = threading.Event()
        self.cancel_requested = False
        self.thread = None
        self._samples = deque()

        # For showing chunking and compression in the UI:
        # chunk_src[i] = 0 not yet downloaded, k = sent by source number k, EARLIER = before a restart
        self.chunk_src = bytearray(self.n_chunks)
        for i in self.done:
            self.chunk_src[i] = EARLIER
        self.src_names = []            # source number k is src_names[k - 1]
        self.per_src = {}              # name -> {"chunks", "raw", "wire"}
        self.recent = deque(maxlen=8)  # the latest chunks received, newest first
        self.compressed_chunks = 0
        self.raw_chunks = 0

    @property
    def bytes_done(self):
        b = len(self.done) * self.chunk_size
        if self.n_chunks - 1 in self.done:      # the last chunk is usually shorter
            b -= self.n_chunks * self.chunk_size - self.size
        return max(0, min(self.size, b))

    def record(self, index, raw_len, wire_len, peer_name, compressed):
        with self.lock:
            self.done.add(index)
            self.raw_bytes += raw_len
            self.wire_bytes += wire_len
            self._samples.append((time.time(), raw_len))
            if peer_name not in self.per_src:
                self.src_names.append(peer_name)
                self.per_src[peer_name] = {"chunks": 0, "raw": 0, "wire": 0}
            s = self.per_src[peer_name]
            s["chunks"] += 1
            s["raw"] += raw_len
            s["wire"] += wire_len
            self.chunk_src[index] = self.src_names.index(peer_name) + 1
            if compressed:
                self.compressed_chunks += 1
            else:
                self.raw_chunks += 1
            self.recent.appendleft({"index": index, "peer": peer_name, "raw": raw_len,
                                    "wire": wire_len, "compressed": compressed})

    def chunk_map(self, max_cells=600):
        """One cell per chunk (or per group of chunks for big files).
        Value: 0 = empty, k = source k, -k = group partly done (mostly from k)."""
        n = self.n_chunks
        per_cell = max(1, math.ceil(n / max_cells))
        with self.lock:
            src = bytes(self.chunk_src)
        cells = []
        for start in range(0, n, per_cell):
            seg = src[start:start + per_cell]
            filled = [v for v in seg if v]
            if not filled:
                cells.append(0)
                continue
            v = max(set(filled), key=filled.count)
            cells.append(v if len(filled) == len(seg) else -v)
        return cells, per_cell

    def speed(self):
        cutoff = time.time() - 3
        with self.lock:
            while self._samples and self._samples[0][0] < cutoff:
                self._samples.popleft()
            return sum(n for _, n in self._samples) / 3

    def save_meta(self):
        with self.lock:
            done = sorted(self.done)
        self.meta_path.write_text(json.dumps({
            "file_id": self.file_id, "name": self.name, "size": self.size,
            "chunk_size": self.chunk_size, "n_chunks": self.n_chunks,
            "done": done, "part_name": self.part_path.name}))

    def to_dict(self):
        done = self.bytes_done
        speed = self.speed() if self.state == "downloading" else 0
        cells, per_cell = self.chunk_map()
        with self.lock:
            sources = list(self.sources.values())
            legend = list(self.src_names)
            per_src = [dict(v, name=k) for k, v in self.per_src.items()]
            recent = list(self.recent)
            has_earlier = EARLIER in self.chunk_src
        return {
            "chunk_size": self.chunk_size, "chunk_map": cells, "chunks_per_cell": per_cell,
            "legend": legend, "has_earlier": has_earlier, "per_source": per_src, "recent": recent,
            "compressed_chunks": self.compressed_chunks, "raw_chunks": self.raw_chunks,
            "raw_bytes": self.raw_bytes, "wire_bytes": self.wire_bytes,
            "job_id": self.job_id, "file_id": self.file_id, "name": self.name,
            "size": self.size, "bytes_done": done,
            "percent": round(100 * done / self.size, 1) if self.size else (100.0 if self.done else 0.0),
            "chunks_done": len(self.done), "n_chunks": self.n_chunks,
            "state": self.state, "error": self.error, "speed": speed,
            "eta": (self.size - done) / speed if speed > 0 else None,
            "sources": sources,
            "compression_saved": round(100 * (1 - self.wire_bytes / self.raw_bytes), 1) if self.raw_bytes else 0,
            "path": str(self.final_path) if self.final_path else "",
        }


class DownloadManager:
    def __init__(self, node):
        self.node = node
        self.dir = node.config.downloads_dir
        self.jobs = {}
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    def _add(self, job):
        with self._lock:
            self.jobs[job.job_id] = job

    def list(self):
        with self._lock:
            jobs = list(self.jobs.values())
        return [j.to_dict() for j in reversed(jobs)]

    def get(self, job_id):
        return self.jobs.get(job_id)

    def load_existing(self):
        """Turn leftover .meta.json files into paused jobs after a restart."""
        for mp in self.dir.glob("*.meta.json"):
            try:
                m = json.loads(mp.read_text())
                job = DownloadJob(next(self._ids), m, self.dir, m.get("done", []), m.get("part_name"))
            except (OSError, ValueError, KeyError):
                continue
            if not job.part_path.exists():
                mp.unlink(missing_ok=True)
                continue
            job.state, job.error = "paused", "App restarted. Press Resume to continue."
            self._add(job)

    def find_sources(self, file_id, expect=None):
        """Ask all online peers for this file. Returns (meta, [peers])."""
        def ask(p):
            try:
                with PeerClient(self.node, p.ip, p.tcp_port) as c:
                    return p, c.info(file_id)
            except Exception:
                return p, None

        with ThreadPoolExecutor(max_workers=8) as ex:
            results = list(ex.map(ask, self.node.peers.alive()))
        meta, peers = None, []
        for p, m in results:
            if not m or (expect and (m["size"], m["n_chunks"], m["chunk_size"]) != expect):
                continue
            meta = meta or m
            peers.append(p)
        return meta, peers

    # ------------------------------------------------------------ controls
    def start(self, file_id):
        for job in self.jobs.values():
            if job.file_id == file_id and job.state in ("queued", "downloading", "paused", "verifying"):
                return self.resume(job.job_id) if job.state == "paused" else job
        meta, peers = self.find_sources(file_id)
        if not meta:
            raise ValueError("No online peer has this file")
        job = DownloadJob(next(self._ids), meta, self.dir)
        with open(job.part_path, "wb") as f:
            f.truncate(job.size)            # reserve the full size up front
        self._add(job)
        self.node.events.add(f"Downloading {job.name} from {len(peers)} peer(s)")
        self._launch(job, peers)
        return job

    def resume(self, job_id):
        job = self.jobs[job_id]
        if job.state != "paused":
            return job
        meta, peers = self.find_sources(job.file_id)
        if not peers:
            job.error = "No online peer has this file right now"
            return job
        if (meta["size"], meta["n_chunks"]) != (job.size, job.n_chunks) or not job.part_path.exists():
            job.done.clear()                 # the source file changed: start over cleanly
            job.chunk_src = bytearray(job.n_chunks)
            with open(job.part_path, "wb") as f:
                f.truncate(job.size)
        self.node.events.add(f"Resuming {job.name}: {job.n_chunks - len(job.done)} chunks left")
        self._launch(job, peers)
        return job

    def pause(self, job_id):
        job = self.jobs[job_id]
        if job.state == "downloading":
            job.error = "Paused by you"
            job.stop.set()
        return job

    def cancel(self, job_id):
        job = self.jobs[job_id]
        if job.state == "downloading":
            job.cancel_requested = True
            job.stop.set()
        elif job.state in ("paused", "queued", "failed"):
            self._cleanup(job)
            job.state = "cancelled"
        return job

    def remove(self, job_id):
        job = self.jobs.get(job_id)
        if job and job.state in ("done", "failed", "cancelled"):
            with self._lock:
                del self.jobs[job_id]

    def stop_all(self):
        running = [j for j in self.jobs.values() if j.state == "downloading"]
        for j in running:
            j.error = "App closed. Press Resume to continue."
            j.stop.set()
        for j in running:
            if j.thread:
                j.thread.join(timeout=3)

    # ------------------------------------------------------------ the work
    def _launch(self, job, peers):
        job.stop = threading.Event()
        job.cancel_requested = False
        job.state, job.error = "downloading", ""
        job.thread = threading.Thread(target=self._run, args=(job, peers), daemon=True)
        job.thread.start()

    def _run(self, job, peers):
        q = queue.Queue()
        for i in range(job.n_chunks):
            if i not in job.done:
                q.put(i)
        halt = threading.Event()
        workers, cooldown = {}, {}
        sources = {p.peer_id: p for p in peers}
        expect = (job.size, job.n_chunks, job.chunk_size)
        last_refresh, no_source_since = time.time(), None
        try:
            with open(job.part_path, "r+b") as fh:
                while not job.stop.is_set() and len(job.done) < job.n_chunks:
                    now = time.time()
                    if now - last_refresh > 5:          # pick up peers that joined (or left)
                        _, fresh = self.find_sources(job.file_id, expect)
                        sources = {p.peer_id: p for p in fresh}
                        last_refresh = now
                    workers = {pid: t for pid, t in workers.items() if t.is_alive()}
                    if not q.empty():
                        for pid, peer in sources.items():
                            if len(workers) >= self.node.settings["max_workers"]:
                                break
                            if pid in workers or cooldown.get(pid, 0) > now:
                                continue
                            t = threading.Thread(target=self._worker, daemon=True,
                                                 args=(job, peer, q, fh, halt, cooldown))
                            workers[pid] = t
                            t.start()
                    if not workers and not sources:
                        no_source_since = no_source_since or now
                        if now - no_source_since > 6:
                            job.error = "All peers with this file went offline"
                            break
                    else:
                        no_source_since = None
                    job.stop.wait(0.3)
                halt.set()
                for t in workers.values():
                    t.join(timeout=REQUEST_TIMEOUT + 1)
        except OSError as e:
            job.error = f"Disk error: {e}"

        if job.cancel_requested:
            self._cleanup(job)
            job.state = "cancelled"
            self.node.events.add(f"Cancelled {job.name}", "warn")
        elif len(job.done) >= job.n_chunks:
            self._finish(job)
        else:
            job.save_meta()
            job.state = "paused"
            self.node.events.add(f"Paused {job.name} at {len(job.done)}/{job.n_chunks} chunks: {job.error}", "warn")

    def _worker(self, job, peer, q, fh, halt, cooldown):
        with job.lock:
            job.sources[peer.peer_id] = peer.name
        index, fails = None, 0
        try:
            with PeerClient(self.node, peer.ip, peer.tcp_port) as c:
                while not halt.is_set() and not job.stop.is_set():
                    try:
                        index = q.get_nowait()
                    except queue.Empty:
                        return
                    try:
                        data, wire, compressed = c.chunk(job.file_id, index, self.node.settings["compression"])
                    except ChunkError:
                        q.put(index)
                        index = None
                        fails += 1
                        self.node.events.add(f"Chunk from {peer.name} failed its check, retrying", "warn")
                        if fails >= 3:
                            return
                        continue
                    with job.file_lock:
                        fh.seek(index * job.chunk_size)
                        fh.write(data)
                    job.record(index, len(data), wire, peer.name, compressed)
                    index, fails = None, 0
                    if len(job.done) % META_SAVE_EVERY == 0:
                        job.save_meta()
        except Exception as e:
            cooldown[peer.peer_id] = time.time() + 3
            if not job.stop.is_set() and peer.peer_id not in job.lost:
                job.lost.add(peer.peer_id)
                self.node.events.add(f"Lost {peer.name} while downloading {job.name} ({type(e).__name__})", "warn")
        finally:
            if index is not None:
                q.put(index)            # give the unfinished chunk to another worker
            with job.lock:
                job.sources.pop(peer.peer_id, None)

    def _finish(self, job):
        job.state = "verifying"
        if sha256_file(job.part_path) != job.file_id:
            self._cleanup(job)
            job.state, job.error = "failed", "SHA-256 did not match, file discarded"
            self.node.events.add(f"{job.name} failed verification", "warn")
            return
        final = unique_path(self.dir, job.name)
        os.replace(job.part_path, final)
        job.meta_path.unlink(missing_ok=True)
        job.final_path = final
        job.state = "done"
        self.node.registry.register_known(final, job.file_id)   # now we share it too
        split = ", ".join(f"{s['chunks']} from {name}" for name, s in job.per_src.items())
        summary = f"Finished {job.name}, SHA-256 verified. {job.n_chunks} chunks ({split})"
        if job.raw_bytes:
            saved = 100 * (1 - job.wire_bytes / job.raw_bytes)
            summary += (f"; {_mb(job.raw_bytes)} of data took {_mb(job.wire_bytes)} on the wire "
                        f"(compression saved {saved:.0f}%)")
        self.node.events.add(summary, "good")

    def _cleanup(self, job):
        job.part_path.unlink(missing_ok=True)
        job.meta_path.unlink(missing_ok=True)
