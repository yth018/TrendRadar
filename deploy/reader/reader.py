"""Private, append-only mobile briefing store behind an HTTPS reverse proxy."""
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

WEEK = 7 * 86400
LIMIT = 512 * 1024
ROOT = Path(__file__).resolve().parent


def create_app(folder, token):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{43,128}", token):
        raise ValueError("Expected a private upload token")
    database = folder / "editions.db"
    with closing(sqlite3.connect(database)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS editions (
            page TEXT PRIMARY KEY, picture TEXT UNIQUE NOT NULL,
            expires INTEGER NOT NULL, html BLOB NOT NULL, cover BLOB NOT NULL)""")
    cover = (folder / "cover.png").read_bytes()

    def app(env, start):
        path = env["PATH_INFO"]
        method = env["REQUEST_METHOD"]

        def reply(status, data=b"", mime="text/plain"):
            headers = [("Content-Type", mime), ("Content-Length", str(len(data))),
                       ("Cache-Control", "private, no-store"), ("Referrer-Policy", "no-referrer"),
                       ("X-Robots-Tag", "noindex, nofollow, noarchive"),
                       ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
                       ("Content-Security-Policy", "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox; default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")]
            start(status, headers)
            return [b"" if method == "HEAD" else data]

        now = int(time.time())
        if path == "/healthz" and method in ("GET", "HEAD"):
            return reply("200 OK", b"trendradar-reader OK\n")
        if path == "/api/editions" and method == "POST":
            if not secrets.compare_digest(env.get("HTTP_AUTHORIZATION", "").encode(),
                                          ("Bearer " + token).encode()):
                return reply("401 Unauthorized")
            if env.get("CONTENT_TYPE", "").lower().split(";")[0] != "text/html":
                return reply("415 Unsupported Media Type")
            size = int(env.get("CONTENT_LENGTH") or 0)
            if not 1 <= size <= LIMIT:
                return reply("413 Payload Too Large")
            data = env["wsgi.input"].read(size)
            if len(data) != size or not data.lower().startswith(b"<!doctype html>"):
                return reply("400 Bad Request")
            page, picture = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("INSERT INTO editions VALUES (?,?,?,?,?)",
                           (page, picture, now + WEEK, data, cover))
            return reply("201 Created", json.dumps({
                "page": "/read/" + page, "picture": "/cover/" + picture,
                "expires": now + WEEK}).encode(), "application/json")

        match = re.fullmatch(r"/(read|cover)/([A-Za-z0-9_-]{43})", path)
        if method not in ("GET", "HEAD") or not match:
            return reply("404 Not Found")
        with closing(sqlite3.connect(database)) as db:
            if match[1] == "read":
                row = db.execute("SELECT html FROM editions WHERE page=? AND expires>?",
                                 (match[2], now)).fetchone()
                mime = "text/html; charset=utf-8"
            else:
                row = db.execute("SELECT cover FROM editions WHERE picture=? AND expires>?",
                                 (match[2], now)).fetchone()
                mime = "image/png"
        return reply("200 OK", row[0], mime) if row else reply("404 Not Found")

    return app


if __name__ == "__main__":
    from waitress import serve
    os.umask(0o077)
    serve(create_app(ROOT / "private", (ROOT / "private/upload-token").read_text().strip()),
          listen="127.0.0.1:18743 172.17.0.1:18743", max_request_body_size=LIMIT,
          max_request_header_size=16384, connection_limit=64, channel_timeout=30,
          expose_tracebacks=False, ident="reader")
