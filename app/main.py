from pathlib import Path, PurePosixPath
import asyncio
import hashlib
import json
import html
import ipaddress
import logging
import mimetypes
import os
import re
import shutil
import subprocess
import socket
import sqlite3
import stat
import tempfile
import threading
import zipfile
import urllib.parse
import time
import secrets
import urllib.request
import urllib.error
import uuid
from html.parser import HTMLParser
from typing import Literal, Optional
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import base64
from time import perf_counter
from urllib.parse import urlsplit, urlunsplit

from fastapi import FastAPI, HTTPException, UploadFile, File, Request
from fastapi.responses import FileResponse, Response
import httpx
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.docker_engine import list_containers, container_action, container_mounts
from app.host_metrics import get_host_metrics

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR.parent / "data"
DB_PATH = DATA_DIR / "dashboard.db"
SERVER_HISTORY_INTERVAL_SECONDS = 60
SERVER_HISTORY_RETENTION_SECONDS = 30 * 24 * 60 * 60
_SERVER_HISTORY_STOP = threading.Event()
_SERVER_HISTORY_THREAD = None
logger = logging.getLogger(__name__)
ICONS_DIR = DATA_DIR / "icons"
BACKGROUNDS_DIR = DATA_DIR / "backgrounds"
TILE_BACKGROUNDS_DIR = DATA_DIR / "tile-backgrounds"
BACKUPS_DIR = DATA_DIR / "backups"
STATIC_DIR = BASE_DIR / "static"

# Embedded-app reverse proxy sessions. The iframe is served from the same
# Dashboard origin so apps that rely on first-party cookies (notably mStream)
# can complete authentication inside the embedded view. Sessions are in-memory
# and expire automatically; the target URL is never persisted to SQLite.
DEFAULT_BACKGROUND_SOURCE = STATIC_DIR / "assets" / "default-background.png"
DEFAULT_BACKGROUND_NAME = "my-dashboardkdv-default.png"
DATA_DIR.mkdir(parents=True, exist_ok=True)
ICONS_DIR.mkdir(parents=True, exist_ok=True)
BACKGROUNDS_DIR.mkdir(parents=True, exist_ok=True)
TILE_BACKGROUNDS_DIR.mkdir(parents=True, exist_ok=True)
BACKUPS_DIR.mkdir(parents=True, exist_ok=True)

BACKUP_FORMAT = "MyDashboardKDV-full-backup"
BACKUP_FORMAT_VERSION = 1
BACKUP_RETENTION_COUNT = 5
MAX_BACKUP_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024
MAX_BACKUP_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024
MAX_BACKUP_FILES = 20000
BACKUP_FILENAME_RE = re.compile(r"^my-dashboardkdv-backup-\d{8}-\d{6}-\d{6}-(?:manual|before-restore)\.zip$")
BACKUP_OPERATION_LOCK = threading.Lock()

APP_TILE_SIZES = {'mini', 'small', 'medium', 'wide', 'tall', 'large', 'xl', 'hero'}


# One-shot discovery of common HTTP services across the local network.
# This is intentionally a manual discovery feature, not continuous status monitoring.
LOCAL_SERVICE_HOST = "host.docker.internal"
LOCAL_DISCOVERY_MAX_HOSTS = 256
LOCAL_DISCOVERY_DEFAULT_TIMEOUT = httpx.Timeout(1.5, connect=0.45)
LOCAL_SERVICE_CANDIDATES = [
    (80, ("http",), "🌐", "Веб-сервис"),
    (443, ("https",), "🔒", "HTTPS веб-сервис"),
    (3000, ("http",), "🌐", "Веб-сервис на порту 3000"),
    (3001, ("http",), "🌐", "Веб-сервис на порту 3001"),
    (5000, ("http",), "🌐", "Веб-сервис на порту 5000"),
    (5001, ("https", "http"), "🌐", "Веб-сервис на порту 5001"),
    (7000, ("http",), "🌐", "Веб-сервис на порту 7000"),
    (8000, ("http",), "🌐", "Веб-сервис на порту 8000"),
    (8080, ("http",), "🌐", "Веб-сервис на порту 8080"),
    (8081, ("http",), "🌐", "Веб-сервис на порту 8081"),
    (8096, ("http",), "📺", "Emby / Jellyfin"),
    (8097, ("http",), "📺", "Медиа-сервис на порту 8097"),
    (8123, ("http",), "🏠", "Home Assistant"),
    (8181, ("http",), "🌐", "Веб-сервис на порту 8181"),
    (8200, ("http",), "🌐", "Веб-сервис на порту 8200"),
    (8989, ("http",), "📺", "Sonarr"),
    (9000, ("http",), "🐳", "Portainer"),
    (9090, ("http",), "📊", "Prometheus"),
    (32400, ("http",), "🎬", "Plex"),
    (5055, ("http",), "🎬", "Overseerr"),
    (6767, ("http",), "🎬", "Bazarr"),
    (7878, ("http",), "🎬", "Radarr"),
    (8686, ("http",), "🎵", "Lidarr"),
    (9696, ("http",), "🧰", "Prowlarr"),
]

LOCAL_SERVICE_SIGNATURES = (
    (("mstream", "file explorer", "now playing"), "mStream Music", "🎵", "Локальная музыкальная библиотека"),
    (("grafana",), "Grafana", "📊", "Мониторинг и графики"),
    (("emby",), "Emby", "📺", "Домашний медиасервер"),
    (("jellyfin",), "Jellyfin", "📺", "Домашний медиасервер"),
    (("portainer",), "Portainer", "🐳", "Управление Docker"),
    (("home assistant",), "Home Assistant", "🏠", "Умный дом"),
    (("sonarr",), "Sonarr", "📺", "Автоматизация сериалов"),
    (("radarr",), "Radarr", "🎬", "Автоматизация фильмов"),
    (("lidarr",), "Lidarr", "🎵", "Автоматизация музыки"),
    (("prowlarr",), "Prowlarr", "🧰", "Менеджер индексаторов"),
    (("bazarr",), "Bazarr", "🎬", "Субтитры для медиасерверов"),
    (("overseerr",), "Overseerr", "🎬", "Запросы медиаконтента"),
    (("plex",), "Plex", "🎬", "Домашний медиасервер"),
    (("prometheus",), "Prometheus", "📊", "Сбор метрик"),
)


def _extract_page_title(text: str) -> str:
    match = re.search(r"<title[^>]*>(.*?)</title>", text or "", flags=re.I | re.S)
    if not match:
        return ""
    value = re.sub(r"\s+", " ", html.unescape(match.group(1))).strip()
    return value[:160]


def _identify_local_service(port: int, title: str, body: str, fallback_name: str, fallback_icon: str, fallback_description: str):
    haystack = f"{title}\n{body[:50000]}".lower()
    for needles, name, icon, description in LOCAL_SERVICE_SIGNATURES:
        if any(needle in haystack for needle in needles):
            return name, icon, description
    return fallback_name, fallback_icon, fallback_description


async def _probe_network_service(client: httpx.AsyncClient, ip: str, port: int, schemes: tuple[str, ...], icon: str, fallback_name: str, semaphore: asyncio.Semaphore):
    async with semaphore:
        for scheme in schemes:
            url = f"{scheme}://{ip}:{port}/"
            try:
                response = await client.get(
                    url,
                    headers={"User-Agent": "My DashboardKDV Local Network Discovery/2.9.1", "Accept": "text/html,application/json;q=0.9,*/*;q=0.1"},
                    follow_redirects=False ,
                )
                content_type = response.headers.get("content-type", "")
                body = response.text[:50000] if "text" in content_type.lower() or "html" in content_type.lower() or "json" in content_type.lower() else ""
                title = _extract_page_title(body)
                name, detected_icon, description = _identify_local_service(port, title, body, fallback_name, icon, fallback_name)
                return {
                    "ip": ip,
                    "port": port,
                    "url": url.rstrip("/"),
                    "name": name,
                    "icon": detected_icon,
                    "description": description,
                    "title": title,
                    "status_code": response.status_code,
                }
            except (httpx.HTTPError, ValueError, UnicodeError):
                continue
    return None


def _normalise_discovery_network(network_value: str) -> ipaddress.IPv4Network:
    value = (network_value or "").strip()
    if not value:
        raise ValueError("Укажите IPv4-сеть, например 192.168.1.0/24")
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError as exc:
        raise ValueError("Неверная IPv4-сеть. Пример: 192.168.1.0/24") from exc
    if network.version != 4 or not network.is_private:
        raise ValueError("Разрешено сканировать только приватные IPv4-сети (192.168.x.x, 10.x.x.x, 172.16-31.x.x)")
    if network.num_addresses > LOCAL_DISCOVERY_MAX_HOSTS:
        raise ValueError(f"Сеть слишком большая. Максимум {LOCAL_DISCOVERY_MAX_HOSTS} адресов; используйте, например, /24")
    return network

MAX_ICON_BYTES = 5 * 1024 * 1024
MAX_BACKGROUND_BYTES = 8 * 1024 * 1024
ALLOWED_ICON_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico"}
ALLOWED_BACKGROUND_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
ALLOWED_BACKGROUND_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
ALLOWED_ICON_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/x-icon": ".ico",
    "image/vnd.microsoft.icon": ".ico",
}

app = FastAPI(title="My DashboardKDV", version="2.28.1")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.mount("/icons", StaticFiles(directory=ICONS_DIR), name="icons")
app.mount("/backgrounds", StaticFiles(directory=BACKGROUNDS_DIR), name="backgrounds")
app.mount("/tile-backgrounds", StaticFiles(directory=TILE_BACKGROUNDS_DIR), name="tile-backgrounds")

EMBEDDED_SESSION_TTL = 3600
EMBEDDED_SESSION_PATTERN = re.compile(r"^/embedded/([A-Za-z0-9_-]{24,64})(?:/.*)?$")
embedded_sessions: dict[str, dict[str, object]] = {}


def _cleanup_embedded_sessions() -> None:
    now = time.time()
    for session_id, data in list(embedded_sessions.items()):
        if float(data.get("expires_at", 0)) <= now:
            embedded_sessions.pop(session_id, None)


def _normalize_proxy_target(url: str) -> str:
    value = (url or "").strip()
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise HTTPException(400, "URL встроенного приложения должен начинаться с http:// или https://")

    host = parts.hostname or ""
    port = parts.port
    if host in {"localhost", "127.0.0.1"}:
        host = "host.docker.internal"
        authority = host + (f":{port}" if port else "")
        return urlunsplit((parts.scheme, authority, parts.path, parts.query, ""))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))


def _embedded_session_from_request(request: Request) -> str | None:
    _cleanup_embedded_sessions()
    referer = request.headers.get("referer", "")
    if not referer:
        return None
    try:
        ref_path = urlsplit(referer).path
    except ValueError:
        return None
    match = EMBEDDED_SESSION_PATTERN.match(ref_path)
    if match and match.group(1) in embedded_sessions:
        return match.group(1)
    return None


def _rewrite_location(location: str, session_id: str) -> str:
    if not location:
        return location
    parts = urlsplit(location)
    target = str(embedded_sessions.get(session_id, {}).get("target", ""))
    target_parts = urlsplit(target) if target else None
    if parts.scheme and parts.netloc and target_parts:
        if parts.scheme == target_parts.scheme and parts.netloc == target_parts.netloc:
            path = parts.path or "/"
            return urlunsplit(("", "", f"/embedded/{session_id}{path}", parts.query, parts.fragment))
        return location
    path = parts.path or "/"
    if not path.startswith("/"):
        path = "/" + path
    if path.startswith("/embedded/"):
        return location
    return urlunsplit(("", "", f"/embedded/{session_id}{path}", parts.query, parts.fragment))


def _rewrite_set_cookie(cookie: str) -> str:
    # Store upstream auth cookies on the Dashboard origin. mStream uses the
    # x-access-token cookie for JWT authentication.
    cookie = re.sub(r";\s*Domain=[^;]+", "", cookie, flags=re.I)
    if not re.search(r";\s*Path=", cookie, flags=re.I):
        cookie += "; Path=/"
    return cookie


def _rewrite_forwarded_headers(request: Request, target: str, session_id: str) -> dict[str, str]:
    target_parts = urlsplit(target)
    headers: dict[str, str] = {}
    for name, value in request.headers.items():
        lower = name.lower()
        if lower in {"host", "content-length", "connection", "accept-encoding", "origin", "referer", "sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest"}:
            continue
        headers[name] = value
    # Upstream should see its own origin rather than Dashboard's origin.
    upstream_origin = f"{target_parts.scheme}://{target_parts.netloc}"
    if request.headers.get("origin"):
        headers["origin"] = upstream_origin
    incoming_referer = request.headers.get("referer", "")
    if incoming_referer:
        ref_parts = urlsplit(incoming_referer)
        if ref_parts.path.startswith("/embedded/"):
            prefix = f"/embedded/{session_id}"
            stripped = ref_parts.path[len(prefix):] if ref_parts.path.startswith(prefix) else "/"
            headers["referer"] = urlunsplit((target_parts.scheme, target_parts.netloc, stripped or "/", ref_parts.query, ref_parts.fragment))
        else:
            headers["referer"] = incoming_referer
    headers["x-forwarded-host"] = request.headers.get("host", "")
    headers["x-forwarded-proto"] = request.url.scheme
    return headers


async def _proxy_embedded_request(request: Request, session_id: str, subpath: str = "") -> Response:
    session = embedded_sessions.get(session_id)
    if not session or float(session.get("expires_at", 0)) <= time.time():
        embedded_sessions.pop(session_id, None)
        raise HTTPException(404, "Сессия встроенного приложения истекла")

    target = str(session["target"]).rstrip("/") + "/" + subpath.lstrip("/")
    if request.url.query:
        target += "?" + request.url.query

    body = await request.body()
    forwarded_headers = _rewrite_forwarded_headers(request, target, session_id)

    timeout = httpx.Timeout(60.0, connect=10.0)
    async with httpx.AsyncClient(follow_redirects=False, timeout=timeout) as client:
        try:
            upstream = await client.request(request.method, target, headers=forwarded_headers, content=body)
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"Не удалось открыть встроенное приложение: {exc}") from exc

    response = Response(content=upstream.content, status_code=upstream.status_code)
    for name, value in upstream.headers.items():
        lower = name.lower()
        if lower in {"content-length", "transfer-encoding", "connection", "content-encoding", "set-cookie", "location"}:
            continue
        response.headers[name] = value
    for cookie in upstream.headers.get_list("set-cookie"):
        response.headers.append("set-cookie", _rewrite_set_cookie(cookie))
    location = upstream.headers.get("location")
    if location:
        response.headers["location"] = _rewrite_location(location, session_id)
    return response




@app.middleware("http")
async def embedded_proxy_middleware(request: Request, call_next):
    session_id = _embedded_session_from_request(request)
    path = request.url.path
    if session_id and not path.startswith("/embedded/") and not path.startswith("/static/"):
        return await _proxy_embedded_request(request, session_id, path.lstrip("/"))
    return await call_next(request)


@app.post("/api/embedded/session")
async def create_embedded_session(request: Request):
    payload = await request.json()
    target = _normalize_proxy_target(str(payload.get("url", "")))
    _cleanup_embedded_sessions()
    session_id = secrets.token_urlsafe(24)
    embedded_sessions[session_id] = {"target": target, "expires_at": time.time() + EMBEDDED_SESSION_TTL}
    return {"id": session_id, "url": f"/embedded/{session_id}/"}


@app.api_route("/embedded/{session_id}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
@app.api_route("/embedded/{session_id}/", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
async def embedded_entry(request: Request, session_id: str):
    return await _proxy_embedded_request(request, session_id, "")


@app.api_route("/embedded/{session_id}/{subpath:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
async def embedded_prefixed_proxy(request: Request, session_id: str, subpath: str):
    return await _proxy_embedded_request(request, session_id, subpath)




class Category(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    icon: str = Field(default="📁", max_length=500)


class AppItem(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=500)
    description: str = Field(default="", max_length=300)
    category_id: int
    group_id: Optional[int] = None
    icon: str = Field(default="🚀", max_length=500)
    favorite: bool = False
    open_mode: Literal['external', 'embedded'] = 'external'
    size: Literal['mini', 'small', 'medium', 'wide', 'tall', 'large', 'xl', 'hero'] = 'medium'
    status_enabled: bool = True
    tile_bg_mode: Literal['default', 'color', 'image'] = 'default'
    tile_bg_value: str = Field(default="", max_length=2048)
    tile_bg_scale: int = Field(default=100, ge=50, le=200)
    tile_opacity: float = Field(default=0.90, ge=0.45, le=1.0)
    tile_blur: float = Field(default=6.0, ge=0.0, le=20.0)
    tile_icon_size: int = Field(default=48, ge=24, le=96)
    tile_title_size: int = Field(default=17, ge=12, le=28)
    tile_title_color: str = Field(default='#ffffff', pattern=r'^#[0-9a-fA-F]{6}$')
    tile_description_color: str = Field(default='#cbd5e1', pattern=r'^#[0-9a-fA-F]{6}$')
    tile_url_color: str = Field(default='#94a3b8', pattern=r'^#[0-9a-fA-F]{6}$')
    tile_show_description: bool = True
    tile_show_url: bool = False


class ExportCategory(BaseModel):
    id: int
    name: str = Field(min_length=1, max_length=100)
    icon: str = Field(default="📁", max_length=500)
    sort_order: int = 0


class ExportGroup(BaseModel):
    id: int
    category_id: int
    name: str = Field(min_length=1, max_length=100)
    icon: str = Field(default="📂", max_length=500)
    sort_order: int = 0


class ExportApp(BaseModel):
    id: int
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=500)
    description: str = Field(default="", max_length=300)
    category_id: int
    group_id: Optional[int] = None
    icon: str = Field(default="🚀", max_length=500)
    favorite: bool = False
    open_mode: Literal['external', 'embedded'] = 'external'
    size: Literal['mini', 'small', 'medium', 'wide', 'tall', 'large', 'xl', 'hero'] = 'medium'
    status_enabled: bool = True
    tile_bg_mode: Literal['default', 'color', 'image'] = 'default'
    tile_bg_value: str = Field(default="", max_length=2048)
    tile_bg_scale: int = Field(default=100, ge=50, le=200)
    tile_opacity: float = Field(default=0.90, ge=0.45, le=1.0)
    tile_blur: float = Field(default=6.0, ge=0.0, le=20.0)
    tile_icon_size: int = Field(default=48, ge=24, le=96)
    tile_title_size: int = Field(default=17, ge=12, le=28)
    tile_title_color: str = Field(default='#ffffff', pattern=r'^#[0-9a-fA-F]{6}$')
    tile_description_color: str = Field(default='#cbd5e1', pattern=r'^#[0-9a-fA-F]{6}$')
    tile_url_color: str = Field(default='#94a3b8', pattern=r'^#[0-9a-fA-F]{6}$')
    tile_show_description: bool = True
    tile_show_url: bool = False
    sort_order: int = 0


class ReorderApps(BaseModel):
    ids: list[int] = Field(default_factory=list)


class BulkAppsUpdate(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=500)
    category_id: Optional[int] = None
    size: Optional[Literal['mini', 'small', 'medium', 'wide', 'tall', 'large', 'xl', 'hero']] = None


class BulkAppsDelete(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=500)


class DashboardSettings(BaseModel):
    version: int = 1
    app_name: str = "My DashboardKDV"
    theme: str = "dark"
    categories: list[ExportCategory] = Field(default_factory=list)
    groups: list[ExportGroup] = Field(default_factory=list)
    apps: list[ExportApp] = Field(default_factory=list)
    emby: dict = Field(default_factory=dict)
    background: dict = Field(default_factory=dict)
    appearance: dict = Field(default_factory=dict)
    assets: list[dict] = Field(default_factory=list)
    preferences: dict = Field(default_factory=dict)


class SelectedAppsImport(BaseModel):
    type: Literal["my-dashboardkdv-selected-apps"]
    version: int = 1
    categories: list[ExportCategory] = Field(default_factory=list)
    groups: list[ExportGroup] = Field(default_factory=list)
    apps: list[ExportApp] = Field(default_factory=list)
    assets: list[dict] = Field(default_factory=list)


class EmbyConfig(BaseModel):
    name: str = Field(default="Emby", max_length=100)
    url: str = Field(default="", max_length=500)
    api_key: str = Field(default="", max_length=500)
    enabled: bool = True


def db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    with db() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS server_metrics_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sampled_at INTEGER NOT NULL,
            cpu_percent REAL NOT NULL,
            memory_used_percent REAL NOT NULL,
            memory_used_bytes INTEGER NOT NULL,
            memory_total_bytes INTEGER NOT NULL,
            swap_used_percent REAL NOT NULL,
            rx_bytes_per_second REAL NOT NULL,
            tx_bytes_per_second REAL NOT NULL
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_server_metrics_history_sampled_at "
            "ON server_metrics_history(sampled_at)"
        )
        conn.execute("DROP TABLE IF EXISTS servers")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE,
            icon TEXT NOT NULL DEFAULT '📁',
            sort_order INTEGER NOT NULL DEFAULT 0)"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            icon TEXT NOT NULL DEFAULT '📂',
            sort_order INTEGER NOT NULL DEFAULT 0,
            UNIQUE(category_id, name),
            FOREIGN KEY(category_id) REFERENCES categories(id) ON UPDATE CASCADE ON DELETE CASCADE)"""
        )
        conn.execute(
            """CREATE INDEX IF NOT EXISTS idx_groups_category_order ON groups(category_id, sort_order, id)"""
        )

        conn.execute(
            """CREATE TABLE IF NOT EXISTS apps (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, url TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '', category_id INTEGER NOT NULL,
            icon TEXT NOT NULL DEFAULT '🚀', favorite INTEGER NOT NULL DEFAULT 0,
            open_mode TEXT NOT NULL DEFAULT 'external',
            size TEXT NOT NULL DEFAULT 'medium',
            status_enabled INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(category_id) REFERENCES categories(id) ON UPDATE CASCADE ON DELETE RESTRICT)"""
        )
        category_columns = {row['name'] for row in conn.execute("PRAGMA table_info(categories)").fetchall()}
        if 'sort_order' not in category_columns:
            conn.execute("ALTER TABLE categories ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0")
        if conn.execute("SELECT COUNT(*) FROM categories WHERE sort_order != 0").fetchone()[0] == 0:
            conn.execute("UPDATE categories SET sort_order = id - 1")

        app_columns = {row['name'] for row in conn.execute("PRAGMA table_info(apps)").fetchall()}
        added_tile_icon_size = False
        added_tile_title_size = False
        if 'open_mode' not in app_columns:
            conn.execute("ALTER TABLE apps ADD COLUMN open_mode TEXT NOT NULL DEFAULT 'external'")
        if 'size' not in app_columns:
            conn.execute("ALTER TABLE apps ADD COLUMN size TEXT NOT NULL DEFAULT 'medium'")
        if 'status_enabled' not in app_columns:
            conn.execute("ALTER TABLE apps ADD COLUMN status_enabled INTEGER NOT NULL DEFAULT 1")
        if 'sort_order' not in app_columns:
            conn.execute("ALTER TABLE apps ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0")
        if 'group_id' not in app_columns:
            conn.execute("ALTER TABLE apps ADD COLUMN group_id INTEGER NULL")
        for column_sql in [
            "ALTER TABLE apps ADD COLUMN tile_bg_mode TEXT NOT NULL DEFAULT 'default'",
            "ALTER TABLE apps ADD COLUMN tile_bg_value TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE apps ADD COLUMN tile_bg_scale INTEGER NOT NULL DEFAULT 100",
            "ALTER TABLE apps ADD COLUMN tile_opacity REAL NOT NULL DEFAULT 0.90",
            "ALTER TABLE apps ADD COLUMN tile_blur REAL NOT NULL DEFAULT 6.0",
            "ALTER TABLE apps ADD COLUMN tile_icon_size INTEGER NOT NULL DEFAULT 48",
            "ALTER TABLE apps ADD COLUMN tile_title_size INTEGER NOT NULL DEFAULT 17",
            "ALTER TABLE apps ADD COLUMN tile_title_color TEXT NOT NULL DEFAULT '#ffffff'",
            "ALTER TABLE apps ADD COLUMN tile_description_color TEXT NOT NULL DEFAULT '#cbd5e1'",
            "ALTER TABLE apps ADD COLUMN tile_url_color TEXT NOT NULL DEFAULT '#94a3b8'",
            "ALTER TABLE apps ADD COLUMN tile_show_description INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE apps ADD COLUMN tile_show_url INTEGER NOT NULL DEFAULT 0",
        ]:
            column_name = column_sql.split('ADD COLUMN ', 1)[1].split()[0]
            if column_name not in app_columns:
                conn.execute(column_sql)
                app_columns.add(column_name)
                if column_name == 'tile_icon_size':
                    added_tile_icon_size = True
                if column_name == 'tile_title_size':
                    added_tile_title_size = True
        conn.execute("UPDATE apps SET open_mode='external' WHERE open_mode NOT IN ('external','embedded') OR open_mode IS NULL")
        conn.execute("UPDATE apps SET status_enabled=1 WHERE status_enabled IS NULL")
        conn.execute("UPDATE apps SET size='medium' WHERE size NOT IN ('mini','small','medium','wide','tall','large','xl','hero') OR size IS NULL")
        conn.execute("UPDATE apps SET tile_bg_mode='default' WHERE tile_bg_mode NOT IN ('default','color','image') OR tile_bg_mode IS NULL")
        conn.execute("UPDATE apps SET tile_bg_value='' WHERE tile_bg_value IS NULL")
        conn.execute("UPDATE apps SET tile_bg_scale=100 WHERE tile_bg_scale IS NULL OR tile_bg_scale < 50 OR tile_bg_scale > 200")
        conn.execute("UPDATE apps SET tile_opacity=0.90 WHERE tile_opacity IS NULL OR tile_opacity < 0.45 OR tile_opacity > 1.0")
        conn.execute("UPDATE apps SET tile_blur=6.0 WHERE tile_blur IS NULL OR tile_blur < 0 OR tile_blur > 20")
        conn.execute("UPDATE apps SET tile_icon_size=48 WHERE tile_icon_size IS NULL OR tile_icon_size < 24 OR tile_icon_size > 96")
        conn.execute("UPDATE apps SET tile_title_size=17 WHERE tile_title_size IS NULL OR tile_title_size < 12 OR tile_title_size > 28")
        for col, default in (("tile_title_color", "#ffffff"), ("tile_description_color", "#cbd5e1"), ("tile_url_color", "#94a3b8")):
            conn.execute(f"UPDATE apps SET {col}=? WHERE {col} IS NULL OR {col} NOT GLOB '#??????'", (default,))
        if added_tile_icon_size:
            conn.execute("UPDATE apps SET tile_icon_size = CASE size WHEN 'mini' THEN 36 WHEN 'small' THEN 40 WHEN 'large' THEN 60 WHEN 'xl' THEN 72 WHEN 'hero' THEN 72 ELSE 48 END")
        if added_tile_title_size:
            conn.execute("UPDATE apps SET tile_title_size = CASE size WHEN 'small' THEN 15 WHEN 'large' THEN 19 WHEN 'xl' THEN 21 WHEN 'hero' THEN 21 ELSE 17 END")
        if conn.execute("SELECT COUNT(*) FROM apps WHERE sort_order != 0").fetchone()[0] == 0:
            conn.execute("UPDATE apps SET sort_order = id - 1")

        conn.execute(
            """CREATE TABLE IF NOT EXISTS background_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            path TEXT NOT NULL DEFAULT '',
            opacity REAL NOT NULL DEFAULT 0.35,
            enabled INTEGER NOT NULL DEFAULT 1
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS emby_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            name TEXT NOT NULL DEFAULT 'Emby',
            url TEXT NOT NULL DEFAULT '',
            api_key TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS appearance_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            card_opacity REAL NOT NULL DEFAULT 0.90,
            card_blur REAL NOT NULL DEFAULT 6.0,
            background_blur REAL NOT NULL DEFAULT 2.0,
            background_dim REAL NOT NULL DEFAULT 0.55,
            status_checks_enabled INTEGER NOT NULL DEFAULT 1
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS dashboard_preferences (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            theme TEXT NOT NULL DEFAULT 'dark',
            fixed_category TEXT NOT NULL DEFAULT ''
            )"""
        )
        pref_columns = {row['name'] for row in conn.execute("PRAGMA table_info(dashboard_preferences)").fetchall()}
        if 'fixed_category' not in pref_columns:
            conn.execute("ALTER TABLE dashboard_preferences ADD COLUMN fixed_category TEXT NOT NULL DEFAULT ''")
        if conn.execute("SELECT 1 FROM dashboard_preferences WHERE id=1").fetchone() is None:
            conn.execute("INSERT INTO dashboard_preferences(id,theme,fixed_category) VALUES(1,'dark','')")
        conn.execute("UPDATE dashboard_preferences SET theme='dark' WHERE theme NOT IN ('dark','light') OR theme IS NULL")
        conn.execute("UPDATE dashboard_preferences SET fixed_category='' WHERE fixed_category IS NULL")
        appearance_columns = {row['name'] for row in conn.execute("PRAGMA table_info(appearance_settings)").fetchall()}
        if 'status_checks_enabled' not in appearance_columns:
            conn.execute("ALTER TABLE appearance_settings ADD COLUMN status_checks_enabled INTEGER NOT NULL DEFAULT 1")
        if conn.execute("SELECT 1 FROM appearance_settings WHERE id=1").fetchone() is None:
            conn.execute(
                "INSERT INTO appearance_settings(id,card_opacity,card_blur,background_blur,background_dim,status_checks_enabled) VALUES(1,0.90,6.0,2.0,0.55,1)"
            )
        conn.execute("UPDATE background_settings SET opacity=1 WHERE id=1")
        background_row = conn.execute("SELECT id FROM background_settings WHERE id=1").fetchone()
        if background_row is None and DEFAULT_BACKGROUND_SOURCE.exists():
            default_path = BACKGROUNDS_DIR / DEFAULT_BACKGROUND_NAME
            if not default_path.exists():
                default_path.write_bytes(DEFAULT_BACKGROUND_SOURCE.read_bytes())
            conn.execute(
                "INSERT INTO background_settings(id,path,opacity,enabled) VALUES(1,?,?,1)",
                (f"/backgrounds/{DEFAULT_BACKGROUND_NAME}", 1.0),
            )
        if conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0] == 0:
            conn.executemany(
                "INSERT INTO categories(name, icon, sort_order) VALUES (?, ?, ?)",
                [("Мои приложения", "🚀", 0), ("Инструменты", "🛠️", 1), ("Мониторинг", "📊", 2), ("Docker", "🐳", 3)],
            )
        if conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0] == 0:
            cat = {r["name"]: r["id"] for r in conn.execute("SELECT id,name FROM categories")}
            conn.executemany(
                """INSERT INTO apps
                (name,url,description,category_id,icon,favorite,size,status_enabled,sort_order) VALUES (?,?,?,?,?,?,?,?,?)""",
                [
                    ("Video Converter", "http://localhost:8000", "Перекодировка видео", cat["Мои приложения"], "🎬", 1, "medium", 1, 0),
                    ("GitHub", "https://github.com/", "Репозитории и код", cat["Инструменты"], "💻", 1, "medium", 1, 1),
                    ("Docker", "https://www.docker.com/", "Контейнеры и образы", cat["Docker"], "🐳", 1, "medium", 1, 2),
                ],
            )


def _record_server_metrics_sample():
    metrics = get_host_metrics()
    memory = metrics.get("memory") or {}
    swap = metrics.get("swap") or {}
    network = metrics.get("network") or {}
    sampled_at = int(time.time())
    with db() as conn:
        conn.execute(
            """INSERT INTO server_metrics_history
            (sampled_at,cpu_percent,memory_used_percent,memory_used_bytes,memory_total_bytes,
             swap_used_percent,rx_bytes_per_second,tx_bytes_per_second)
            VALUES (?,?,?,?,?,?,?,?)""",
            (
                sampled_at,
                float(metrics.get("cpu_percent") or 0),
                float(memory.get("used_percent") or 0),
                int(memory.get("used_bytes") or 0),
                int(memory.get("total_bytes") or 0),
                float(swap.get("used_percent") or 0),
                float(network.get("rx_bytes_per_second") or 0),
                float(network.get("tx_bytes_per_second") or 0),
            ),
        )
        conn.execute(
            "DELETE FROM server_metrics_history WHERE sampled_at < ?",
            (sampled_at - SERVER_HISTORY_RETENTION_SECONDS,),
        )


def _server_metrics_collector():
    while not _SERVER_HISTORY_STOP.is_set():
        try:
            _record_server_metrics_sample()
        except Exception:
            logger.exception("Could not persist server metrics history sample")
        if _SERVER_HISTORY_STOP.wait(SERVER_HISTORY_INTERVAL_SECONDS):
            break


@app.on_event("startup")
def startup():
    global _SERVER_HISTORY_THREAD
    init_db()
    _SERVER_HISTORY_STOP.clear()
    if _SERVER_HISTORY_THREAD is None or not _SERVER_HISTORY_THREAD.is_alive():
        _SERVER_HISTORY_THREAD = threading.Thread(
            target=_server_metrics_collector,
            name="server-metrics-history",
            daemon=True,
        )
        _SERVER_HISTORY_THREAD.start()


@app.on_event("shutdown")
def shutdown():
    _SERVER_HISTORY_STOP.set()
    if _SERVER_HISTORY_THREAD is not None:
        _SERVER_HISTORY_THREAD.join(timeout=2)


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(
        STATIC_DIR / "manifest.webmanifest",
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/sw.js")
def service_worker():
    return FileResponse(
        STATIC_DIR / "sw.js",
        media_type="application/javascript",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Service-Worker-Allowed": "/",
        },
    )


@app.get("/api/groups")
def list_groups(category_id: int | None = None):
    with db() as conn:
        if category_id is None:
            rows = conn.execute(
                "SELECT id,category_id,name,icon,sort_order FROM groups ORDER BY category_id,sort_order,id"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id,category_id,name,icon,sort_order FROM groups WHERE category_id=? ORDER BY sort_order,id",
                (category_id,),
            ).fetchall()
    return [dict(r) for r in rows]


class GroupItem(BaseModel):
    category_id: int
    name: str = Field(min_length=1, max_length=100)
    icon: str = Field(default="📂", max_length=500)


@app.post("/api/groups")
def create_group(item: GroupItem):
    with db() as conn:
        if not conn.execute("SELECT 1 FROM categories WHERE id=?", (item.category_id,)).fetchone():
            raise HTTPException(400, "Категория не найдена")
        next_order = conn.execute(
            "SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_order FROM groups WHERE category_id=?",
            (item.category_id,),
        ).fetchone()["next_order"]
        try:
            cur = conn.execute(
                "INSERT INTO groups(category_id,name,icon,sort_order) VALUES (?,?,?,?)",
                (item.category_id, item.name.strip(), item.icon.strip() or "📂", int(next_order)),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Такая группа уже существует в этой категории")
    return {"id": cur.lastrowid, **item.model_dump(), "sort_order": int(next_order)}


@app.put("/api/groups/{group_id}")
def update_group(group_id: int, item: GroupItem):
    with db() as conn:
        if not conn.execute("SELECT 1 FROM categories WHERE id=?", (item.category_id,)).fetchone():
            raise HTTPException(400, "Категория не найдена")
        row = conn.execute("SELECT sort_order FROM groups WHERE id=?", (group_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Группа не найдена")
        try:
            conn.execute(
                "UPDATE groups SET category_id=?,name=?,icon=? WHERE id=?",
                (item.category_id, item.name.strip(), item.icon.strip() or "📂", group_id),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Такая группа уже существует в этой категории")
    return {"id": group_id, **item.model_dump(), "sort_order": int(row["sort_order"])}


@app.delete("/api/groups/{group_id}")
def delete_group(group_id: int):
    with db() as conn:
        if not conn.execute("SELECT 1 FROM groups WHERE id=?", (group_id,)).fetchone():
            raise HTTPException(404, "Группа не найдена")
        conn.execute("UPDATE apps SET group_id=NULL WHERE group_id=?", (group_id,))
        conn.execute("DELETE FROM groups WHERE id=?", (group_id,))
    return {"ok": True}


class ReorderGroups(BaseModel):
    category_id: int
    ids: list[int] = Field(default_factory=list)


@app.post("/api/groups/reorder")
def reorder_groups(payload: ReorderGroups):
    incoming = [int(x) for x in payload.ids]
    with db() as conn:
        rows = conn.execute("SELECT id FROM groups WHERE category_id=? ORDER BY sort_order,id", (payload.category_id,)).fetchall()
        current_ids = [int(r["id"]) for r in rows]
        if len(incoming) != len(current_ids) or set(incoming) != set(current_ids):
            raise HTTPException(400, "Список групп для сортировки не совпадает с текущим списком")
        conn.executemany("UPDATE groups SET sort_order=? WHERE id=?", [(pos, gid) for pos, gid in enumerate(incoming)])
    return {"ok": True, "count": len(incoming)}


@app.get("/api/categories")
def categories():
    with db() as conn:
        rows = conn.execute(
            """SELECT c.id,c.name,c.icon,c.sort_order,COUNT(DISTINCT a.id) AS app_count,COUNT(DISTINCT g.id) AS group_count FROM categories c
            LEFT JOIN apps a ON a.category_id=c.id
            LEFT JOIN groups g ON g.category_id=c.id
            GROUP BY c.id ORDER BY c.sort_order,c.id"""
        ).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/categories")
def create_category(item: Category):
    try:
        with db() as conn:
            cur = conn.execute(
                "INSERT INTO categories(name,icon,sort_order) VALUES (?,?,?)", (item.name.strip(), item.icon.strip() or "📁", int(conn.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_order FROM categories").fetchone()["next_order"]))
            )
            return {"id": cur.lastrowid, **item.model_dump()}
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Такая категория уже существует")


@app.put("/api/categories/{category_id}")
def update_category(category_id: int, item: Category):
    try:
        with db() as conn:
            cur = conn.execute(
                "UPDATE categories SET name=?,icon=? WHERE id=?",
                (item.name.strip(), item.icon.strip() or "📁", category_id),
            )
            if not cur.rowcount:
                raise HTTPException(404, "Категория не найдена")
            return {"id": category_id, **item.model_dump()}
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Такая категория уже существует")


@app.delete("/api/categories/{category_id}")
def delete_category(category_id: int):
    with db() as conn:
        if conn.execute("SELECT COUNT(*) FROM apps WHERE category_id=?", (category_id,)).fetchone()[0]:
            raise HTTPException(409, "Нельзя удалить категорию, в которой есть приложения")
        if not conn.execute("DELETE FROM categories WHERE id=?", (category_id,)).rowcount:
            raise HTTPException(404, "Категория не найдена")
    return {"ok": True}


class ReorderCategories(BaseModel):
    ids: list[int] = Field(default_factory=list)


@app.post("/api/categories/reorder")
def reorder_categories(payload: ReorderCategories):
    incoming = [int(x) for x in payload.ids]
    with db() as conn:
        rows = conn.execute("SELECT id FROM categories ORDER BY sort_order,id").fetchall()
        current_ids = [int(r["id"]) for r in rows]
        if len(incoming) != len(current_ids) or set(incoming) != set(current_ids):
            raise HTTPException(400, "Список категорий для сортировки не совпадает с текущим списком")
        conn.executemany("UPDATE categories SET sort_order=? WHERE id=?", [(position, category_id) for position, category_id in enumerate(incoming)])
    return {"ok": True, "count": len(incoming)}



@app.get("/api/local-services/discover")
async def discover_local_services(network: str = ""):
    """Find common HTTP services across a private IPv4 network.

    This is a manual one-shot discovery. It scans the requested private network
    on a curated set of common web ports and does not save results automatically.
    """
    try:
        target_network = _normalise_discovery_network(network)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    hosts = [str(ip) for ip in target_network.hosts()]
    if not hosts:
        return {"network": str(target_network), "services": [], "count": 0, "hosts_scanned": 0, "ports_scanned": len(LOCAL_SERVICE_CANDIDATES)}

    semaphore = asyncio.Semaphore(180)
    started = time.perf_counter()
    async with httpx.AsyncClient(timeout=LOCAL_DISCOVERY_DEFAULT_TIMEOUT, verify=False) as client:
        tasks = [
            _probe_network_service(client, ip, port, schemes, icon, fallback_name, semaphore)
            for ip in hosts
            for port, schemes, icon, fallback_name in LOCAL_SERVICE_CANDIDATES
        ]
        results = await asyncio.gather(*tasks)
    services = [item for item in results if item]
    services.sort(key=lambda item: (ipaddress.ip_address(item["ip"]), item["port"], item["name"].lower()))
    return {
        "network": str(target_network),
        "services": services,
        "count": len(services),
        "hosts_scanned": len(hosts),
        "ports_scanned": len(LOCAL_SERVICE_CANDIDATES),
        "duration_ms": round((time.perf_counter() - started) * 1000),
    }


@app.get("/api/docker/containers")
async def docker_containers():
    """Return a safe summary of containers through the restricted in-process Docker client."""
    try:
        result = await list_containers()
        result["checked_at"] = datetime.now(timezone.utc).isoformat()
        return result
    except (httpx.HTTPError, ValueError, TypeError, OSError) as exc:
        raise HTTPException(503, "Docker Engine недоступен. Проверьте Docker socket и права доступа.") from exc


@app.post("/api/docker/containers/{container_id}/{action}")
async def docker_container_action(container_id: str, action: str):
    """Run only start, stop or restart; Dashboard containers are protected."""
    try:
        return await container_action(container_id, action)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, "Docker Engine отклонил действие") from exc
    except (httpx.HTTPError, OSError) as exc:
        raise HTTPException(503, "Не удалось выполнить действие через Docker Engine") from exc



# Docker Compose Manager: explicit allowlist of host Compose files.
COMPOSE_FILE = Path("/compose/docker-compose.yml")
COMPOSE_BACKUPS_DIR = Path("/compose/backups")
COMPOSE_MANAGED_DIR = Path("/opt/compose-projects")
COMPOSE_BINARY = Path("/host/usr/libexec/docker/cli-plugins/docker-compose")
DOCKER_BINARY = Path("/host/usr/bin/docker")
COMPOSE_MAX_BYTES = 256 * 1024
COMPOSE_BACKUP_RETENTION = 20
COMPOSE_LOCK = threading.Lock()
COMPOSE_JOBS = {}
COMPOSE_JOBS_LOCK = threading.Lock()
COMPOSE_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="compose")
COMPOSE_JOB_RETENTION_SECONDS = 3600
COMPOSE_BACKUP_RE = re.compile(r"^docker-compose-\d{8}-\d{6}-\d{6}\.yml$")
COMPOSE_PROJECTS = {
    "opt": {
        "name": "Dashboard",
        "host_file": "/opt/docker-compose.yml",
        "file": COMPOSE_FILE,
        "project_dir": Path("/opt"),
        "backup_dir": COMPOSE_BACKUPS_DIR,
    },
    "dock": {
        "name": "Dockhand",
        "host_file": "/opt/dock/docker-compose.yaml",
        "file": Path("/opt/dock/docker-compose.yaml"),
        "project_dir": Path("/opt/dock"),
        "backup_dir": COMPOSE_BACKUPS_DIR / "dock",
    },
}

# External projects are discovered from Docker Compose labels, but only when
# their host-side Compose file resolves inside an explicitly allowed root.
COMPOSE_DISCOVERY_ROOTS = tuple(
    Path(value.strip()).resolve()
    for value in os.getenv("COMPOSE_DISCOVERY_ROOTS", "/opt,/srv/compose").split(",")
    if value.strip()
)
COMPOSE_DISCOVERED_PROJECTS = {}


def _inside_compose_discovery_root(path: Path) -> bool:
    return any(path == root or root in path.parents for root in COMPOSE_DISCOVERY_ROOTS)


def _host_compose_path(container_path: str, mounts: list[dict]) -> Path | None:
    candidate = Path(container_path)
    if not candidate.is_absolute() or candidate.name not in {
        "compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml"
    }:
        return None

    # First translate paths that belong to a bind mount in a container (for
    # example Dockhand's /app/data/stacks/... path) to the real host source.
    matches = []
    for mount in mounts:
        destination = Path(str(mount.get("destination") or ""))
        source = Path(str(mount.get("source") or ""))
        if not destination.is_absolute() or not source.is_absolute():
            continue
        try:
            relative = candidate.relative_to(destination)
        except ValueError:
            continue
        matches.append((len(destination.parts), source / relative))

    host_path = max(matches, key=lambda item: item[0])[1] if matches else candidate
    if not host_path.is_absolute():
        return None
    # Resolve against the read-only host-root bind mount, not the container's
    # own filesystem namespace (the host source may not be mounted directly).
    host_view = Path("/host") / host_path.relative_to("/")
    try:
        resolved_view = host_view.resolve(strict=True)
        resolved_relative = resolved_view.relative_to(Path("/host"))
    except (OSError, ValueError):
        return None
    resolved_host_path = Path("/") / resolved_relative
    if not resolved_view.is_file() or not _inside_compose_discovery_root(resolved_host_path):
        return None
    return resolved_host_path


async def _discover_external_compose_projects(containers: list[dict]) -> dict:
    mount_results = await asyncio.gather(
        *(container_mounts(str(item.get("id") or "")) for item in containers),
        return_exceptions=True,
    )
    mounts_by_container = {
        str(item.get("id") or ""): result
        for item, result in zip(containers, mount_results)
        if isinstance(result, list)
    }
    mounts = [mount for result in mounts_by_container.values() for mount in result]
    dashboard = next(
        (item for item in containers if "my-dashboardkdv" in (item.get("names") or [])),
        None,
    )
    dashboard_mounts = mounts_by_container.get(str((dashboard or {}).get("id") or ""), [])
    discovered = {}
    for container in containers:
        project_id = str(container.get("compose_project") or "")
        if (
            not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", project_id)
            or project_id in COMPOSE_PROJECTS
        ):
            continue
        config_files = [
            item.strip()
            for item in str(container.get("compose_config_files") or "").split(",")
            if item.strip() and item.strip() != "-"
        ]
        # The editor and Compose runner currently support a single Compose file.
        if len(config_files) != 1:
            continue
        host_file = _host_compose_path(config_files[0], mounts)
        if host_file is None:
            continue

        # The host-root mount is read-only. A project is editable only when
        # Dashboard itself has a writable bind mount covering the host path.
        direct_file = Path(str(host_file))
        mounted_file = Path("/host") / host_file.relative_to("/")
        direct_mounts = []
        for mount in dashboard_mounts:
            destination = Path(str(mount.get("destination") or ""))
            try:
                host_file.relative_to(destination)
            except ValueError:
                continue
            direct_mounts.append((len(destination.parts), bool(mount.get("rw"))))
        writable_mount = max(direct_mounts, default=(0, False))[1]
        app_file = direct_file if direct_file.is_file() else mounted_file
        if not app_file.is_file():
            continue
        editable = app_file == direct_file and writable_mount
        # Projects stored as /opt/compose-projects/<id>/compose.yaml are
        # Dashboard-managed even when first encountered through Docker labels.
        # Keep all other discovered projects (including /opt/dash) protected.
        managed_root = COMPOSE_MANAGED_DIR.resolve()
        managed = (
            host_file.name == "compose.yaml"
            and host_file.parent == managed_root / project_id
        )
        discovered[project_id] = {
            "name": project_id,
            "host_file": str(host_file),
            "file": app_file,
            "project_dir": app_file.parent,
            "backup_dir": DATA_DIR / "compose-backups" / project_id,
            "managed": managed,
            "discovered": True,
            "editable": editable,
        }
    return discovered


class ComposeDocument(BaseModel):
    content: str = Field(min_length=1, max_length=COMPOSE_MAX_BYTES)
    project_id: str = Field(default="opt", pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")


class ComposeSaveDocument(ComposeDocument):
    expected_sha256: str = Field(min_length=64, max_length=64)


class ComposeAction(BaseModel):
    expected_sha256: str = Field(min_length=64, max_length=64)
    project_id: str = Field(default="opt", pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")


class ComposeCreateProject(BaseModel):
    project_id: str = Field(min_length=1, max_length=63, pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")


def _compose_project(project_id: str) -> dict:
    project = COMPOSE_PROJECTS.get(project_id) or COMPOSE_DISCOVERED_PROJECTS.get(project_id)
    if project:
        return project
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", project_id):
        raise HTTPException(404, "Compose-проект не найден")
    managed_root = COMPOSE_MANAGED_DIR
    project_dir = managed_root / project_id
    try:
        root_resolved = managed_root.resolve(strict=True)
        dir_resolved = project_dir.resolve(strict=True)
    except OSError as exc:
        raise HTTPException(404, "Compose-проект не найден") from exc
    if dir_resolved.parent != root_resolved or not dir_resolved.is_dir():
        raise HTTPException(404, "Compose-проект не найден")
    compose_file = dir_resolved / "compose.yaml"
    if compose_file.is_symlink() or not compose_file.is_file() or compose_file.resolve().parent != dir_resolved:
        raise HTTPException(404, "Compose-файл проекта не найден или выходит за пределы каталога")
    return {
        "name": project_id,
        "host_file": f"/opt/compose-projects/{project_id}/compose.yaml",
        "file": compose_file,
        "project_dir": dir_resolved,
        "backup_dir": COMPOSE_BACKUPS_DIR / project_id,
        "managed": True,
    }


def _compose_paths_ready(project: dict, *, require_write: bool = True) -> None:
    if require_write and (not COMPOSE_BINARY.is_file() or not os.access(COMPOSE_BINARY, os.X_OK)):
        raise HTTPException(503, "Docker Compose CLI хоста недоступен")
    compose_file = project["file"]
    project_dir = project["project_dir"]
    required_access = os.R_OK | (os.W_OK if require_write else 0)
    if not project_dir.is_dir() or not compose_file.is_file() or not os.access(compose_file, required_access):
        raise HTTPException(503, "Compose-файл проекта недоступен для требуемого доступа")
    if not require_write:
        return
    if project.get("discovered") and not project.get("editable"):
        raise HTTPException(403, "Этот Compose-проект доступен только для просмотра. Подключите его каталог в Dashboard с правом записи.")
    backup_dir = project["backup_dir"]
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(503, "Не удалось подготовить каталог резервных копий") from exc
    if not os.access(backup_dir, os.W_OK):
        raise HTTPException(503, "Каталог резервных копий не доступен для записи")


def _compose_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _compose_run(project: dict, arguments: list[str], *, input_text: str | None = None, timeout: int = 30) -> subprocess.CompletedProcess:
    project_dir = str(project["project_dir"])
    command = [str(COMPOSE_BINARY), "--project-directory", project_dir, "-f", *arguments]
    try:
        return subprocess.run(
            command,
            input=input_text,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
            cwd=project_dir,
            env={**os.environ, "DOCKER_CONFIG": "/root/.docker"},
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, "Команда Docker Compose превысила допустимое время выполнения") from exc
    except OSError as exc:
        raise HTTPException(503, f"Не удалось запустить Docker Compose: {exc}") from exc


def _compose_validate_text(project: dict, content: str) -> dict:
    result = _compose_run(project, ["-", "config", "--quiet"], input_text=content, timeout=30)
    if result.returncode:
        detail = (result.stderr or result.stdout or "Неизвестная ошибка проверки").strip()
        raise HTTPException(400, detail[-6000:])
    return {"ok": True, "message": "Конфигурация корректна"}


def _compose_current(project: dict) -> tuple[str, str]:
    try:
        content = project["file"].read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise HTTPException(500, f"Не удалось прочитать Compose-файл: {exc}") from exc
    return content, _compose_hash(content)


def _compose_create_backup(project: dict) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    filename = f"docker-compose-{stamp}.yml"
    destination = project["backup_dir"] / filename
    try:
        shutil.copy2(project["file"], destination)
        backups = sorted(
            (p for p in project["backup_dir"].iterdir() if p.is_file() and COMPOSE_BACKUP_RE.fullmatch(p.name)),
            key=lambda p: p.name,
            reverse=True,
        )
        for old in backups[COMPOSE_BACKUP_RETENTION:]:
            old.unlink(missing_ok=True)
    except OSError as exc:
        raise HTTPException(500, f"Не удалось создать резервную копию: {exc}") from exc
    return filename


def _compose_backup_list(project: dict) -> list[dict]:
    if not project["backup_dir"].is_dir():
        return []
    try:
        paths = sorted(
            (p for p in project["backup_dir"].iterdir() if p.is_file() and COMPOSE_BACKUP_RE.fullmatch(p.name)),
            key=lambda p: p.name,
            reverse=True,
        )
        return [{"filename": p.name, "size": p.stat().st_size, "created_at": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat()} for p in paths[:COMPOSE_BACKUP_RETENTION]]
    except OSError as exc:
        raise HTTPException(500, f"Не удалось прочитать список резервных копий: {exc}") from exc


@app.get("/api/compose/projects")
async def compose_projects():
    try:
        data = await list_containers()
    except Exception as exc:
        raise HTTPException(503, "Не удалось получить список Compose-проектов из Docker") from exc
    containers = data.get("containers", [])
    discovered = {}
    for container in containers:
        project_id = str(container.get("compose_project") or "")
        try:
            detected_project = _compose_project(project_id)
        except HTTPException:
            continue
        config_files = [item.strip() for item in str(container.get("compose_config_files") or "").split(",") if item.strip()]
        expected = detected_project["host_file"]
        if config_files and expected not in config_files:
            continue
        entry = discovered.setdefault(project_id, {"containers": 0, "running": 0, "services": set()})
        entry["containers"] += 1
        entry["running"] += int(container.get("state") == "running")
        if container.get("compose_service"):
            entry["services"].add(str(container["compose_service"]))

    external_projects = await _discover_external_compose_projects(containers)
    COMPOSE_DISCOVERED_PROJECTS.clear()
    COMPOSE_DISCOVERED_PROJECTS.update(external_projects)
    for container in containers:
        project_id = str(container.get("compose_project") or "")
        if project_id not in external_projects:
            continue
        entry = discovered.setdefault(project_id, {"containers": 0, "running": 0, "services": set()})
        entry["containers"] += 1
        entry["running"] += int(container.get("state") == "running")
        if container.get("compose_service"):
            entry["services"].add(str(container["compose_service"]))

    known = dict(COMPOSE_PROJECTS)
    known.update(external_projects)
    if COMPOSE_MANAGED_DIR.is_dir():
        for directory in COMPOSE_MANAGED_DIR.iterdir():
            if directory.is_dir() and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", directory.name):
                try:
                    known[directory.name] = _compose_project(directory.name)
                except HTTPException:
                    continue
    result = []
    for project_id, project in known.items():
        found = discovered.get(project_id, {"containers": 0, "running": 0, "services": set()})
        if not found["containers"] and not project.get("managed"):
            continue
        file_ok = project["file"].is_file() and os.access(project["file"], os.R_OK | os.W_OK)
        editable = bool(project.get("editable")) if project.get("discovered") else file_ok
        result.append({
            "id": project_id,
            "name": project.get("name", project_id),
            "file": project["host_file"],
            "containers": found["containers"],
            "running": found["running"],
            "services": sorted(found["services"]),
            "editable": editable,
            "managed": bool(project.get("managed")),
            "discovered": bool(project.get("discovered", False)),
        })
    return {"projects": result, "creation_enabled": COMPOSE_MANAGED_DIR.is_dir() and os.access(COMPOSE_MANAGED_DIR, os.W_OK)}


@app.post("/api/compose/projects")
async def compose_create_project(payload: ComposeCreateProject):
    project_id = payload.project_id
    if project_id in COMPOSE_PROJECTS or project_id in COMPOSE_DISCOVERED_PROJECTS:
        raise HTTPException(409, "Проект с таким именем уже зарезервирован")
    try:
        docker_data = await list_containers()
    except Exception as exc:
        raise HTTPException(503, "Не удалось проверить имя проекта в Docker") from exc
    if any(str(item.get("compose_project") or "") == project_id for item in docker_data.get("containers", [])):
        raise HTTPException(409, "Compose-проект с таким именем уже существует в Docker")
    if not COMPOSE_MANAGED_DIR.is_dir() or not os.access(COMPOSE_MANAGED_DIR, os.W_OK):
        raise HTTPException(503, "Каталог /opt/compose-projects не подключён для записи")
    project_dir = COMPOSE_MANAGED_DIR / project_id
    try:
        project_dir.mkdir(mode=0o750)
    except FileExistsError as exc:
        raise HTTPException(409, "Проект с таким именем уже существует") from exc
    except OSError as exc:
        raise HTTPException(500, f"Не удалось создать каталог проекта: {exc}") from exc
    compose_file = project_dir / "compose.yaml"
    initial_content = "services: {}\n"
    project = {
        "name": project_id,
        "host_file": f"/opt/compose-projects/{project_id}/compose.yaml",
        "file": compose_file,
        "project_dir": project_dir,
        "backup_dir": COMPOSE_BACKUPS_DIR / project_id,
        "managed": True,
    }
    try:
        _compose_validate_text(project, initial_content)
        compose_file.write_text(initial_content, encoding="utf-8")
    except Exception:
        shutil.rmtree(project_dir, ignore_errors=True)
        raise
    return {"ok": True, "project_id": project_id, "file": f"/opt/compose-projects/{project_id}/compose.yaml", "message": "Проект создан. Добавьте сервисы, проверьте YAML и сохраните файл."}


@app.delete("/api/compose/projects/{project_id}")
def compose_delete_project(project_id: str):
    project = _compose_project(project_id)
    if project_id in COMPOSE_PROJECTS or not project.get("managed"):
        raise HTTPException(403, "Системные Compose-проекты нельзя удалить")

    _compose_paths_ready(project)
    project_dir = project["project_dir"]
    try:
        managed_root = COMPOSE_MANAGED_DIR.resolve(strict=True)
        resolved_dir = project_dir.resolve(strict=True)
    except OSError as exc:
        raise HTTPException(404, "Каталог Compose-проекта не найден") from exc
    if resolved_dir.parent != managed_root or resolved_dir == managed_root:
        raise HTTPException(403, "Удаление за пределами каталога пользовательских проектов запрещено")

    with COMPOSE_LOCK:
        # Capture the exact image references before removing the project's containers.
        images_result = _compose_run(project, [str(project["file"]), "config", "--images"], timeout=30)
        if images_result.returncode:
            detail = (images_result.stderr or images_result.stdout or "Не удалось получить список образов").strip()
            raise HTTPException(400, detail[-4000:])
        images = list(dict.fromkeys(line.strip() for line in images_result.stdout.splitlines() if line.strip()))

        # Keep a final copy of the Compose file. Project backups are intentionally retained.
        backup = _compose_create_backup(project)
        down_result = _compose_run(project, [str(project["file"]), "down", "--remove-orphans"], timeout=180)
        output = (down_result.stdout + "\n" + down_result.stderr).strip()[-10000:]
        if down_result.returncode:
            raise HTTPException(502, f"Не удалось удалить контейнеры и сети проекта. Compose-файл сохранён. Резервная копия: {backup}\n{output}")

        images_removed = []
        images_kept = []
        docker_available = DOCKER_BINARY.is_file() and os.access(DOCKER_BINARY, os.X_OK)
        for image in images:
            if not docker_available:
                images_kept.append({"image": image, "reason": "Docker CLI хоста недоступен"})
                continue
            try:
                image_result = subprocess.run(
                    [str(DOCKER_BINARY), "image", "rm", image],
                    text=True,
                    capture_output=True,
                    timeout=30,
                    check=False,
                    cwd=str(project_dir),
                    env={**os.environ, "DOCKER_CONFIG": "/root/.docker"},
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                images_kept.append({"image": image, "reason": str(exc)[:500]})
                continue
            if image_result.returncode == 0:
                images_removed.append(image)
            else:
                reason = (image_result.stderr or image_result.stdout or "Docker не удалил образ").strip()
                images_kept.append({"image": image, "reason": reason[-1000:]})

        try:
            shutil.rmtree(resolved_dir)
        except OSError as exc:
            raise HTTPException(500, f"Контейнеры удалены, но каталог проекта удалить не удалось: {exc}") from exc

        return {
            "ok": True,
            "project_id": project_id,
            "backup": backup,
            "images_removed": images_removed,
            "images_kept": images_kept,
            "backups_path": str(project["backup_dir"]),
            "output": output,
            "message": "Compose-проект удалён. Контейнеры и сети удалены; volumes не затронуты.",
        }


@app.get("/api/compose/config")
def compose_get_config(project_id: str = "opt"):
    project = _compose_project(project_id)
    _compose_paths_ready(project, require_write=not project.get("discovered") or bool(project.get("editable")))
    content, digest = _compose_current(project)
    if len(content.encode("utf-8")) > COMPOSE_MAX_BYTES:
        raise HTTPException(413, "Compose-файл превышает лимит 256 КБ")
    return {
        "project_id": project_id,
        "content": content,
        "sha256": digest,
        "file": project["host_file"],
        "backups": _compose_backup_list(project),
        "editable": bool(project.get("editable", True)),
    }


@app.post("/api/compose/validate")
def compose_validate(payload: ComposeDocument):
    project = _compose_project(payload.project_id)
    _compose_paths_ready(project)
    return _compose_validate_text(project, payload.content)


@app.post("/api/compose/save")
def compose_save(payload: ComposeSaveDocument):
    project = _compose_project(payload.project_id)
    _compose_paths_ready(project)
    encoded = payload.content.encode("utf-8")
    if len(encoded) > COMPOSE_MAX_BYTES:
        raise HTTPException(413, "Compose-файл превышает лимит 256 КБ")
    with COMPOSE_LOCK:
        _, current_hash = _compose_current(project)
        if not secrets.compare_digest(current_hash, payload.expected_sha256):
            raise HTTPException(409, "Файл изменился на сервере. Перезагрузите его перед сохранением.")
        _compose_validate_text(project, payload.content)
        backup = _compose_create_backup(project)
        try:
            with project["file"].open("w", encoding="utf-8", newline="\n") as target:
                target.write(payload.content)
                target.flush()
                os.fsync(target.fileno())
        except OSError as exc:
            raise HTTPException(500, f"Не удалось сохранить Compose-файл: {exc}") from exc
        _, digest = _compose_current(project)
        return {"ok": True, "sha256": digest, "backup": backup, "message": "Файл сохранён. Контейнеры не перезапускались."}


def _compose_apply_worker(job_id: str, project: dict, expected_sha256: str) -> None:
    with COMPOSE_JOBS_LOCK:
        job = COMPOSE_JOBS.get(job_id)
        if not job:
            return
        job.update(status="running", message="Docker Compose выполняется. Загрузка образов и запуск сервисов могут занять время.", updated_epoch=time.time())

    try:
        with COMPOSE_LOCK:
            content, digest = _compose_current(project)
            if not secrets.compare_digest(digest, expected_sha256):
                raise HTTPException(409, "Файл изменился после запуска операции. Обновите редактор и повторите действие.")
            _compose_validate_text(project, content)
            backup = _compose_create_backup(project)
            with COMPOSE_JOBS_LOCK:
                job = COMPOSE_JOBS.get(job_id)
                if job:
                    job.update(backup=backup, message="Конфигурация проверена. Выполняется docker compose up -d…", updated_epoch=time.time())

            # Image pulls can legitimately take longer than an HTTP request.
            # The worker is independent from the browser connection.
            result = _compose_run(project, [str(project["file"]), "up", "-d"], timeout=3600)
            output = (result.stdout + "\n" + result.stderr).strip()[-10000:]
            if result.returncode:
                raise HTTPException(502, f"Применение Compose завершилось с ошибкой. Резервная копия: {backup}\n{output}")

        with COMPOSE_JOBS_LOCK:
            job = COMPOSE_JOBS.get(job_id)
            if job:
                job.update(status="completed", message="docker compose up -d выполнен успешно.", output=output, updated_epoch=time.time())
    except HTTPException as exc:
        with COMPOSE_JOBS_LOCK:
            job = COMPOSE_JOBS.get(job_id)
            if job:
                job.update(status="failed", message="Не удалось применить Compose.", error=str(exc.detail), updated_epoch=time.time())
    except Exception as exc:
        logger.exception("Background Docker Compose apply failed for project %s", project.get("name", "unknown"))
        with COMPOSE_JOBS_LOCK:
            job = COMPOSE_JOBS.get(job_id)
            if job:
                job.update(status="failed", message="Внутренняя ошибка при применении Compose.", error=str(exc)[:4000], updated_epoch=time.time())


@app.post("/api/compose/apply")
def compose_apply(payload: ComposeAction):
    project = _compose_project(payload.project_id)
    _compose_paths_ready(project)
    _, digest = _compose_current(project)
    if not secrets.compare_digest(digest, payload.expected_sha256):
        raise HTTPException(409, "Файл изменился после проверки. Обновите редактор и повторите действие.")

    now = time.time()
    with COMPOSE_JOBS_LOCK:
        # Reuse an active job for this project instead of starting a duplicate
        # Compose operation when the browser retries or reconnects.
        for existing_id, existing in COMPOSE_JOBS.items():
            if existing.get("project_id") == payload.project_id and existing.get("status") in {"queued", "running"}:
                return {"ok": True, "job_id": existing_id, "status": existing["status"], "message": existing.get("message", "Compose уже выполняется.")}

        expired = [
            job_id for job_id, job in COMPOSE_JOBS.items()
            if job.get("status") in {"completed", "failed"}
            and now - float(job.get("updated_epoch", now)) > COMPOSE_JOB_RETENTION_SECONDS
        ]
        for job_id in expired:
            COMPOSE_JOBS.pop(job_id, None)

        job_id = secrets.token_urlsafe(18)
        COMPOSE_JOBS[job_id] = {
            "job_id": job_id,
            "project_id": payload.project_id,
            "status": "queued",
            "message": "Операция поставлена в очередь.",
            "output": "",
            "error": "",
            "backup": "",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "updated_epoch": now,
        }
        try:
            COMPOSE_EXECUTOR.submit(_compose_apply_worker, job_id, project, payload.expected_sha256)
        except RuntimeError as exc:
            COMPOSE_JOBS[job_id].update(status="failed", message="Не удалось запустить фоновую задачу.", error=str(exc), updated_epoch=time.time())
            raise HTTPException(503, "Не удалось запустить фоновую задачу Docker Compose") from exc

    return {"ok": True, "job_id": job_id, "status": "queued", "message": "Compose запущен в фоне. Можно отслеживать его состояние."}


@app.get("/api/compose/jobs/{job_id}")
def compose_job_status(job_id: str):
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,64}", job_id):
        raise HTTPException(404, "Операция Compose не найдена")
    with COMPOSE_JOBS_LOCK:
        job = COMPOSE_JOBS.get(job_id)
        if not job:
            raise HTTPException(404, "Операция Compose не найдена или срок хранения её статуса истёк")
        return {
            "job_id": job["job_id"],
            "project_id": job["project_id"],
            "status": job["status"],
            "message": job.get("message", ""),
            "output": job.get("output", ""),
            "error": job.get("error", ""),
            "backup": job.get("backup", ""),
        }


@app.get("/api/compose/backups")
def compose_backups(project_id: str = "opt"):
    project = _compose_project(project_id)
    _compose_paths_ready(project)
    return {"backups": _compose_backup_list(project)}


@app.get("/api/compose/backups/{filename}")
def compose_download_backup(filename: str, project_id: str = "opt"):
    project = _compose_project(project_id)
    _compose_paths_ready(project)
    if not COMPOSE_BACKUP_RE.fullmatch(filename):
        raise HTTPException(400, "Недопустимое имя резервной копии")
    path = project["backup_dir"] / filename
    if not path.is_file():
        raise HTTPException(404, "Резервная копия не найдена")
    return FileResponse(path, media_type="text/yaml", filename=filename)


@app.get("/api/server/metrics")
async def server_metrics():
    """Read host metrics directly from the mounted Linux proc/sys filesystems."""
    try:
        return await asyncio.to_thread(get_host_metrics)
    except (OSError, ValueError, IndexError) as exc:
        raise HTTPException(503, "Не удалось прочитать системные метрики хоста. Проверьте mounts /host/proc и /host/sys.") from exc


@app.get("/api/server/history")
def server_metrics_history(period: Literal["1h", "24h", "7d"] = "1h"):
    """Return persisted CPU, memory and network samples for a supported time range."""
    period_seconds = {"1h": 3600, "24h": 86400, "7d": 7 * 86400}[period]
    cutoff = int(time.time()) - period_seconds
    with db() as conn:
        rows = conn.execute(
            """SELECT sampled_at,cpu_percent,memory_used_percent,memory_used_bytes,
                      memory_total_bytes,swap_used_percent,rx_bytes_per_second,tx_bytes_per_second
               FROM server_metrics_history
               WHERE sampled_at >= ?
               ORDER BY sampled_at""",
            (cutoff,),
        ).fetchall()
    return {
        "period": period,
        "sample_interval_seconds": SERVER_HISTORY_INTERVAL_SECONDS,
        "retention_days": 30,
        "points": [dict(row) for row in rows],
    }


@app.get("/api/apps")
def list_apps():
    with db() as conn:
        rows = conn.execute(
            """SELECT a.id,a.name,a.url,a.description,a.category_id,a.group_id,a.icon,a.favorite,a.open_mode,a.size,a.status_enabled,a.sort_order,
            a.tile_bg_mode,a.tile_bg_value,a.tile_bg_scale,a.tile_opacity,a.tile_blur,a.tile_icon_size,a.tile_title_size,
            a.tile_title_color,a.tile_description_color,a.tile_url_color,
            a.tile_show_description,a.tile_show_url,
            c.name AS category_name,c.icon AS category_icon,
            g.name AS group_name,g.icon AS group_icon FROM apps a JOIN categories c ON c.id=a.category_id
            LEFT JOIN groups g ON g.id=a.group_id
            ORDER BY a.sort_order,a.id"""
        ).fetchall()
    return [dict(r) | {"favorite": bool(r["favorite"])} for r in rows]


@app.post("/api/apps/reorder")
def reorder_apps(payload: ReorderApps):
    incoming = payload.ids
    with db() as conn:
        rows = conn.execute("SELECT id FROM apps ORDER BY sort_order,id").fetchall()
        current_ids = [int(r["id"]) for r in rows]
        if len(incoming) != len(current_ids) or set(incoming) != set(current_ids):
            raise HTTPException(400, "Список приложений для сортировки не совпадает с текущим списком")
        conn.executemany(
            "UPDATE apps SET sort_order=? WHERE id=?",
            [(position, app_id) for position, app_id in enumerate(incoming)],
        )
    return {"ok": True, "count": len(incoming)}


@app.post("/api/apps")
def create_app(item: AppItem):
    with db() as conn:
        if not conn.execute("SELECT id FROM categories WHERE id=?", (item.category_id,)).fetchone():
            raise HTTPException(400, "Категория не найдена")
        if item.group_id is not None and not conn.execute("SELECT 1 FROM groups WHERE id=? AND category_id=?", (item.group_id, item.category_id)).fetchone():
            raise HTTPException(400, "Группа не относится к выбранной категории")
        next_order = conn.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_order FROM apps").fetchone()["next_order"]
        cur = conn.execute(
            """INSERT INTO apps(name,url,description,category_id,group_id,icon,favorite,open_mode,size,status_enabled,sort_order,
            tile_bg_mode,tile_bg_value,tile_bg_scale,tile_opacity,tile_blur,tile_icon_size,tile_title_size,tile_title_color,tile_description_color,tile_url_color,tile_show_description,tile_show_url)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (item.name.strip(), item.url.strip(), item.description.strip(), item.category_id, item.group_id, item.icon.strip() or "🚀", int(item.favorite), item.open_mode,
             item.size, int(item.status_enabled), int(next_order), item.tile_bg_mode, item.tile_bg_value.strip(), item.tile_bg_scale, item.tile_opacity,
             item.tile_blur, item.tile_icon_size, item.tile_title_size, item.tile_title_color, item.tile_description_color, item.tile_url_color, int(item.tile_show_description), int(item.tile_show_url)),
        )
        return {"id": cur.lastrowid, **item.model_dump()}


@app.put("/api/apps/{app_id}")
def update_app(app_id: int, item: AppItem):
    with db() as conn:
        if not conn.execute("SELECT id FROM categories WHERE id=?", (item.category_id,)).fetchone():
            raise HTTPException(400, "Категория не найдена")
        if item.group_id is not None and not conn.execute("SELECT 1 FROM groups WHERE id=? AND category_id=?", (item.group_id, item.category_id)).fetchone():
            raise HTTPException(400, "Группа не относится к выбранной категории")
        cur = conn.execute(
            """UPDATE apps SET name=?,url=?,description=?,category_id=?,group_id=?,icon=?,favorite=?,open_mode=?,size=?,status_enabled=?,
            tile_bg_mode=?,tile_bg_value=?,tile_bg_scale=?,tile_opacity=?,tile_blur=?,tile_icon_size=?,tile_title_size=?,tile_title_color=?,tile_description_color=?,tile_url_color=?,tile_show_description=?,tile_show_url=?
            WHERE id=?""",
            (item.name.strip(), item.url.strip(), item.description.strip(), item.category_id, item.group_id, item.icon.strip() or "🚀", int(item.favorite), item.open_mode,
             item.size, int(item.status_enabled), item.tile_bg_mode, item.tile_bg_value.strip(), item.tile_bg_scale, item.tile_opacity, item.tile_blur,
             item.tile_icon_size, item.tile_title_size, item.tile_title_color, item.tile_description_color, item.tile_url_color, int(item.tile_show_description), int(item.tile_show_url), app_id),
        )
        if not cur.rowcount:
            raise HTTPException(404, "Приложение не найдено")
    return {"id": app_id, **item.model_dump()}


@app.post("/api/apps/{app_id}/duplicate")
def duplicate_app(app_id: int):
    with db() as conn:
        row = conn.execute(
            """SELECT name,url,description,category_id,group_id,icon,favorite,open_mode,size,status_enabled,
            tile_bg_mode,tile_bg_value,tile_bg_scale,tile_opacity,tile_blur,tile_icon_size,tile_title_size,tile_title_color,tile_description_color,tile_url_color,tile_show_description,tile_show_url
            FROM apps WHERE id=?""",
            (app_id,),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Приложение не найдено")
        next_order = conn.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_order FROM apps").fetchone()["next_order"]
        cur = conn.execute(
            """INSERT INTO apps(name,url,description,category_id,group_id,icon,favorite,open_mode,size,status_enabled,sort_order,
            tile_bg_mode,tile_bg_value,tile_bg_scale,tile_opacity,tile_blur,tile_icon_size,tile_title_size,tile_title_color,tile_description_color,tile_url_color,tile_show_description,tile_show_url)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (f"{row['name']} (копия)", row["url"], row["description"], row["category_id"], row["group_id"], row["icon"], row["favorite"], row["open_mode"], row["size"], row["status_enabled"], int(next_order),
             row["tile_bg_mode"], row["tile_bg_value"], row["tile_bg_scale"], row["tile_opacity"], row["tile_blur"], row["tile_icon_size"], row["tile_title_size"], row["tile_title_color"], row["tile_description_color"], row["tile_url_color"], row["tile_show_description"], row["tile_show_url"]),
        )
    return {"id": cur.lastrowid}


@app.post("/api/apps/import-selected")
def import_selected_apps(payload: SelectedAppsImport):
    """Add selected apps from a portable export without replacing dashboard data."""
    if not payload.apps:
        raise HTTPException(400, "В файле нет приложений для импорта")

    raw_payload = payload.model_dump() if hasattr(payload, "model_dump") else dict(payload)
    try:
        path_map = _restore_assets(raw_payload.get("assets", []))
        category_source_ids = {int(item.id) for item in payload.categories}
        for item in payload.apps:
            if int(item.category_id) not in category_source_ids:
                raise ValueError(f"Для приложения «{item.name}» в файле отсутствует категория")
        group_source_ids = {int(item.id) for item in payload.groups}
        for item in payload.groups:
            if int(item.category_id) not in category_source_ids:
                raise ValueError(f"Для группы «{item.name}» в файле отсутствует категория")
        for item in payload.apps:
            if item.group_id is not None and int(item.group_id) not in group_source_ids:
                raise ValueError(f"Для приложения «{item.name}» в файле отсутствует группа")

        added = 0
        skipped = 0
        categories_created = 0
        groups_created = 0
        with db() as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            category_map: dict[int, int] = {}
            for category in payload.categories:
                existing = conn.execute(
                    "SELECT id FROM categories WHERE lower(trim(name))=lower(trim(?)) LIMIT 1",
                    (category.name,),
                ).fetchone()
                if existing:
                    category_map[int(category.id)] = int(existing["id"])
                    continue
                next_order = conn.execute(
                    "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM categories"
                ).fetchone()[0]
                cur = conn.execute(
                    "INSERT INTO categories(name,icon,sort_order) VALUES (?,?,?)",
                    (category.name.strip(), path_map.get(category.icon.strip(), category.icon.strip()) or "📁", int(next_order)),
                )
                category_map[int(category.id)] = int(cur.lastrowid)
                categories_created += 1

            group_map: dict[int, int] = {}
            for group in payload.groups:
                target_category_id = category_map.get(int(group.category_id))
                if target_category_id is None:
                    raise ValueError(f"Категория для группы «{group.name}» не найдена")
                existing = conn.execute(
                    "SELECT id FROM groups WHERE category_id=? AND lower(trim(name))=lower(trim(?)) LIMIT 1",
                    (target_category_id, group.name),
                ).fetchone()
                if existing:
                    group_map[int(group.id)] = int(existing["id"])
                    continue
                next_order = conn.execute(
                    "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM groups WHERE category_id=?",
                    (target_category_id,),
                ).fetchone()[0]
                cur = conn.execute(
                    "INSERT INTO groups(category_id,name,icon,sort_order) VALUES (?,?,?,?)",
                    (target_category_id, group.name.strip(), path_map.get(group.icon.strip(), group.icon.strip()) or "📂", int(next_order)),
                )
                group_map[int(group.id)] = int(cur.lastrowid)
                groups_created += 1

            existing_rows = conn.execute("SELECT name,url FROM apps").fetchall()
            app_keys = {
                (str(row["name"] or "").strip().casefold(), str(row["url"] or "").strip().rstrip("/").casefold())
                for row in existing_rows
            }
            next_order = int(conn.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM apps").fetchone()[0])
            for item in sorted(payload.apps, key=lambda value: (int(value.sort_order), int(value.id))):
                key = (item.name.strip().casefold(), item.url.strip().rstrip("/").casefold())
                if key in app_keys:
                    skipped += 1
                    continue
                target_category_id = category_map.get(int(item.category_id))
                if target_category_id is None:
                    raise ValueError(f"Категория для приложения «{item.name}» не найдена")
                target_group_id = group_map.get(int(item.group_id)) if item.group_id is not None else None
                if item.group_id is not None and target_group_id is None:
                    raise ValueError(f"Группа для приложения «{item.name}» не найдена")
                if target_group_id is not None and not conn.execute(
                    "SELECT 1 FROM groups WHERE id=? AND category_id=?",
                    (target_group_id, target_category_id),
                ).fetchone():
                    raise ValueError(f"Группа приложения «{item.name}» относится к другой категории")

                conn.execute(
                    """INSERT INTO apps(name,url,description,category_id,group_id,icon,favorite,open_mode,size,status_enabled,sort_order,
                    tile_bg_mode,tile_bg_value,tile_bg_scale,tile_opacity,tile_blur,tile_icon_size,tile_title_size,tile_title_color,tile_description_color,tile_url_color,tile_show_description,tile_show_url)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        item.name.strip(), item.url.strip(), item.description.strip(), target_category_id, target_group_id,
                        path_map.get(item.icon.strip(), item.icon.strip()) or "🚀", int(item.favorite), item.open_mode,
                        item.size if item.size in APP_TILE_SIZES else "medium", int(item.status_enabled), next_order,
                        item.tile_bg_mode, path_map.get(item.tile_bg_value.strip(), item.tile_bg_value.strip()), item.tile_bg_scale,
                        item.tile_opacity, item.tile_blur, item.tile_icon_size, item.tile_title_size, item.tile_title_color,
                        item.tile_description_color, item.tile_url_color, int(item.tile_show_description), int(item.tile_show_url),
                    ),
                )
                next_order += 1
                added += 1
                app_keys.add(key)

        return {
            "ok": True,
            "added": added,
            "skipped": skipped,
            "categories_created": categories_created,
            "groups_created": groups_created,
        }
    except HTTPException:
        raise
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.delete("/api/apps/{app_id}")
def delete_app(app_id: int):
    with db() as conn:
        if not conn.execute("DELETE FROM apps WHERE id=?", (app_id,)).rowcount:
            raise HTTPException(404, "Приложение не найдено")
    return {"ok": True}


@app.post("/api/apps/bulk-update")
def bulk_update_apps(payload: BulkAppsUpdate):
    """Apply one supported change to up to 500 selected apps in one transaction."""
    if (payload.category_id is None) == (payload.size is None):
        raise HTTPException(400, "Укажи либо новую категорию, либо размер плитки")

    ids = list(dict.fromkeys(payload.ids))
    placeholders = ",".join("?" for _ in ids)
    with db() as conn:
        rows = conn.execute(f"SELECT id FROM apps WHERE id IN ({placeholders})", ids).fetchall()
        found = {int(row["id"]) for row in rows}
        if found != set(ids):
            raise HTTPException(404, "Одно или несколько выбранных приложений больше не существуют")

        if payload.category_id is not None:
            if not conn.execute("SELECT id FROM categories WHERE id=?", (payload.category_id,)).fetchone():
                raise HTTPException(400, "Категория не найдена")
            conn.execute(
                f"UPDATE apps SET group_id=CASE WHEN category_id=? THEN group_id ELSE NULL END, category_id=? WHERE id IN ({placeholders})",
                [payload.category_id, payload.category_id, *ids],
            )
            operation = "category"
        else:
            conn.execute(
                f"UPDATE apps SET size=? WHERE id IN ({placeholders})",
                [payload.size, *ids],
            )
            operation = "size"

    return {"ok": True, "count": len(ids), "operation": operation}


@app.post("/api/apps/bulk-delete")
def bulk_delete_apps(payload: BulkAppsDelete):
    """Delete selected apps atomically after the UI has confirmed the action."""
    ids = list(dict.fromkeys(payload.ids))
    placeholders = ",".join("?" for _ in ids)
    with db() as conn:
        rows = conn.execute(f"SELECT id FROM apps WHERE id IN ({placeholders})", ids).fetchall()
        found = {int(row["id"]) for row in rows}
        if found != set(ids):
            raise HTTPException(404, "Одно или несколько выбранных приложений больше не существуют")
        conn.execute(f"DELETE FROM apps WHERE id IN ({placeholders})", ids)
    return {"ok": True, "count": len(ids)}


# ---------------- Application status ----------------
def _status_is_allowed_host(hostname: str) -> bool:
    host = (hostname or "").strip().lower().rstrip(".")
    if not host or host in {"localhost", "localhost.localdomain"}:
        return False
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        addresses = {item[4][0] for item in infos}
        for raw in addresses:
            ip = ipaddress.ip_address(raw)
            if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
                return False
            # Block cloud metadata and other special link-local ranges, while allowing normal LAN services.
            if str(ip) in {"169.254.169.254", "100.100.100.200"}:
                return False
        return bool(addresses)
    except (socket.gaierror, ValueError):
        return False


def _check_app_status(app_item: dict) -> dict:
    app_id = int(app_item["id"])
    url = str(app_item.get("url") or "").strip()
    if not app_item.get("status_enabled", 1):
        return {"id": app_id, "state": "disabled", "online": None, "code": None, "latency_ms": None, "checked_at": None, "message": "Проверка выключена"}
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return {"id": app_id, "state": "unsupported", "online": None, "code": None, "latency_ms": None, "checked_at": None, "message": "Только HTTP/HTTPS"}
    if not _status_is_allowed_host(parsed.hostname):
        return {"id": app_id, "state": "unsupported", "online": None, "code": None, "latency_ms": None, "checked_at": None, "message": "Локальный/служебный адрес не проверяется"}
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "My-DashboardKDV/2.0",
            "Accept": "text/html,application/json,*/*;q=0.8",
            "Range": "bytes=0-0",
        },
        method="GET",
    )
    started = perf_counter()
    checked_at = datetime.now(timezone.utc).isoformat()
    try:
        with urllib.request.urlopen(req, timeout=4, allow_redirects=True) as resp:
            resp.read(1)
            elapsed = round((perf_counter() - started) * 1000)
            code = int(resp.status)
            state = "online" if code < 500 else "degraded"
            return {"id": app_id, "state": state, "online": True, "code": code, "latency_ms": elapsed, "checked_at": checked_at, "message": resp.reason or "OK"}
    except urllib.error.HTTPError as exc:
        elapsed = round((perf_counter() - started) * 1000)
        code = int(exc.code)
        state = "online" if code < 500 else "degraded"
        return {"id": app_id, "state": state, "online": True, "code": code, "latency_ms": elapsed, "checked_at": checked_at, "message": str(exc.reason or "HTTP error")}
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        elapsed = round((perf_counter() - started) * 1000)
        return {"id": app_id, "state": "offline", "online": False, "code": None, "latency_ms": elapsed, "checked_at": checked_at, "message": str(exc.reason if isinstance(exc, urllib.error.URLError) and getattr(exc, "reason", None) else exc)[:180]}
    except Exception as exc:
        elapsed = round((perf_counter() - started) * 1000)
        return {"id": app_id, "state": "offline", "online": False, "code": None, "latency_ms": elapsed, "checked_at": checked_at, "message": str(exc)[:180]}


@app.get("/api/apps/status")
def app_statuses():
    with db() as conn:
        appearance = conn.execute("SELECT status_checks_enabled FROM appearance_settings WHERE id=1").fetchone()
        if appearance is not None and not bool(appearance["status_checks_enabled"]):
            rows = conn.execute("SELECT id FROM apps ORDER BY sort_order,id").fetchall()
            return [{"id": int(row["id"]), "state": "disabled_global", "online": None, "code": None, "latency_ms": None, "checked_at": None, "message": "Проверка статусов отключена в настройках панели"} for row in rows]
        rows = conn.execute("SELECT id,url,status_enabled FROM apps ORDER BY sort_order,id").fetchall()
    result = []
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(rows)))) as pool:
        futures = [pool.submit(_check_app_status, dict(row)) for row in rows]
        for future in as_completed(futures):
            result.append(future.result())
    return sorted(result, key=lambda item: item["id"])


def _safe_extension(filename: str, content_type: str | None) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext in ALLOWED_ICON_EXTENSIONS:
        return ".jpg" if ext == ".jpeg" else ext
    return ALLOWED_ICON_MIME.get((content_type or "").split(";")[0].lower(), "")


def _save_icon_bytes(data: bytes, ext: str) -> str:
    if not data:
        raise HTTPException(400, "Файл иконки пустой")
    if len(data) > MAX_ICON_BYTES:
        raise HTTPException(413, "Иконка слишком большая. Максимум 5 МБ")
    if ext not in ALLOWED_ICON_EXTENSIONS:
        raise HTTPException(400, "Поддерживаются PNG, JPG, WEBP, GIF и ICO")
    name = f"{uuid.uuid4().hex}{ext}"
    path = ICONS_DIR / name
    path.write_bytes(data)
    return f"/icons/{name}"


def _safe_background_extension(filename: str, content_type: str | None) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext in ALLOWED_BACKGROUND_EXTENSIONS:
        return ".jpg" if ext == ".jpeg" else ext
    return ALLOWED_BACKGROUND_MIME.get((content_type or "").split(";")[0].lower(), "")


def _save_background_bytes(data: bytes, ext: str) -> str:
    if not data:
        raise HTTPException(400, "Фоновое изображение пустое")
    if len(data) > MAX_BACKGROUND_BYTES:
        raise HTTPException(413, "Фоновое изображение слишком большое. Максимум 8 МБ")
    if ext not in ALLOWED_BACKGROUND_EXTENSIONS:
        raise HTTPException(400, "Поддерживаются PNG, JPG, WEBP и GIF")
    name = f"{uuid.uuid4().hex}{ext}"
    path = BACKGROUNDS_DIR / name
    path.write_bytes(data)
    rel = f"/backgrounds/{name}"
    with db() as conn:
        conn.execute(
            """INSERT INTO background_settings(id,path,opacity,enabled) VALUES(1,?,1.0,1)
            ON CONFLICT(id) DO UPDATE SET path=excluded.path,enabled=1""",
            (rel,),
        )
    return rel


def _save_tile_background_bytes(data: bytes, ext: str) -> str:
    """Save an application-tile background separately from the global dashboard background."""
    if not data:
        raise HTTPException(400, "Фоновое изображение плитки пустое")
    if len(data) > MAX_BACKGROUND_BYTES:
        raise HTTPException(413, "Фоновое изображение плитки слишком большое. Максимум 8 МБ")
    if ext not in ALLOWED_BACKGROUND_EXTENSIONS:
        raise HTTPException(400, "Поддерживаются PNG, JPG, WEBP и GIF")
    name = f"{uuid.uuid4().hex}{ext}"
    path = TILE_BACKGROUNDS_DIR / name
    path.write_bytes(data)
    return f"/api/tile-background/{name}"


def _appearance_settings() -> dict:
    with db() as conn:
        row = conn.execute(
            "SELECT card_opacity,card_blur,background_blur,background_dim,status_checks_enabled FROM appearance_settings WHERE id=1"
        ).fetchone()
    if not row:
        return {"card_opacity": 0.90, "card_blur": 6.0, "background_blur": 2.0, "background_dim": 0.55, "status_checks_enabled": True}
    return {
        "card_opacity": max(0.45, min(1.0, float(row["card_opacity"] or 0.90))),
        "card_blur": max(0.0, min(20.0, float(row["card_blur"] or 6.0))),
        "background_blur": max(0.0, min(12.0, float(row["background_blur"] or 2.0))),
        "background_dim": max(0.0, min(0.85, float(row["background_dim"] or 0.55))),
        "status_checks_enabled": bool(row["status_checks_enabled"]),
    }


@app.get("/api/appearance")
def get_appearance():
    return _appearance_settings()


@app.put("/api/appearance")
def update_appearance(payload: dict):
    try:
        card_opacity = float(payload.get("card_opacity", 0.90))
        card_blur = float(payload.get("card_blur", 6.0))
        background_blur = float(payload.get("background_blur", 2.0))
        background_dim = float(payload.get("background_dim", 0.55))
        status_checks_enabled = bool(payload.get("status_checks_enabled", True))
    except (TypeError, ValueError):
        raise HTTPException(400, "Некорректные значения внешнего вида")
    if not 0.45 <= card_opacity <= 1.0:
        raise HTTPException(400, "Прозрачность плиток должна быть от 45 до 100%")
    if not 0 <= card_blur <= 20:
        raise HTTPException(400, "Размытие плиток должно быть от 0 до 20 px")
    if not 0 <= background_blur <= 12:
        raise HTTPException(400, "Размытие фона должно быть от 0 до 12 px")
    if not 0 <= background_dim <= 0.85:
        raise HTTPException(400, "Затемнение фона должно быть от 0 до 85%")
    with db() as conn:
        conn.execute(
            """INSERT INTO appearance_settings(id,card_opacity,card_blur,background_blur,background_dim,status_checks_enabled) VALUES(1,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET card_opacity=excluded.card_opacity,card_blur=excluded.card_blur,background_blur=excluded.background_blur,background_dim=excluded.background_dim,status_checks_enabled=excluded.status_checks_enabled""",
            (card_opacity, card_blur, background_blur, background_dim, int(status_checks_enabled)),
        )
    return _appearance_settings()


def _background_settings() -> dict:
    with db() as conn:
        row = conn.execute("SELECT path,opacity,enabled FROM background_settings WHERE id=1").fetchone()
    if not row:
        return {"enabled": False, "url": "", "opacity": 1.0}
    return {
        "enabled": bool(row["enabled"] and row["path"]),
        "url": row["path"],
        "opacity": 1.0,
    }


def _background_file_for_export() -> Path | None:
    with db() as conn:
        row = conn.execute("SELECT path FROM background_settings WHERE id=1").fetchone()
    if not row or not row["path"]:
        return None
    value = str(row["path"])
    if not value.startswith("/backgrounds/"):
        return None
    name = Path(value.removeprefix("/backgrounds/")).name
    if not name:
        return None
    path = BACKGROUNDS_DIR / name
    return path if path.exists() and path.is_file() else None


def _host_is_public(host: str) -> bool:
    host = host.strip().lower().rstrip(".")
    if not host or host in {"localhost", "localhost.localdomain"}:
        return False
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        addresses = {item[4][0] for item in infos}
        if not addresses:
            return False
        for raw in addresses:
            ip = ipaddress.ip_address(raw)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
                return False
        return True
    except (socket.gaierror, ValueError):
        return False


def _download_image(url: str) -> tuple[bytes, str]:
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise HTTPException(400, "Разрешены только HTTP и HTTPS ссылки")
    if len(url) > 2048:
        raise HTTPException(400, "Ссылка слишком длинная")
    if not _host_is_public(parsed.hostname):
        raise HTTPException(400, "Ссылка ведёт на локальный или недоступный адрес")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "My-DashboardKDV/4.2", "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            content_type = resp.headers.get("Content-Type", "").split(";")[0].lower()
            if content_type.startswith("text/") or content_type in {"application/json", "application/javascript"}:
                raise HTTPException(400, "Ссылка не ведёт на изображение")
            data = resp.read(MAX_ICON_BYTES + 1)
            if len(data) > MAX_ICON_BYTES:
                raise HTTPException(413, "Иконка слишком большая. Максимум 5 МБ")
            ext = _safe_extension(urllib.parse.urlparse(resp.geturl()).path, content_type)
            if not ext:
                raise HTTPException(400, "Не удалось определить формат изображения")
            return data, ext
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"Не удалось скачать иконку: {exc}")


@app.post("/api/icons/upload")
async def upload_icon(file: UploadFile = File(...)):
    ext = _safe_extension(file.filename or "", file.content_type or "")
    if not ext:
        raise HTTPException(400, "Поддерживаются PNG, JPG, WEBP, GIF и ICO")
    data = await file.read(MAX_ICON_BYTES + 1)
    return {"icon": _save_icon_bytes(data, ext)}


@app.post("/api/icons/from-url")
def icon_from_url(payload: dict):
    url = str(payload.get("url", "")).strip()
    if not url:
        raise HTTPException(400, "Укажите URL изображения")
    data, ext = _download_image(url)
    return {"icon": _save_icon_bytes(data, ext)}


@app.get("/api/tile-background/{filename}")
def serve_tile_background(filename: str):
    # Serve tile backgrounds through an explicit API route as well as the
    # static mount. This keeps existing stored paths compatible while avoiding
    # browser/cache routing surprises after a Dashboard refresh.
    safe_name = Path(filename).name
    path = TILE_BACKGROUNDS_DIR / safe_name
    if not path.is_file():
        raise HTTPException(404, "Фон плитки не найден")
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=mime, headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.post("/api/tile-background/upload")
async def upload_tile_background(file: UploadFile = File(...)):
    """Save a tile-specific background in the persistent backgrounds directory."""
    ext = _safe_background_extension(file.filename or "", file.content_type or "")
    if not ext:
        raise HTTPException(400, "Поддерживаются PNG, JPG, WEBP и GIF")
    data = await file.read(MAX_BACKGROUND_BYTES + 1)
    return {"url": _save_tile_background_bytes(data, ext)}


@app.post("/api/tile-background/from-url")
def tile_background_from_url(payload: dict):
    """Download a tile-specific background and save it persistently."""
    url = str(payload.get("url", "")).strip()
    if not url:
        raise HTTPException(400, "Укажите URL изображения")
    if url.startswith(("/backgrounds/", "/tile-backgrounds/")):
        return {"url": url}
    data, ext = _download_background(url)
    return {"url": _save_tile_background_bytes(data, ext)}


class FaviconParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.icons: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "link":
            return
        attrs_dict = {k.lower(): (v or "") for k, v in attrs}
        rel = attrs_dict.get("rel", "").lower().split()
        href = attrs_dict.get("href", "").strip()
        if href and ("icon" in rel or "shortcut" in rel):
            self.icons.append(href)


def _favicon_candidates(site_url: str) -> list[str]:
    parsed = urllib.parse.urlparse(site_url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise HTTPException(400, "URL приложения должен начинаться с http:// или https://")
    if not _host_is_public(parsed.hostname):
        raise HTTPException(400, "URL ведёт на локальный или недоступный адрес")
    origin = f"{parsed.scheme}://{parsed.netloc}"
    candidates = [urllib.parse.urljoin(origin + "/", "favicon.ico")]
    try:
        req = urllib.request.Request(site_url, headers={"User-Agent": "My-DashboardKDV/4.2", "Accept": "text/html,*/*;q=0.8"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status < 400 and "text/html" in (resp.headers.get("Content-Type", "") or ""):
                body = resp.read(512 * 1024).decode("utf-8", errors="ignore")
                parser = FaviconParser()
                parser.feed(body)
                for href in parser.icons[:10]:
                    candidates.append(urllib.parse.urljoin(site_url, href))
    except Exception:
        pass
    seen = set()
    return [x for x in candidates if not (x in seen or seen.add(x))]


@app.post("/api/icons/favicon")
def favicon_from_site(payload: dict):
    site_url = str(payload.get("url", "")).strip()
    for candidate in _favicon_candidates(site_url):
        try:
            data, ext = _download_image(candidate)
            return {"icon": _save_icon_bytes(data, ext), "source": candidate}
        except HTTPException:
            continue
    raise HTTPException(400, "Не удалось найти favicon этого сайта")


# ---------------- Background image ----------------
@app.get("/api/background")
def get_background():
    return _background_settings()


@app.post("/api/background/upload")
async def upload_background(file: UploadFile = File(...)):
    ext = _safe_background_extension(file.filename or "", file.content_type or "")
    if not ext:
        raise HTTPException(400, "Поддерживаются PNG, JPG, WEBP и GIF")
    data = await file.read(MAX_BACKGROUND_BYTES + 1)
    return {"url": _save_background_bytes(data, ext)}


def _download_background(url: str) -> tuple[bytes, str]:
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise HTTPException(400, "Разрешены только HTTP и HTTPS ссылки")
    if len(url) > 2048:
        raise HTTPException(400, "Ссылка слишком длинная")
    if not _host_is_public(parsed.hostname):
        raise HTTPException(400, "Ссылка ведёт на локальный или недоступный адрес")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "My-DashboardKDV/4.4", "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            content_type = resp.headers.get("Content-Type", "").split(";")[0].lower()
            if content_type.startswith("text/") or content_type in {"application/json", "application/javascript"}:
                raise HTTPException(400, "Ссылка не ведёт на изображение")
            data = resp.read(MAX_BACKGROUND_BYTES + 1)
            if len(data) > MAX_BACKGROUND_BYTES:
                raise HTTPException(413, "Фоновое изображение слишком большое. Максимум 8 МБ")
            ext = _safe_background_extension(urllib.parse.urlparse(resp.geturl()).path, content_type)
            if not ext:
                raise HTTPException(400, "Не удалось определить формат изображения")
            return data, ext
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"Не удалось скачать фоновое изображение: {exc}")


@app.post("/api/background/from-url")
def background_from_url(payload: dict):
    url = str(payload.get("url", "")).strip()
    if not url:
        raise HTTPException(400, "Укажите URL изображения")
    data, ext = _download_background(url)
    return {"url": _save_background_bytes(data, ext)}


@app.put("/api/background")
def update_background(payload: dict):
    opacity = 1.0
    enabled = bool(payload.get("enabled", True))
    with db() as conn:
        conn.execute(
            """INSERT INTO background_settings(id,path,opacity,enabled) VALUES(1,COALESCE((SELECT path FROM background_settings WHERE id=1),?),?,?)
            ON CONFLICT(id) DO UPDATE SET opacity=excluded.opacity,enabled=excluded.enabled""",
            (str(payload.get("url", "")).strip(), opacity, int(enabled)),
        )
    return _background_settings()


@app.delete("/api/background")
def delete_background():
    old = _background_settings()
    with db() as conn:
        conn.execute("UPDATE background_settings SET path='',enabled=0 WHERE id=1")
    if old.get("url", "").startswith("/backgrounds/"):
        old_name = Path(old["url"].removeprefix("/backgrounds/")).name
        old_path = BACKGROUNDS_DIR / old_name
        if old_path.exists() and old_path.is_file():
            try:
                old_path.unlink()
            except OSError:
                pass
    return _background_settings()


# ---------------- Emby integration ----------------
def _normalise_emby_url(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(400, "URL Emby должен начинаться с http:// или https://")
    if parsed.query or parsed.fragment:
        raise HTTPException(400, "URL Emby не должен содержать query-параметры или fragment")
    path = parsed.path.rstrip("/")
    if path.lower().endswith("/emby"):
        path = path[:-5]
    return f"{parsed.scheme}://{parsed.netloc}{path}".rstrip("/")


def _emby_api_base(base_url: str) -> str:
    base = _normalise_emby_url(base_url)
    return (base + "/emby") if base else ""


def _emby_request(base_url: str, api_key: str, path: str):
    target = _emby_api_base(base_url) + path
    req = urllib.request.Request(
        target,
        headers={
            "Accept": "application/json",
            "X-Emby-Token": api_key,
            "User-Agent": "My-DashboardKDV/4.4",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = resp.read(2 * 1024 * 1024)
            return resp.status, json.loads(payload.decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(1000).decode("utf-8", errors="replace")
        except Exception:
            pass
        raise RuntimeError(f"HTTP {exc.code}" + (f": {detail[:200]}" if detail else "")) from exc
    except Exception as exc:
        raise RuntimeError(str(exc)) from exc


def _emby_transcoding_active(session: dict) -> bool:
    info = session.get("TranscodingInfo")
    if isinstance(info, list):
        return any(bool(x) for x in info)
    return bool(info)


def _emby_status_from_session(session: dict) -> dict:
    item = session.get("NowPlayingItem") or {}
    play_state = session.get("PlayState") or {}
    runtime = item.get("RunTimeTicks") or 0
    position = play_state.get("PositionTicks") or 0
    percent = round((position / runtime) * 100, 1) if runtime else 0
    return {
        "user": session.get("UserName") or "—",
        "device": session.get("DeviceName") or session.get("Client") or "—",
        "client": session.get("Client") or "—",
        "title": item.get("Name") or "",
        "series": item.get("SeriesName") or "",
        "paused": bool(play_state.get("IsPaused")),
        "percent": max(0, min(100, percent)),
        "play_method": play_state.get("PlayMethod") or "",
        "transcoding": _emby_transcoding_active(session),
    }


@app.get("/api/emby/config")
def get_emby_config():
    with db() as conn:
        row = conn.execute("SELECT name,url,enabled FROM emby_settings WHERE id=1").fetchone()
    if not row:
        return {"configured": False, "name": "Emby", "url": "", "enabled": True}
    return {
        "configured": bool(row["url"]),
        "name": row["name"],
        "url": row["url"],
        "enabled": bool(row["enabled"]),
    }


@app.put("/api/emby/config")
def save_emby_config(config: EmbyConfig):
    url = _normalise_emby_url(config.url)
    name = config.name.strip() or "Emby"
    with db() as conn:
        current = conn.execute("SELECT api_key FROM emby_settings WHERE id=1").fetchone()
        api_key = config.api_key.strip() if config.api_key.strip() else (current["api_key"] if current else "")
        conn.execute(
            """INSERT INTO emby_settings(id,name,url,api_key,enabled) VALUES(1,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET name=excluded.name,url=excluded.url,api_key=excluded.api_key,enabled=excluded.enabled""",
            (name, url, api_key, int(config.enabled)),
        )
    return {"ok": True, "configured": bool(url), "name": name, "url": url, "enabled": bool(config.enabled)}


@app.get("/api/emby/status")
def emby_status():
    with db() as conn:
        row = conn.execute("SELECT name,url,api_key,enabled FROM emby_settings WHERE id=1").fetchone()
    if not row or not row["enabled"] or not row["url"]:
        return {"configured": False, "enabled": bool(row["enabled"]) if row else True}
    api_key = row["api_key"]
    if not api_key:
        return {"configured": True, "enabled": True, "online": False, "name": row["name"], "error": "Не указан API ключ Emby"}
    started = perf_counter()
    checked_at = datetime.now(timezone.utc).isoformat()
    try:
        _, info = _emby_request(row["url"], api_key, "/System/Info")
        _, sessions = _emby_request(row["url"], api_key, "/Sessions")
        sessions = sessions if isinstance(sessions, list) else []
        playing = [s for s in sessions if s.get("NowPlayingItem")]
        transcode_count = sum(1 for s in playing if _emby_transcoding_active(s))
        users = len({s.get("UserName") for s in sessions if s.get("UserName")})
        latency_ms = round((perf_counter() - started) * 1000)
        return {
            "configured": True,
            "enabled": True,
            "online": True,
            "name": row["name"],
            "server_name": info.get("ServerName") or row["name"],
            "version": info.get("Version") or "—",
            "server_id": info.get("Id") or "",
            "sessions": len(sessions),
            "playing": len(playing),
            "transcoding": transcode_count,
            "users": users,
            "latency_ms": latency_ms,
            "checked_at": checked_at,
            "players": [_emby_status_from_session(s) for s in playing[:12]],
        }
    except Exception as exc:
        latency_ms = round((perf_counter() - started) * 1000)
        return {
            "configured": True,
            "enabled": True,
            "online": False,
            "name": row["name"],
            "latency_ms": latency_ms,
            "checked_at": checked_at,
            "error": str(exc)[:300],
        }


@app.post("/api/emby/test")
def test_emby_connection(payload: dict):
    url = _normalise_emby_url(str(payload.get("url", "")).strip())
    api_key = str(payload.get("api_key", "")).strip()
    if not url:
        raise HTTPException(400, "Укажите URL Emby")
    if not api_key:
        with db() as conn:
            row = conn.execute("SELECT api_key FROM emby_settings WHERE id=1").fetchone()
        api_key = row["api_key"] if row else ""
    if not api_key:
        raise HTTPException(400, "Укажите API ключ Emby")
    started = perf_counter()
    try:
        _, info = _emby_request(url, api_key, "/System/Info")
        return {
            "online": True,
            "server_name": info.get("ServerName") or "Emby",
            "version": info.get("Version") or "—",
            "latency_ms": round((perf_counter() - started) * 1000),
        }
    except Exception as exc:
        return {
            "online": False,
            "error": str(exc)[:300],
            "latency_ms": round((perf_counter() - started) * 1000),
        }


@app.get("/api/preferences")
def get_preferences():
    with db() as conn:
        row = conn.execute("SELECT theme, fixed_category FROM dashboard_preferences WHERE id=1").fetchone()
    return {
        "theme": row["theme"] if row else "dark",
        "fixed_category": row["fixed_category"] if row and row["fixed_category"] else "",
    }


@app.put("/api/preferences")
def update_preferences(payload: dict):
    with db() as conn:
        current = conn.execute("SELECT theme, fixed_category FROM dashboard_preferences WHERE id=1").fetchone()
        current_theme = current["theme"] if current else "dark"
        current_fixed = current["fixed_category"] if current else ""
        theme = "light" if str(payload.get("theme", current_theme)).lower() == "light" else "dark"
        fixed_category = str(payload.get("fixed_category", current_fixed) or "").strip()
        if fixed_category in ("all", "favorites", ""):
            pass
        elif re.fullmatch(r"\d+", fixed_category):
            if not conn.execute("SELECT 1 FROM categories WHERE id=?", (int(fixed_category),)).fetchone():
                raise HTTPException(400, "Указанная группа не найдена")
        else:
            raise HTTPException(400, "Некорректная фиксированная группа")
        conn.execute(
            "INSERT INTO dashboard_preferences(id,theme,fixed_category) VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET theme=excluded.theme,fixed_category=excluded.fixed_category",
            (theme, fixed_category),
        )
    return {"theme": theme, "fixed_category": fixed_category}


def _read_local_asset(path_value: str) -> tuple[str, Path] | None:
    value = str(path_value or "").strip()
    if value.startswith("/icons/"):
        name = Path(value.removeprefix("/icons/")).name
        path = ICONS_DIR / name
        kind = "icon"
    elif value.startswith("/backgrounds/"):
        name = Path(value.removeprefix("/backgrounds/")).name
        path = BACKGROUNDS_DIR / name
        kind = "background"
    elif value.startswith("/api/tile-background/"):
        name = Path(value.removeprefix("/api/tile-background/")).name
        path = TILE_BACKGROUNDS_DIR / name
        kind = "tile-background"
    elif value.startswith("/tile-backgrounds/"):
        name = Path(value.removeprefix("/tile-backgrounds/")).name
        path = TILE_BACKGROUNDS_DIR / name
        kind = "tile-background"
    else:
        return None
    if not name or not path.exists() or not path.is_file():
        return None
    return kind, path


def _asset_entry(path_value: str) -> dict | None:
    item = _read_local_asset(path_value)
    if not item:
        return None
    kind, path = item
    size_limit = MAX_ICON_BYTES if kind == "icon" else MAX_BACKGROUND_BYTES
    data = path.read_bytes()
    if len(data) > size_limit:
        return None
    mime = mimetypes.guess_type(path.name)[0] or ("image/x-icon" if path.suffix.lower() == ".ico" else "application/octet-stream")
    return {
        "path": path_value,
        "kind": kind,
        "name": path.name,
        "mime": mime,
        "data": "data:%s;base64,%s" % (mime, base64.b64encode(data).decode("ascii")),
    }


def _restore_assets(assets: list[dict]) -> dict[str, str]:
    path_map: dict[str, str] = {}
    total = 0
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        old_path = str(asset.get("path") or "").strip()
        kind = str(asset.get("kind") or "")
        data_url = str(asset.get("data") or "")
        if kind not in {"icon", "background", "tile-background"} or not old_path or not data_url.startswith("data:") or ";base64," not in data_url:
            continue
        try:
            header, encoded = data_url.split(",", 1)
            mime = header[5:].split(";", 1)[0].lower()
            raw = base64.b64decode(encoded, validate=True)
        except Exception:
            continue
        limit = MAX_ICON_BYTES if kind == "icon" else MAX_BACKGROUND_BYTES
        total += len(raw)
        if len(raw) > limit or total > 100 * 1024 * 1024:
            raise ValueError("Суммарный объём изображений в импорте не должен превышать 100 МБ")
        name = Path(str(asset.get("name") or "")).name
        if not name:
            continue
        ext = Path(name).suffix.lower()
        allowed = ALLOWED_ICON_EXTENSIONS if kind == "icon" else ALLOWED_BACKGROUND_EXTENSIONS
        if ext not in allowed:
            ext = _safe_background_extension(name, mime) if kind != "icon" else _safe_extension(name, mime)
        if not ext or ext not in allowed:
            continue
        safe_name = f"{uuid.uuid4().hex}{ext}"
        if kind == "icon":
            target = ICONS_DIR / safe_name
            new_path = f"/icons/{safe_name}"
        elif kind == "background":
            target = BACKGROUNDS_DIR / safe_name
            new_path = f"/backgrounds/{safe_name}"
        else:
            target = TILE_BACKGROUNDS_DIR / safe_name
            new_path = f"/api/tile-background/{safe_name}"
        target.write_bytes(raw)
        path_map[old_path] = new_path
    return path_map


@app.get("/api/settings/export")
def export_settings(theme: str = "dark"):
    from datetime import datetime, timezone
    import base64

    with db() as conn:
        categories = [dict(r) for r in conn.execute("SELECT id,name,icon,sort_order FROM categories ORDER BY sort_order,id").fetchall()]
        groups = [dict(r) for r in conn.execute("SELECT id,category_id,name,icon,sort_order FROM groups ORDER BY category_id,sort_order,id").fetchall()]
        apps = [dict(r) for r in conn.execute("""SELECT id,name,url,description,category_id,group_id,icon,favorite,open_mode,size,status_enabled,sort_order,
        tile_bg_mode,tile_bg_value,tile_bg_scale,tile_opacity,tile_blur,tile_icon_size,tile_title_size,tile_title_color,tile_description_color,tile_url_color,tile_show_description,tile_show_url
        FROM apps ORDER BY sort_order,id""").fetchall()]
    for item in apps:
        item["favorite"] = bool(item["favorite"])

    background = _background_settings()
    background_export = {"enabled": background.get("enabled", False), "url": "", "opacity": 1.0}
    assets: dict[str, dict] = {}

    def add_asset(value: str):
        entry = _asset_entry(value)
        if entry:
            assets.setdefault(entry["path"], entry)

    for item in categories:
        add_asset(str(item.get("icon") or ""))
    for item in apps:
        add_asset(str(item.get("icon") or ""))
        add_asset(str(item.get("tile_bg_value") or ""))

    bg_path = str(background.get("url") or "")
    add_asset(bg_path)
    bg_entry = assets.get(bg_path)
    if background.get("enabled") and bg_entry:
        background_export["asset_path"] = bg_entry["path"]

    with db() as conn:
        pref_row = conn.execute("SELECT theme, fixed_category FROM dashboard_preferences WHERE id=1").fetchone()
    stored_theme = pref_row["theme"] if pref_row else ("light" if theme == "light" else "dark")
    stored_fixed_category = pref_row["fixed_category"] if pref_row else ""

    return {
        "version": 10,
        "app_name": "My DashboardKDV",
        "theme": "light" if stored_theme == "light" else "dark",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "categories": categories,
        "groups": groups,
        "apps": apps,
        "emby": get_emby_config(),
        "background": background_export,
        "appearance": _appearance_settings(),
        "assets": list(assets.values()),
        "preferences": {
            "theme": "light" if stored_theme == "light" else "dark",
            "fixed_category": stored_fixed_category or "",
        },
    }


@app.post("/api/settings/import")
def import_settings(settings: DashboardSettings):
    old_to_new = {}
    path_map: dict[str, str] = {}
    try:
        raw_settings = settings.model_dump() if hasattr(settings, "model_dump") else dict(settings)
        path_map = _restore_assets(raw_settings.get("assets", []))
        with db() as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("DELETE FROM apps")
            conn.execute("DELETE FROM categories")
            for category in settings.categories:
                cur = conn.execute(
                    "INSERT INTO categories(name,icon,sort_order) VALUES (?,?,?)",
                    (category.name.strip(), path_map.get(category.icon.strip(), category.icon.strip()) or "📁", int(getattr(category, "sort_order", 0))),
                )
                old_to_new[category.id] = cur.lastrowid
            old_group_to_new = {}
            for group in settings.groups:
                new_category_id = old_to_new.get(group.category_id)
                if new_category_id is None:
                    raise ValueError(f"Категория для группы «{group.name}» не найдена")
                cur = conn.execute(
                    "INSERT INTO groups(category_id,name,icon,sort_order) VALUES (?,?,?,?)",
                    (new_category_id, group.name.strip(), path_map.get(group.icon.strip(), group.icon.strip()) or "📂", int(getattr(group, "sort_order", 0))),
                )
                old_group_to_new[group.id] = cur.lastrowid
            has_explicit_order = any(getattr(app_item, "sort_order", 0) != 0 for app_item in settings.apps)
            for index, app_item in enumerate(settings.apps):
                new_category_id = old_to_new.get(app_item.category_id)
                if new_category_id is None:
                    raise ValueError(f"Категория для приложения «{app_item.name}» не найдена")
                sort_order = int(app_item.sort_order) if has_explicit_order else index
                conn.execute(
                    """INSERT INTO apps(name,url,description,category_id,group_id,icon,favorite,open_mode,size,status_enabled,sort_order,
                    tile_bg_mode,tile_bg_value,tile_bg_scale,tile_opacity,tile_blur,tile_icon_size,tile_title_size,tile_title_color,tile_description_color,tile_url_color,tile_show_description,tile_show_url)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        app_item.name.strip(),
                        app_item.url.strip(),
                        app_item.description.strip(),
                        new_category_id,
                        old_group_to_new.get(app_item.group_id) if app_item.group_id is not None else None,
                        path_map.get(app_item.icon.strip(), app_item.icon.strip()) or "🚀",
                        int(app_item.favorite),
                        app_item.open_mode,
                        app_item.size if app_item.size in APP_TILE_SIZES else "medium",
                        int(app_item.status_enabled),
                        sort_order,
                        app_item.tile_bg_mode,
                        path_map.get(app_item.tile_bg_value.strip(), app_item.tile_bg_value.strip()),
                        app_item.tile_bg_scale,
                        app_item.tile_opacity,
                        app_item.tile_blur,
                        app_item.tile_icon_size,
                        app_item.tile_title_size,
                        app_item.tile_title_color,
                        app_item.tile_description_color,
                        app_item.tile_url_color,
                        int(app_item.tile_show_description),
                        int(app_item.tile_show_url),
                    ),
                )
            emby = settings.model_dump().get("emby") if hasattr(settings, "model_dump") else None
            if isinstance(emby, dict):
                emby_url = _normalise_emby_url(str(emby.get("url", "")))
                current_emby = conn.execute("SELECT api_key FROM emby_settings WHERE id=1").fetchone()
                keep_key = current_emby["api_key"] if current_emby else ""
                conn.execute(
                    """INSERT INTO emby_settings(id,name,url,api_key,enabled) VALUES(1,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET name=excluded.name,url=excluded.url,api_key=excluded.api_key,enabled=excluded.enabled""",
                    (str(emby.get("name") or "Emby")[:100], emby_url, keep_key, int(bool(emby.get("enabled", True)))),
                )

            background = settings.model_dump().get("background") if hasattr(settings, "model_dump") else None
            if isinstance(background, dict):
                opacity = 1.0
                bg_url = path_map.get(str(background.get("asset_path") or ""), "")
                bg_data = str(background.get("data", ""))
                if not bg_url and bg_data.startswith("data:") and ";base64," in bg_data:
                    header, encoded = bg_data.split(",", 1)
                    mime = header[5:].split(";", 1)[0].lower()
                    ext = _safe_background_extension("", mime)
                    if not ext:
                        raise ValueError("Неподдерживаемый формат фонового изображения")
                    raw = base64.b64decode(encoded, validate=True)
                    if len(raw) > MAX_BACKGROUND_BYTES:
                        raise ValueError("Фоновое изображение слишком большое. Максимум 8 МБ")
                    name = f"{uuid.uuid4().hex}{ext}"
                    (BACKGROUNDS_DIR / name).write_bytes(raw)
                    bg_url = f"/backgrounds/{name}"
                conn.execute(
                    "UPDATE background_settings SET path=?,opacity=?,enabled=? WHERE id=1",
                    (bg_url, opacity, int(bool(background.get("enabled", bool(bg_url))))),
                )

            appearance = settings.model_dump().get("appearance") if hasattr(settings, "model_dump") else None
            if isinstance(appearance, dict):
                card_opacity = max(0.45, min(1.0, float(appearance.get("card_opacity", 0.90))))
                card_blur = max(0.0, min(20.0, float(appearance.get("card_blur", 6.0))))
                background_blur = max(0.0, min(12.0, float(appearance.get("background_blur", 2.0))))
                background_dim = max(0.0, min(0.85, float(appearance.get("background_dim", 0.55))))
                status_checks_enabled = bool(appearance.get("status_checks_enabled", True))
                conn.execute(
                    """INSERT INTO appearance_settings(id,card_opacity,card_blur,background_blur,background_dim,status_checks_enabled) VALUES(1,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET card_opacity=excluded.card_opacity,card_blur=excluded.card_blur,background_blur=excluded.background_blur,background_dim=excluded.background_dim,status_checks_enabled=excluded.status_checks_enabled""",
                    (card_opacity, card_blur, background_blur, background_dim, int(status_checks_enabled)),
                )

            preferences = raw_settings.get("preferences") if isinstance(raw_settings, dict) else None
            if isinstance(preferences, dict):
                theme = "light" if str(preferences.get("theme", "dark")).lower() == "light" else "dark"
                fixed_category = str(preferences.get("fixed_category", "") or "").strip()
                if fixed_category not in ("", "all", "favorites"):
                    if not re.fullmatch(r"\d+", fixed_category):
                        fixed_category = ""
                    else:
                        old_category_id = int(fixed_category)
                        new_category_id = old_to_new.get(old_category_id)
                        fixed_category = str(new_category_id) if new_category_id is not None else ""
                conn.execute(
                    "INSERT INTO dashboard_preferences(id,theme,fixed_category) VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET theme=excluded.theme,fixed_category=excluded.fixed_category",
                    (theme, fixed_category),
                )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(400, f"Не удалось импортировать настройки: {exc}")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "categories": len(settings.categories), "apps": len(settings.apps)}


# ---------------------------------------------------------------------------
# Full ZIP backup / restore
# The archive contains a consistent SQLite snapshot plus all persistent files
# under data/, but never includes data/backups/ to prevent recursive archives.
# ---------------------------------------------------------------------------

def _backup_filename(kind: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    return f"my-dashboardkdv-backup-{stamp}-{kind}.zip"


def _copy_tree_without_symlinks(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for child in source.iterdir():
        if child.is_symlink():
            # Do not follow custom symlinks that may point outside the data volume.
            continue
        target = destination / child.name
        if child.is_dir():
            _copy_tree_without_symlinks(child, target)
        elif child.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(child, target)


def _sqlite_snapshot(source_db: Path, destination_db: Path) -> None:
    if not source_db.is_file():
        raise RuntimeError("Файл базы данных Dashboard не найден")
    destination_db.parent.mkdir(parents=True, exist_ok=True)
    source_conn = None
    destination_conn = None
    try:
        source_conn = sqlite3.connect(str(source_db), timeout=30)
        source_conn.execute("PRAGMA busy_timeout=30000")
        destination_conn = sqlite3.connect(str(destination_db), timeout=30)
        source_conn.backup(destination_conn, pages=256, sleep=0.05)
        destination_conn.commit()
    finally:
        if destination_conn is not None:
            destination_conn.close()
        if source_conn is not None:
            source_conn.close()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _create_backup_archive(output_path: Path, kind: str) -> dict:
    """Build a full archive using a consistent SQLite snapshot."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mdkdv-backup-stage-") as temporary:
        staging_root = Path(temporary)
        staged_data = staging_root / "data"
        staged_data.mkdir(parents=True, exist_ok=True)

        if not DATA_DIR.is_dir():
            raise RuntimeError("Каталог data не найден")
        for child in DATA_DIR.iterdir():
            if child.name == "backups" or child.name in {"dashboard.db-wal", "dashboard.db-shm"}:
                continue
            if child.is_symlink():
                continue
            target = staged_data / child.name
            if child.name == "dashboard.db":
                _sqlite_snapshot(child, target)
            elif child.is_dir():
                _copy_tree_without_symlinks(child, target)
            elif child.is_file():
                shutil.copy2(child, target)

        db_snapshot = staged_data / "dashboard.db"
        if not db_snapshot.is_file():
            _sqlite_snapshot(DB_PATH, db_snapshot)

        file_entries = []
        staged_files = sorted(path for path in staged_data.rglob("*") if path.is_file() and not path.is_symlink())
        if len(staged_files) > MAX_BACKUP_FILES:
            raise RuntimeError(f"Слишком много файлов для резервной копии (максимум {MAX_BACKUP_FILES})")
        total_size = 0
        for path in staged_files:
            relative = path.relative_to(staging_root).as_posix()
            size = path.stat().st_size
            total_size += size
            if total_size > MAX_BACKUP_UNCOMPRESSED_BYTES:
                raise RuntimeError("Объём резервной копии превышает допустимые 2 ГБ")
            file_entries.append({"path": relative, "size": size, "sha256": _sha256_file(path)})

        version_path = BASE_DIR.parent / "VERSION"
        try:
            app_version = version_path.read_text(encoding="utf-8").strip()
        except OSError:
            app_version = app.version
        manifest = {
            "format": BACKUP_FORMAT,
            "format_version": BACKUP_FORMAT_VERSION,
            "app_name": "My DashboardKDV",
            "app_version": app_version,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "backup_type": kind,
            "file_count": len(file_entries),
            "total_uncompressed_bytes": total_size,
            "files": file_entries,
        }
        output_tmp = output_path.with_name(output_path.name + ".tmp")
        try:
            with zipfile.ZipFile(output_tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
                for path in staged_files:
                    archive.write(path, arcname=path.relative_to(staging_root).as_posix())
                archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
            os.replace(output_tmp, output_path)
        finally:
            if output_tmp.exists():
                output_tmp.unlink()

    return {
        "filename": output_path.name,
        "size_bytes": output_path.stat().st_size,
        "created_at": datetime.fromtimestamp(output_path.stat().st_mtime, timezone.utc).isoformat(),
        "backup_type": kind,
    }


def _is_managed_backup(path: Path) -> bool:
    return path.is_file() and not path.is_symlink() and bool(BACKUP_FILENAME_RE.fullmatch(path.name))


def _prune_backups() -> None:
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    backups = sorted(
        (path for path in BACKUPS_DIR.iterdir() if _is_managed_backup(path)),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for old in backups[BACKUP_RETENTION_COUNT:]:
        try:
            old.unlink()
        except OSError:
            # A failure to prune should not invalidate a freshly created backup.
            pass


def _create_stored_backup(kind: str) -> dict:
    if kind not in {"manual", "before-restore"}:
        raise ValueError("Недопустимый тип резервной копии")
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    path = BACKUPS_DIR / _backup_filename(kind)
    result = _create_backup_archive(path, kind)
    _prune_backups()
    return result


def _validate_and_extract_backup(archive_path: Path, destination_data: Path) -> dict:
    """Validate archive paths, manifest, hashes and SQLite before touching live data."""
    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            infos = archive.infolist()
            if not infos or len(infos) > MAX_BACKUP_FILES + 1:
                raise ValueError("В архиве недопустимое количество файлов")
            names = [info.filename for info in infos]
            if len(names) != len(set(names)):
                raise ValueError("В архиве обнаружены повторяющиеся имена файлов")
            if "manifest.json" not in names:
                raise ValueError("Это не резервная копия My DashboardKDV: отсутствует manifest.json")
            manifest_info = archive.getinfo("manifest.json")
            if manifest_info.file_size > 4 * 1024 * 1024:
                raise ValueError("Манифест резервной копии слишком большой")
            manifest = json.loads(archive.read(manifest_info).decode("utf-8"))
            if not isinstance(manifest, dict):
                raise ValueError("Манифест резервной копии должен быть JSON-объектом")
            if manifest.get("format") != BACKUP_FORMAT or int(manifest.get("format_version", 0)) != BACKUP_FORMAT_VERSION:
                raise ValueError("Формат или версия резервной копии не поддерживается")
            manifest_files = manifest.get("files")
            if not isinstance(manifest_files, list) or len(manifest_files) > MAX_BACKUP_FILES:
                raise ValueError("Некорректный список файлов в манифесте")

            if int(manifest.get("file_count", -1)) != len(manifest_files):
                raise ValueError("Количество файлов в манифесте не совпадает")
            listed = {}
            for entry in manifest_files:
                if not isinstance(entry, dict):
                    raise ValueError("Некорректная запись файла в манифесте")
                filename = entry.get("path")
                if not isinstance(filename, str) or not filename.startswith("data/") or filename == "data/":
                    raise ValueError("В архиве найден недопустимый путь")
                if "\\" in filename or any(part in {"", ".", ".."} for part in filename.split("/")):
                    raise ValueError("В архиве найден недопустимый путь")
                pure = PurePosixPath(filename)
                if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
                    raise ValueError("В архиве найден опасный путь")
                if len(pure.parts) > 1 and pure.parts[1] == "backups":
                    raise ValueError("Архив не должен содержать вложенную папку backups")
                if filename in listed:
                    raise ValueError("В манифесте есть повторяющиеся файлы")
                try:
                    size = int(entry.get("size", -1))
                except (TypeError, ValueError):
                    size = -1
                if size < 0:
                    raise ValueError("Некорректный размер файла в манифесте")
                digest = entry.get("sha256")
                if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                    raise ValueError("Некорректная контрольная сумма файла")
                listed[filename] = {"size": size, "sha256": digest}

            zip_files = {}
            total_size = 0
            for info in infos:
                filename = info.filename
                if filename == "manifest.json":
                    continue
                if info.is_dir() or "\\" in filename or any(part in {"", ".", ".."} for part in filename.split("/")):
                    raise ValueError("В архиве найден недопустимый путь")
                pure = PurePosixPath(filename)
                if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
                    raise ValueError("В архиве найден опасный путь")
                if not filename.startswith("data/") or len(pure.parts) < 2:
                    raise ValueError("Архив содержит файлы вне каталога data")
                if pure.parts[1] == "backups":
                    raise ValueError("Архив не должен содержать вложенную папку backups")
                mode = (info.external_attr >> 16) & 0xFFFF
                if stat.S_ISLNK(mode):
                    raise ValueError("Символические ссылки в резервной копии запрещены")
                if info.flag_bits & 0x1:
                    raise ValueError("Зашифрованные ZIP-архивы не поддерживаются")
                total_size += info.file_size
                if info.file_size < 0 or total_size > MAX_BACKUP_UNCOMPRESSED_BYTES:
                    raise ValueError("Размер распакованных данных превышает 2 ГБ")
                zip_files[filename] = info

            if set(zip_files) != set(listed):
                raise ValueError("Список файлов в архиве не совпадает с манифестом")
            if "data/dashboard.db" not in zip_files:
                raise ValueError("В резервной копии отсутствует база dashboard.db")
            if total_size != int(manifest.get("total_uncompressed_bytes", -1)):
                raise ValueError("Общий размер данных не совпадает с манифестом")

            destination_data.mkdir(parents=True, exist_ok=True)
            actual_total = 0
            for filename, info in zip_files.items():
                target = destination_data.joinpath(*PurePosixPath(filename).parts[1:])
                target.parent.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256()
                written = 0
                with archive.open(info, "r") as source, target.open("wb") as output:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        actual_total += len(chunk)
                        if written > listed[filename]["size"] or actual_total > MAX_BACKUP_UNCOMPRESSED_BYTES:
                            raise ValueError("Размер распакованных данных превышает лимит")
                        digest.update(chunk)
                        output.write(chunk)
                if written != listed[filename]["size"] or digest.hexdigest() != listed[filename]["sha256"]:
                    raise ValueError(f"Контрольная сумма не совпала: {PurePosixPath(filename).name}")

            database = destination_data / "dashboard.db"
            connection = sqlite3.connect(str(database), timeout=15)
            try:
                check = connection.execute("PRAGMA integrity_check").fetchone()
                if not check or check[0] != "ok":
                    raise ValueError("База данных в резервной копии повреждена")
                tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {"apps", "categories"}.issubset(tables):
                    raise ValueError("В резервной копии нет таблиц приложений и категорий")
            finally:
                connection.close()
            return manifest
    except zipfile.BadZipFile as exc:
        raise ValueError("Файл не является корректным ZIP-архивом") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("Манифест резервной копии повреждён") from exc


def _apply_backup_data(staged_data: Path) -> None:
    """Replace persistent data in-place while retaining the backups directory."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    for child in list(DATA_DIR.iterdir()):
        if child.name == "backups":
            continue
        if child.is_symlink() or not child.is_dir():
            child.unlink(missing_ok=True)
        else:
            shutil.rmtree(child)

    database_source = staged_data / "dashboard.db"
    if not database_source.is_file():
        raise RuntimeError("В проверенной резервной копии нет dashboard.db")
    for child in staged_data.iterdir():
        if child.name == "dashboard.db":
            continue
        target = DATA_DIR / child.name
        if child.is_dir():
            shutil.copytree(child, target, symlinks=False)
        elif child.is_file():
            shutil.copy2(child, target)

    temporary_db = DATA_DIR / f".dashboard.db.restore-{uuid.uuid4().hex}.tmp"
    try:
        shutil.copy2(database_source, temporary_db)
        with sqlite3.connect(str(temporary_db), timeout=15) as connection:
            check = connection.execute("PRAGMA integrity_check").fetchone()
            if not check or check[0] != "ok":
                raise RuntimeError("База данных не прошла проверку целостности")
        os.replace(temporary_db, DB_PATH)
    finally:
        temporary_db.unlink(missing_ok=True)


@app.post("/api/backups")
def create_full_backup():
    """Create and persist a full ZIP backup; retain the newest five copies."""
    try:
        with BACKUP_OPERATION_LOCK:
            result = _create_stored_backup("manual")
            result["backups"] = len([p for p in BACKUPS_DIR.iterdir() if _is_managed_backup(p)])
            return {"ok": True, **result}
    except Exception as exc:
        raise HTTPException(500, f"Не удалось создать резервную копию: {exc}") from exc


@app.get("/api/backups")
def list_full_backups():
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    backups = []
    for path in sorted((p for p in BACKUPS_DIR.iterdir() if _is_managed_backup(p)), key=lambda p: p.stat().st_mtime, reverse=True):
        stat_result = path.stat()
        match = re.search(r"-(manual|before-restore)\.zip$", path.name)
        backups.append({
            "filename": path.name,
            "size_bytes": stat_result.st_size,
            "created_at": datetime.fromtimestamp(stat_result.st_mtime, timezone.utc).isoformat(),
            "backup_type": match.group(1) if match else "manual",
        })
    return {"backups": backups, "retention_count": BACKUP_RETENTION_COUNT}


@app.get("/api/backups/{filename}/download")
def download_full_backup(filename: str):
    if not BACKUP_FILENAME_RE.fullmatch(filename):
        raise HTTPException(400, "Недопустимое имя резервной копии")
    path = BACKUPS_DIR / filename
    if not _is_managed_backup(path):
        raise HTTPException(404, "Резервная копия не найдена")
    return FileResponse(path, media_type="application/zip", filename=filename)


@app.post("/api/backups/restore")
def restore_full_backup(file: UploadFile = File(...)):
    filename = (file.filename or "backup.zip").replace("\\", "/").split("/")[-1]
    if not filename.lower().endswith(".zip"):
        file.file.close()
        raise HTTPException(400, "Выберите ZIP-архив резервной копии")

    try:
        with tempfile.TemporaryDirectory(prefix="mdkdv-restore-") as temporary:
            temporary_root = Path(temporary)
            upload_path = temporary_root / "uploaded-backup.zip"
            total_uploaded = 0
            with upload_path.open("wb") as output:
                while True:
                    chunk = file.file.read(1024 * 1024)
                    if not chunk:
                        break
                    total_uploaded += len(chunk)
                    if total_uploaded > MAX_BACKUP_UPLOAD_BYTES:
                        raise HTTPException(413, "Архив больше 2 ГБ")
                    output.write(chunk)

            staged_data = temporary_root / "restored-data"
            with BACKUP_OPERATION_LOCK:
                try:
                    manifest = _validate_and_extract_backup(upload_path, staged_data)
                except ValueError as exc:
                    raise HTTPException(400, f"Резервная копия не прошла проверку: {exc}") from exc

                before_restore = _create_stored_backup("before-restore")
                try:
                    _apply_backup_data(staged_data)
                except Exception as exc:
                    # Restore from the just-created safety copy if applying the new data failed.
                    rollback_root = temporary_root / "rollback-data"
                    try:
                        _validate_and_extract_backup(BACKUPS_DIR / before_restore["filename"], rollback_root)
                        _apply_backup_data(rollback_root)
                    except Exception as rollback_exc:
                        raise HTTPException(500, f"Восстановление не завершилось. Сохранена резервная копия текущих данных: {before_restore['filename']}. Автоматический откат также не удался: {rollback_exc}") from exc
                    raise HTTPException(500, f"Восстановление отменено; текущие данные возвращены из резервной копии {before_restore['filename']}. Причина: {exc}") from exc

                _prune_backups()
                return {
                    "ok": True,
                    "app_version": manifest.get("app_version", "unknown"),
                    "restored_files": int(manifest.get("file_count", 0)),
                    "safety_backup": before_restore["filename"],
                    "message": "Данные восстановлены. Обновите страницу Dashboard.",
                }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500, f"Не удалось восстановить резервную копию: {exc}") from exc
    finally:
        file.file.close()
