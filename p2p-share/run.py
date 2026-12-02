"""Start one peer: the P2P node plus its web UI.

Examples (Windows):
    py run.py --name alice                      (asks for the network passphrase)
    py run.py --name bob --tcp-port 6002 --http-port 5002 --secret classdemo
"""
import argparse
import getpass
import socket
import sys
import threading
import webbrowser
from pathlib import Path

from p2p.node import PeerNode
from p2p.web.app import create_app


def parse_peer(text):
    host, _, port = text.rpartition(":")
    if not host or not port.isdigit():
        raise argparse.ArgumentTypeError("use IP:PORT, e.g. 192.168.1.20:6000")
    return host, int(port)


MIN_SECRET = 4


def ask_secret(given):
    """The network passphrase is required: from --secret, or typed in (hidden) at startup."""
    if given is not None:
        if len(given.strip()) < MIN_SECRET:
            sys.exit(f"--secret must be at least {MIN_SECRET} characters.")
        return given.strip()
    if not sys.stdin.isatty():
        sys.exit("No terminal to type a passphrase into. Start with --secret <passphrase>.")
    print("Every peer in your group must use the same network passphrase.")
    while True:
        secret = getpass.getpass("Network passphrase (hidden as you type): ").strip()
        if len(secret) >= MIN_SECRET:
            return secret
        print(f"Please use at least {MIN_SECRET} characters.")


def main():
    ap = argparse.ArgumentParser(description="P2P file sharing peer")
    ap.add_argument("--name", default=socket.gethostname(), help="name other peers see")
    ap.add_argument("--tcp-port", type=int, default=6000, help="port other peers connect to (default 6000)")
    ap.add_argument("--http-port", type=int, default=5000, help="port for this peer's web page (default 5000)")
    ap.add_argument("--data-dir", help="folder for this peer's files (default data/<name>)")
    ap.add_argument("--secret", help="network passphrase, the same on every peer (asked for if not given)")
    ap.add_argument("--downloads-dir", help="where downloads go (default Downloads/P2P Share/<name>)")
    ap.add_argument("--peer", action="append", type=parse_peer, default=[],
                    help="connect to this peer directly, IP:PORT (can repeat)")
    ap.add_argument("--host", default="127.0.0.1",
                    help="web page address; use 0.0.0.0 to open it from other devices")
    ap.add_argument("--broadcast", action="append", default=[],
                    help="extra broadcast address for discovery, e.g. 192.168.43.255")
    ap.add_argument("--no-tls", action="store_true", help="turn off encryption (debugging only)")
    ap.add_argument("--no-browser", action="store_true", help="don't open the web page automatically")
    args = ap.parse_args()

    secret = ask_secret(args.secret)
    data_dir = Path(args.data_dir or Path("data") / args.name)
    node = PeerNode(args.name, args.tcp_port, data_dir, secret, use_tls=not args.no_tls,
                    manual_peers=args.peer, broadcast=args.broadcast, downloads_dir=args.downloads_dir)
    try:
        node.start()
    except OSError as e:
        sys.exit(f"Could not start: {e}. Is another peer already using TCP port {args.tcp_port}?")

    url = f"http://127.0.0.1:{args.http_port}"
    print(f"\n  Peer '{node.name}'  id {node.peer_id}")
    print(f"  Other peers connect to {node.ip}:{args.tcp_port}")
    print(f"  Network code: {node.network_code}   (must match on every peer, otherwise the passphrases differ)")
    print(f"  Shared folder:    {node.config.shared_dir.resolve()}")
    print(f"  Downloads folder: {node.config.downloads_dir.resolve()}")
    print(f"  Web page: {url}   (Ctrl+C to quit)\n", flush=True)
    if not args.no_browser:
        threading.Timer(1.0, webbrowser.open, [url]).start()

    app = create_app(node, args.http_port)
    try:
        app.run(host=args.host, port=args.http_port, threaded=True, use_reloader=False, debug=False)
    except KeyboardInterrupt:
        pass
    finally:
        print("Shutting down, telling other peers goodbye...")
        node.stop()


if __name__ == "__main__":
    main()
