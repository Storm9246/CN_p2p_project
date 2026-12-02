# P2P Share: peer-to-peer file sharing (Computer Networks project)

Every computer runs the same program and is a **peer**. Peers find each other on the LAN
with UDP broadcast, then share and download files **directly from each other** over TCP. No
central server is involved. Each peer has its own web page (Flask) for controlling it.

**Features:** peer discovery and leave detection, file sharing and listing, search across
peers, chunked transfer with SHA-256 verification, resume after pause or crash, download
from several peers at once, zlib compression, TLS encryption, a network passphrase, and a
login for the web page.

## 1. Setup (Windows, once per laptop)

1. Install Python 3.10 or newer from python.org. Tick **"Add Python to PATH"** in the installer.
2. Open a terminal (PowerShell) in this folder and run:
   ```
   py -m pip install -r requirements.txt
   ```
3. The first time you start a peer, **Windows Firewall will ask about Python. Tick "Private networks" and click Allow.**
   Otherwise peers can't see each other. If you clicked Cancel by mistake, go to
   *Windows Security → Firewall → Allow an app through firewall* and tick Python for Private.
4. Make sure your Wi-Fi is set to a **Private** network (Settings → Network → Wi-Fi → your network → Private).

## 2. Run it

**On two or three laptops on the same Wi-Fi (the normal case):**
```
py run.py --name alice
```
Use a different `--name` on each laptop.

1. The program asks for the **network passphrase** (hidden as you type, at least 4 characters).
   Agree on one beforehand: **every peer in your group must type the same one**. Peers with a
   different passphrase can't see you or download from you.
2. It prints a **network code** (for example `826967`), which also shows at the top of the web page. Compare codes:
   if one laptop shows a different code, that laptop typed a different passphrase.
3. The web page opens automatically (http://127.0.0.1:5000). The first time, you create a local username and password for it.
4. Within about 5 seconds the other laptops appear under **Peers**.

**Several peers on one laptop (for practice):** give each one its own ports. You can pass the passphrase with
`--secret` so you don't have to type it each time:
```
py run.py --name alice --tcp-port 6001 --http-port 5001 --secret classdemo
py run.py --name bob   --tcp-port 6002 --http-port 5002 --secret classdemo
py run.py --name carol --tcp-port 6003 --http-port 5003 --secret classdemo
```
If they don't find each other on their own, use **Add peer** with `127.0.0.1` and the other
peer's TCP port (for example `6001`).

### Options

| Option | Meaning |
| --- | --- |
| `--name alice` | Name the other peers see |
| `--tcp-port 6000` | Port other peers connect to (default 6000) |
| `--http-port 5000` | Port of this peer's web page (default 5000) |
| `--secret classdemo` | Network passphrase. **Must be the same on every peer.** If left out, you are asked to type it |
| `--downloads-dir PATH` | Where downloads go (default: your Downloads folder, `Downloads\P2P Share\<name>`) |
| `--peer IP:PORT` | Connect to a peer directly at startup (can repeat) |
| `--no-tls` | Turn encryption off (debugging only) |
| `--no-browser` | Don't open the web page automatically |
| `--host 0.0.0.0` | Let other devices open this peer's web page |

**Where files are:**
- **Downloads** go to your normal Downloads folder, in `Downloads\P2P Share\<name>`. Use **Open file**, **Show in folder** or **Open downloads folder** on the page to get to them.
- **Shared files** live in `data/<name>/shared/` inside this project. Share with the **Share** button, or copy files into that folder (picked up within 10 s). **Open shared folder** takes you there.
- Finished downloads are shared automatically too, so other peers can download them from you.
- `data/<name>/` also holds the peer's config, web login and TLS certificate.

## 3. If peers don't see each other

- **Check the firewall step above.** It is the most common cause.
- **University Wi-Fi often blocks device-to-device traffic.** Use a phone hotspot and connect every laptop to it.
- **Broadcast blocked but devices can still reach each other:** on one laptop, use **Add peer** with the other
  laptop's IP (printed in its terminal as "Other peers connect to ...") and its TCP port. Every peer that laptop
  knows about is then found automatically ("gossip").
- **Laptops in different places:** install Tailscale on each laptop, then use **Add peer** with the Tailscale IPs.

## 4. Seeing chunking and compression

Every download on the page shows:
- **Chunk map:** one square per 256 KB chunk, coloured by the peer that sent it. With two sources you can watch
  both colours fill the same file at once. For big files, one square stands for several chunks.
- **Compression figures:** file data received, bytes that actually crossed the network, how much compression
  saved, and how many chunks were compressed versus sent raw.
- **Per-peer split and latest chunks:** how many chunks each peer sent, and a live log of individual chunks, such as
  "chunk #12 from alice: 256 KB → 44.8 KB with zlib (−83%) · CRC32 ok".
- The **Sent to other peers** card shows the same figures from the sender's side.

To get files that show the difference clearly, run (after starting each peer once):
```
py make_demo_files.py
```
This puts `server_log.txt` (60 MB of text, compresses about 80%) and `random.bin` (60 MB of random bytes,
compresses 0%) into every `data/<name>/shared` folder on that computer. On the other laptops, copy them over or run it there too.
Video, zip and photo files behave like `random.bin`: they are already compressed.

## 5. Demo script (about 10 minutes)

1. Start the program on three laptops (A, B, C) with the same passphrase. Show the matching **network code**, the
   peers appearing in each other's **Peers** list, and the 🔒 TLS badge.
2. On A **and** B, share the same large file (300 MB or more makes the progress visible), plus the two demo files.
3. On C, click **Search** with an empty box to list every file on the network. Files show **"2 peers"**.
4. Download the large file. Point at the **chunk map** filling in two colours, plus the speed and ETA.
5. While it downloads, close the program on B. The map continues in A's colour only, and B disappears from **Peers**.
6. On a new download, press **Pause**, then **Resume**. Only the missing chunks are fetched.
   (Also works after closing and reopening the app: earlier chunks show grey as "before restart".)
7. When it finishes, it says **done** and "SHA-256 verified". Click **Show in folder** to show the file on disk.
   The file is now shared by C too.
8. Download `server_log.txt` and then `random.bin`. Compare **saved by compression**: about 80% against 0%.
   Open "Per-peer split and latest chunks" to show single chunks shrinking from 256 KB to about 45 KB, or being sent raw.
9. Start a fourth peer with a different passphrase. Its network code differs, it never appears, and the activity log shows it being rejected.

Keep a screen recording of a good run as a backup in case the network misbehaves on the day.

## 6. How it works (for the report)

```
Browser ──HTTP──► Flask web UI ──► PeerNode ──┬── UDP discovery (port 50000): HELLO / BYE broadcasts
                                              ├── TCP server: answers other peers (TLS)
                                              └── Download workers: fetch chunks from other peers (TLS)
```

**Discovery (UDP).** Every 5 s each peer broadcasts a signed `HELLO` with its id, name, TCP port, and file count.
A peer not heard from for 15 s is removed, and on clean exit a peer sends `BYE`. Peers added by hand are kept alive
by a TCP `PING`, and asking known peers for their `PEERS` list finds the rest.

**Messages (TCP).** Each message is a 4-byte length, a JSON header, and optional raw bytes.
Every connection starts with TLS, then a challenge-response:
the server sends a random nonce and the client replies `HMAC-SHA256(key, nonce + peer_id)`, where
`key = PBKDF2(passphrase)`. The passphrase itself is never sent.

| Request | Reply |
| --- | --- |
| `PING` | `PONG` |
| `PEERS` | the peers this peer knows |
| `LIST` / `SEARCH {query}` | `FILES`: name, size, chunk count, `file_id` |
| `INFO {file_id}` | `FILE_INFO` |
| `CHUNK {file_id, index, accept_compression}` | `CHUNK_DATA` header (`raw_len`, `crc32`, `compressed`) followed by the bytes |

**Files and chunks.** A file's id is its SHA-256 hash, so identical files on different peers have the same id.
Files are split into 256 KiB chunks. The downloader keeps a queue of missing chunks and runs one worker per
source peer (up to 4). If a peer disappears, its chunk goes back in the queue for another worker.
Each chunk is checked with CRC32, and the finished file with SHA-256.

**Resume.** `downloads/<file_id>.meta.json` lists the chunks already written into the `.part` file.

**Compression.** The sender zlib-compresses a chunk only if that makes it smaller, so already-compressed files
(zip, mp4, jpg) are sent as-is.

**Why UDP for discovery and TCP for transfer?** Discovery needs one-to-many announcements, and losing one doesn't matter
because another follows 5 s later. File data needs reliable, ordered delivery, which TCP provides.

**Security model and limits.**
- TLS encrypts traffic, but the certificates are self-signed and not verified.
- The passphrase is what proves a peer belongs to the group.
- The web login protects only the local web page.
- There are no per-user accounts across peers.
- Discovery only works within one LAN (broadcast domain). Other networks need manual add or a VPN such as Tailscale.

## 7. Code map

| File | What it does |
| --- | --- |
| `run.py` | Command-line entry point. Starts the peer and the web page |
| `p2p/node.py` | `PeerNode`: wires everything together. Background loops for timeouts, pings, and gossip |
| `p2p/discovery.py` | UDP HELLO/BYE broadcast and listening |
| `p2p/peers.py` | Table of known peers |
| `p2p/protocol.py` | TCP message framing |
| `p2p/security.py` | Passphrase key, HMAC, TLS certificate |
| `p2p/server.py` | TCP server that answers requests |
| `p2p/client.py` | Connects to a peer, makes requests, searches all peers |
| `p2p/files.py` | Shared files, SHA-256 hashing, reading chunks |
| `p2p/downloader.py` | Chunked, resumable, multi-peer downloads |
| `p2p/events.py` | Activity log |
| `p2p/web/` | Flask app, HTML templates, JavaScript, and CSS |
| `make_demo_files.py` | Creates a compressible and an incompressible demo file |
