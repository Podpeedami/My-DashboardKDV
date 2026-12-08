#!/usr/bin/env python3
"""Docker API proxy with strict read endpoints and three allowlisted lifecycle actions."""

import http.client
import json
import os
import re
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

SOCKET_PATH = os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock")
LIST_PATH = re.compile(r"^/(?:v[0-9]+\.[0-9]+/)?containers/json$")
DETAIL_PATH = re.compile(r"^/(?:v[0-9]+\.[0-9]+/)?containers/([0-9a-fA-F]{12,64})/json$")
VERSION_PATH = re.compile(r"^/(?:v[0-9]+\.[0-9]+/)?version$")
ACTION_PATH = re.compile(r"^/(?:v[0-9]+\.[0-9]+/)?containers/([0-9a-fA-F]{12,64})/(start|stop|restart)$")
PROTECTED_CONTAINER_NAMES = {"my-dashboardkdv", "my-dashboardkdv-docker-proxy"}


class UnixHTTPConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5)
        self.sock.connect(SOCKET_PATH)


def docker_get(path):
    connection = UnixHTTPConnection("localhost", timeout=6)
    try:
        connection.request("GET", path, headers={"Host": "localhost", "Accept": "application/json", "Connection": "close"})
        response = connection.getresponse()
        payload = response.read(16 * 1024 * 1024 + 1)
        if len(payload) > 16 * 1024 * 1024:
            raise ValueError("Docker response exceeds size limit")
        if response.status < 200 or response.status >= 300:
            raise RuntimeError("Docker API returned HTTP %s" % response.status)
        return json.loads(payload.decode("utf-8"))
    finally:
        connection.close()


def docker_post(path):
    connection = UnixHTTPConnection("localhost", timeout=6)
    try:
        connection.request("POST", path, body=b"", headers={"Host": "localhost", "Content-Length": "0", "Connection": "close"})
        response = connection.getresponse()
        payload = response.read(4096)
        if response.status not in (200, 201, 202, 204, 304):
            detail = payload.decode("utf-8", errors="replace")[:240]
            raise RuntimeError("Docker API returned HTTP %s: %s" % (response.status, detail))
        return response.status
    finally:
        connection.close()


def safe_container_list(items):
    result = []
    for item in items:
        labels = item.get("Labels") or {}
        result.append({
            "Id": str(item.get("Id") or ""),
            "Names": [str(name) for name in (item.get("Names") or [])],
            "Image": str(item.get("Image") or ""),
            "State": str(item.get("State") or ""),
            "Status": str(item.get("Status") or ""),
            "Created": item.get("Created"),
            "Ports": [{
                "IP": str(port.get("IP") or ""),
                "PrivatePort": int(port.get("PrivatePort") or 0),
                "PublicPort": int(port.get("PublicPort") or 0),
                "Type": str(port.get("Type") or "tcp"),
            } for port in (item.get("Ports") or [])],
            "Labels": {
                key: str(labels[key])
                for key in ("com.docker.compose.project", "com.docker.compose.service")
                if key in labels
            },
        })
    return result


def safe_container_detail(item):
    state = item.get("State") or {}
    health = state.get("Health") or {}
    safe_state = {"StartedAt": str(state.get("StartedAt") or "")}
    if health.get("Status"):
        safe_state["Health"] = {"Status": str(health["Status"])}
    return {
        "State": safe_state,
        "RestartCount": int(item.get("RestartCount") or 0),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "KDV-Docker-Restricted-Proxy/1.1"
    sys_version = ""

    def send_json(self, status, value):
        body = json.dumps(value, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlsplit(self.path)
        path = parsed.path

        try:
            if LIST_PATH.fullmatch(path):
                query = parse_qsl(parsed.query, keep_blank_values=True)
                if any(key != "all" or value not in ("0", "1") for key, value in query):
                    return self.send_json(400, {"error": "Unsupported query parameters"})
                data = docker_get(path + (("?" + parsed.query) if parsed.query else ""))
                return self.send_json(200, safe_container_list(data))

            if DETAIL_PATH.fullmatch(path):
                if parsed.query:
                    return self.send_json(400, {"error": "Query parameters are not allowed"})
                data = docker_get(path)
                return self.send_json(200, safe_container_detail(data))

            if VERSION_PATH.fullmatch(path):
                if parsed.query:
                    return self.send_json(400, {"error": "Query parameters are not allowed"})
                data = docker_get(path)
                return self.send_json(200, {"Version": str(data.get("Version") or "")})

            return self.send_json(403, {"error": "Docker API endpoint is not allowed"})
        except (OSError, http.client.HTTPException, ValueError, RuntimeError) as exc:
            self.send_json(502, {"error": "Docker API request failed", "detail": str(exc)[:240]})

    def do_HEAD(self):
        self.send_json(405, {"error": "Only GET and allowlisted lifecycle POST actions are allowed"})

    def do_POST(self):
        parsed = urlsplit(self.path)
        match = ACTION_PATH.fullmatch(parsed.path)
        if not match or parsed.query:
            return self.send_json(403, {"error": "Docker action is not allowed"})
        if self.headers.get("Content-Length", "0") != "0" or self.headers.get("Transfer-Encoding"):
            return self.send_json(400, {"error": "Request body is not allowed"})
        container_id, action = match.groups()
        try:
            inspected = docker_get("/containers/%s/json" % container_id)
            container_name = str(inspected.get("Name") or "").lstrip("/").lower()
            if container_name in PROTECTED_CONTAINER_NAMES:
                return self.send_json(403, {"error": "Managing the Dashboard containers is forbidden"})
            docker_post("/containers/%s/%s" % (container_id, action))
            return self.send_json(200, {"ok": True, "action": action})
        except (OSError, http.client.HTTPException, ValueError, RuntimeError) as exc:
            self.send_json(502, {"error": "Docker action failed", "detail": str(exc)[:240]})

    def do_PUT(self):
        self.send_json(405, {"error": "Only GET is allowed"})

    def do_PATCH(self):
        self.send_json(405, {"error": "Only GET is allowed"})

    def do_DELETE(self):
        self.send_json(405, {"error": "Only GET is allowed"})

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 2375), Handler)
    server.daemon_threads = True
    print("KDV restricted Docker API proxy listening on :2375", flush=True)
    server.serve_forever()
