"""Flask web UI: one page plus a small JSON API. Talks only to PeerNode."""
import json
import logging
import os
import subprocess
import sys

from flask import (Flask, jsonify, redirect, render_template, request, send_file,
                   session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from ..client import AuthError, search_all


def reveal(path, select=False):
    """Open a folder or file in the computer's file manager (this page runs on the same PC)."""
    path = str(path)
    if sys.platform.startswith("win"):
        if select:
            subprocess.Popen(f'explorer /select,"{path}"')
        else:
            os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path] if select else ["open", path])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path) if select else path])


def create_app(node, http_port):
    app = Flask(__name__)
    app.secret_key = node.config.flask_secret
    # Several peers on one machine share the host 127.0.0.1, so give each its own cookie.
    app.config["SESSION_COOKIE_NAME"] = f"p2p_session_{http_port}"
    logging.getLogger("werkzeug").setLevel(logging.WARNING)   # hide the 1-per-second poll lines

    users_path = node.config.users_path

    def load_user():
        try:
            return json.loads(users_path.read_text())
        except (OSError, ValueError):
            return None

    def err(message, status=400):
        return jsonify(error=message), status

    # ------------------------------------------------------------ login
    @app.before_request
    def require_login():
        if request.endpoint in ("login", "register", "static"):
            return None
        if session.get("user"):
            return None
        if request.path.startswith("/api/"):
            return err("login required", 401)
        return redirect(url_for("login" if load_user() else "register"))

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if load_user():
            return redirect(url_for("login"))
        error = ""
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            if not username or len(password) < 4:
                error = "Pick a username and a password of at least 4 characters."
            elif password != request.form.get("confirm", ""):
                error = "The passwords do not match."
            else:
                users_path.write_text(json.dumps({
                    "username": username, "password_hash": generate_password_hash(password)}))
                session["user"] = username
                return redirect(url_for("index"))
        return render_template("login.html", mode="register", error=error, node=node)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        user = load_user()
        if not user:
            return redirect(url_for("register"))
        error = ""
        if request.method == "POST":
            if (request.form.get("username", "").strip() == user["username"]
                    and check_password_hash(user["password_hash"], request.form.get("password", ""))):
                session["user"] = user["username"]
                return redirect(url_for("index"))
            error = "Wrong username or password."
        return render_template("login.html", mode="login", error=error, node=node)

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    def index():
        return render_template("index.html", node=node, user=session["user"])

    # ------------------------------------------------------------ status, peers
    @app.get("/api/status")
    def status():
        return jsonify(name=node.name, peer_id=node.peer_id, ip=node.ip, tcp_port=node.tcp_port,
                       tls=node.tls, peers_online=len(node.peers.alive()),
                       shared=len(node.registry.ready()), settings=node.settings,
                       network_code=node.network_code, served=node.served_stats(),
                       downloads_dir=str(node.config.downloads_dir.resolve()),
                       shared_dir=str(node.config.shared_dir.resolve()))

    @app.post("/api/open")
    def open_location():
        body = request.get_json(silent=True) or {}
        what = body.get("what")
        try:
            if what == "downloads":
                reveal(node.config.downloads_dir.resolve())
            elif what == "shared":
                reveal(node.config.shared_dir.resolve())
            elif what in ("file", "folder"):
                job = node.downloads.get(int(body.get("job_id", 0)))
                if not job or not job.final_path or not job.final_path.exists():
                    return err("File not found", 404)
                reveal(job.final_path.resolve(), select=(what == "folder"))
            else:
                return err("Unknown location")
        except (OSError, ValueError) as e:
            return err(f"Could not open it: {e}", 500)
        return jsonify(ok=True)

    @app.get("/api/peers")
    def peers():
        return jsonify([p.to_dict() for p in node.peers.alive()])

    @app.post("/api/peers")
    def add_peer():
        body = request.get_json(silent=True) or {}
        host = str(body.get("host", "")).strip()
        try:
            port = int(body.get("port", 0))
        except (TypeError, ValueError):
            return err("Port must be a number")
        if not host or not port:
            return err("Enter an IP address and a port")
        try:
            peer = node.add_peer(host, port)
        except AuthError:
            return err("That peer uses a different network passphrase", 403)
        except ValueError as e:
            return err(str(e))
        except OSError as e:
            return err(f"Could not reach {host}:{port} ({e.__class__.__name__})", 502)
        return jsonify(peer.to_dict())

    # ------------------------------------------------------------ my files
    @app.get("/api/shared")
    def shared():
        return jsonify([f.to_dict() for f in node.registry.files()])

    @app.post("/api/shared")
    def share():
        f = request.files.get("file")
        if not f or not f.filename:
            return err("Choose a file first")
        name = node.registry.add_upload(f.filename, f.save)
        return jsonify(name=name)

    @app.delete("/api/shared/<file_id>")
    def unshare(file_id):
        return jsonify(ok=True) if node.registry.remove(file_id) else err("No such file", 404)

    # ------------------------------------------------------------ search, downloads
    @app.get("/api/search")
    def search():
        return jsonify(search_all(node, request.args.get("q", "")))

    @app.get("/api/downloads")
    def downloads():
        return jsonify(node.downloads.list())

    @app.post("/api/downloads")
    def start_download():
        file_id = (request.get_json(silent=True) or {}).get("file_id", "")
        try:
            job = node.downloads.start(file_id)
        except ValueError as e:
            return err(str(e), 404)
        return jsonify(job.to_dict())

    @app.post("/api/downloads/<int:job_id>/<action>")
    def control(job_id, action):
        if job_id not in node.downloads.jobs:
            return err("No such download", 404)
        handlers = {"pause": node.downloads.pause, "resume": node.downloads.resume,
                    "cancel": node.downloads.cancel}
        if action == "remove":
            node.downloads.remove(job_id)
            return jsonify(ok=True)
        if action not in handlers:
            return err("Unknown action")
        return jsonify(handlers[action](job_id).to_dict())

    @app.get("/api/downloads/<int:job_id>/file")
    def saved_file(job_id):
        job = node.downloads.get(job_id)
        if not job or job.state != "done" or not job.final_path.exists():
            return err("File not available", 404)
        return send_file(job.final_path, as_attachment=True, download_name=job.final_path.name)

    # ------------------------------------------------------------ events, settings
    @app.get("/api/events")
    def events():
        return jsonify(node.events.since(request.args.get("since", 0, type=int)))

    @app.route("/api/settings", methods=["GET", "POST"])
    def settings():
        if request.method == "POST":
            body = request.get_json(silent=True) or {}
            if "compression" in body:
                node.settings["compression"] = bool(body["compression"])
            if "max_workers" in body:
                node.settings["max_workers"] = max(1, min(4, int(body["max_workers"])))
        return jsonify(node.settings)

    return app
