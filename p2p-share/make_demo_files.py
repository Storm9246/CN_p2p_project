"""Make two demo files that show the effect of compression clearly.

    py make_demo_files.py                -> puts them in data/<name>/shared for every peer folder found
    py make_demo_files.py data/alice/shared data/bob/shared

server_log.txt  (~60 MB): realistic text, compresses to roughly a fifth of its size
random.bin      (~60 MB): random bytes, cannot be compressed at all
Share both, download both, and compare "saved by compression" on each.
"""
import os
import random
import shutil
import sys
from pathlib import Path

SIZE = 60 * 1024 * 1024


def make_text(path):
    rng = random.Random(42)
    users = ["alice", "bob", "carol", "dave", "erin", "frank"]
    paths = ["/index.html", "/api/files", "/api/search?q=notes", "/login", "/static/app.js", "/download/lecture.bin"]
    codes = ["200", "200", "200", "304", "404", "500"]
    with open(path, "w") as f:
        written, t = 0, 1_700_000_000
        while written < SIZE:
            t += rng.randint(0, 3)
            line = (f"2026-11-{rng.randint(1, 28):02d} {t % 86400 // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d} "
                    f"INFO 192.168.1.{rng.randint(2, 60)} user={rng.choice(users)} GET {rng.choice(paths)} "
                    f"status={rng.choice(codes)} bytes={rng.randint(200, 90000)} ms={rng.randint(1, 900)}\n")
            f.write(line)
            written += len(line)


def main():
    targets = [Path(p) for p in sys.argv[1:]] or sorted(Path("data").glob("*/shared"))
    if not targets:
        sys.exit("No data/<name>/shared folders yet. Start a peer once, or pass folder paths.")
    tmp = Path("demo_tmp")
    tmp.mkdir(exist_ok=True)
    print("Creating server_log.txt (compressible) and random.bin (not compressible)...")
    make_text(tmp / "server_log.txt")
    (tmp / "random.bin").write_bytes(os.urandom(SIZE))
    for t in targets:
        t.mkdir(parents=True, exist_ok=True)
        for name in ("server_log.txt", "random.bin"):
            shutil.copy(tmp / name, t / name)
        print(f"  copied to {t}")
    shutil.rmtree(tmp)
    print("Done. Peers pick the files up within 10 seconds.")


if __name__ == "__main__":
    main()
