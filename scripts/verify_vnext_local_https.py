"""對隔離的生產 Compose 做本機 HTTPS、媒體授權與代理日誌驗收。"""

import argparse
import hashlib
import http.client
import json
import os
import ssl
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

import httpx


def verify(args) -> dict:
    if os.environ.get("GSL_ISOLATED_HTTPS_TEST") != "1":
        raise RuntimeError("需明確啟用隔離 HTTPS 測試")
    origin = f"https://localhost:{args.tls_port}"
    log: list[str] = []

    class Proxy(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def forward(self):
            log.append(f"{self.command} {urlsplit(self.path).path}")
            body = self.rfile.read(int(self.headers.get("Content-Length", "0"))) or None
            headers = {name: value for name, value in self.headers.items() if name.lower() != "connection"}
            headers["X-Forwarded-Proto"] = "https"
            upstream = http.client.HTTPConnection("127.0.0.1", args.upstream_port, timeout=40)
            try:
                upstream.request(self.command, self.path, body=body, headers=headers)
                response = upstream.getresponse()
                payload = response.read()
                self.send_response_only(response.status)
                for name, value in response.getheaders():
                    if name.lower() not in {"connection", "transfer-encoding", "content-length"}:
                        self.send_header(name, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            finally:
                upstream.close()

        do_GET = do_POST = do_PUT = forward

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", args.tls_port), Proxy) as server:
        certificate = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        certificate.load_cert_chain(args.cert, args.key)
        server.socket = certificate.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            return exercise(args, origin, log)
        finally:
            server.shutdown()
            thread.join(timeout=5)


def exercise(args, origin: str, log: list[str]) -> dict:
    trust = ssl.create_default_context(cafile=str(args.cert))
    password = os.environ["GSL_HTTPS_FIXTURE_PASSWORD"]
    marker = "local-proxy-redaction-fixture-marker"
    with httpx.Client(base_url=origin, verify=trust, timeout=45, headers={"Origin": origin}, trust_env=False) as client:
        login = client.post("/api/auth/login", json={"email": args.email, "password": password})
        login.raise_for_status()
        token = login.json()["access_token"]
        cookie = login.cookies["gsl_session"]
        flags = login.headers["set-cookie"].lower()
        assert all(flag in flags for flag in ("secure", "httponly", "samesite=lax"))
        tls = login.extensions["network_stream"].get_extra_info("ssl_object").version()
        assert client.get("/api/auth/me").status_code == 200
        assert client.get(f"/api/auth/me?note={marker}").status_code == 200
        assert client.get(f"http://localhost:{args.upstream_port}/api/auth/me").status_code == 401
        assert client.post("/api/sessions", headers={"Origin": "https://other.fixture.invalid"},
                           json={"title": "隔離來源檢查"}).status_code == 403
        practice = client.post("/api/sessions", json={"title": "HTTPS 媒體驗收"}).raise_for_status().json()
        with args.source.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        upload = client.post("/api/uploads/initiate", json={
            "session_id": practice["id"], "filename": "fixture.mov", "mime_type": "video/quicktime",
            "size_bytes": args.source.stat().st_size, "sha256": digest,
        }).raise_for_status().json()
        prefix = f"/api/uploads/{upload['upload_id']}"
        with args.source.open("rb") as source:
            for number in range(1, upload["total_parts"] + 1):
                client.put(f"{prefix}/parts/{number}/content",
                           content=source.read(upload["part_size_bytes"])).raise_for_status()
        completed = client.post(f"{prefix}/complete", json={}).raise_for_status().json()
        assert completed["validation_pending"] is True
        video = upload["video_id"]
        stream = f"/api/videos/{video}/stream?source=original"
        assert client.get(stream, headers={"Range": "bytes=0-127"}).status_code == 409
        job = client.post(f"/api/videos/{video}/analyze").raise_for_status().json()
        for _ in range(110):
            status = client.get(f"/api/jobs/{job['job_id']}").raise_for_status().json()["status"]
            if status == "completed":
                break
            assert status not in {"failed", "cancelled"}, status
            time.sleep(1)
        else:
            raise RuntimeError("影片分析逾時")
        responses = Counter()
        for source in ("original", "proxy"):
            response = client.get(f"/api/videos/{video}/stream?source={source}", headers={"Range": "bytes=0-127"})
            assert response.status_code == 206 and len(response.content) == 128
            assert response.headers["cache-control"] == "private, no-store"
            responses[response.status_code] += 1
        client.post("/api/auth/logout").raise_for_status()
        assert client.get("/api/auth/me").status_code == 401
        assert client.get(stream, headers={"Cookie": f"gsl_session={cookie}", "Range": "bytes=0-127"}).status_code == 401
        records = "\n".join(log)
        assert records and all(value not in records for value in (marker, token, cookie, password))
        return {"status": "PASS", "tls": tls, "secure_httponly_cookie": True, "origin_rejected": True,
                "cleartext_cookie_omitted": True, "logout_revoked_previous_cookie": True,
                "protected_ranges": responses, "local_proxy_log_requests": len(log),
                "plaintext_credentials_in_local_proxy_log": 0}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("cert", type=Path)
    parser.add_argument("key", type=Path)
    parser.add_argument("--upstream-port", type=int, required=True)
    parser.add_argument("--tls-port", type=int, required=True)
    parser.add_argument("--email", default="golfer@swinglab.local")
    print(json.dumps(verify(parser.parse_args()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
