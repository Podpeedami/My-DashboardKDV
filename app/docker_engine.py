"""Restricted Docker Engine access over the local Unix socket.

Only container listing, safe inspection fields, version and lifecycle actions are
implemented. Never expose raw inspect/config/environment data to API callers.
"""
import asyncio
import os
import re

import httpx

SOCKET_PATH = os.getenv("DOCKER_SOCKET", "/var/run/docker.sock")
PROTECTED_CONTAINERS = {"my-dashboardkdv", "my-dashboardkdv-dev", "my-dashboardkdv-docker-proxy", "my-dashboardkdv-node-exporter"}
ID_RE = re.compile(r"^[0-9a-fA-F]{12,64}$")
_transport = httpx.AsyncHTTPTransport(uds=SOCKET_PATH)
_client = httpx.AsyncClient(
    transport=_transport,
    base_url="http://docker",
    timeout=httpx.Timeout(8.0, connect=2.0),
    trust_env=False,
)
_semaphore = asyncio.Semaphore(12)


async def _get(path, params=None):
    response = await _client.get(path, params=params)
    response.raise_for_status()
    return response.json()


async def container_mounts(container_id):
    """Return only bind-mount source/destination metadata for internal path mapping."""
    if not ID_RE.fullmatch(container_id):
        return []
    try:
        raw = await _get(f"/containers/{container_id}/json")
    except (httpx.HTTPError, ValueError, TypeError):
        return []
    result = []
    for mount in raw.get("Mounts") or []:
        source = str(mount.get("Source") or "")
        destination = str(mount.get("Destination") or "")
        if source.startswith("/") and destination.startswith("/"):
            result.append({
                "source": source,
                "destination": destination,
                "rw": bool(mount.get("RW")),
            })
    return result


async def _post(path):
    response = await _client.post(path)
    if response.status_code not in (200, 201, 202, 204, 304):
        response.raise_for_status()
    return True


def _safe_ports(ports):
    result = []
    for port in ports or []:
        try:
            result.append({
                "IP": str(port.get("IP") or ""),
                "PrivatePort": int(port.get("PrivatePort") or 0),
                "PublicPort": int(port.get("PublicPort") or 0),
                "Type": str(port.get("Type") or "tcp"),
            })
        except (TypeError, ValueError):
            continue
    return result


async def _container_summary(item):
    container_id = str(item.get("Id") or "")
    inspected = {}
    if ID_RE.fullmatch(container_id):
        async with _semaphore:
            try:
                raw = await _get(f"/containers/{container_id}/json")
                state = raw.get("State") or {}
                health = state.get("Health") or {}
                inspected = {
                    "started_at": state.get("StartedAt"),
                    "restart_count": int(raw.get("RestartCount") or 0),
                    "health": str(health.get("Status") or ""),
                }
            except (httpx.HTTPError, ValueError, TypeError):
                pass

    labels = item.get("Labels") or {}
    names = [str(name).lstrip("/") for name in (item.get("Names") or [])]
    return {
        "id": container_id[:12],
        "name": names[0] if names else container_id[:12],
        "names": names,
        "image": str(item.get("Image") or ""),
        "state": str(item.get("State") or "unknown").lower(),
        "status": str(item.get("Status") or ""),
        "created": item.get("Created"),
        "started_at": inspected.get("started_at"),
        "restart_count": inspected.get("restart_count", 0),
        "health": inspected.get("health", ""),
        "ports": _safe_ports(item.get("Ports")),
        "compose_project": str(labels.get("com.docker.compose.project") or ""),
        "compose_service": str(labels.get("com.docker.compose.service") or ""),
        "compose_working_dir": str(labels.get("com.docker.compose.project.working_dir") or ""),
        "compose_config_files": str(labels.get("com.docker.compose.project.config_files") or ""),
    }


async def list_containers():
    raw = await _get("/containers/json", params={"all": "1"})
    if not isinstance(raw, list):
        raise ValueError("Unexpected Docker container list")
    containers = await asyncio.gather(*(_container_summary(item) for item in raw))
    containers.sort(key=lambda item: (item["state"] != "running", item["name"].lower()))
    running = sum(item["state"] == "running" for item in containers)
    restarting = sum(item["state"] == "restarting" for item in containers)
    version = ""
    try:
        version = str((await _get("/version")).get("Version") or "")
    except (httpx.HTTPError, ValueError, TypeError):
        pass
    return {
        "configured": True,
        "online": True,
        "docker_version": version,
        "total": len(containers),
        "running": running,
        "stopped": len(containers) - running - restarting,
        "restarting": restarting,
        "containers": containers,
    }


async def container_action(container_id, action):
    if not ID_RE.fullmatch(container_id):
        raise ValueError("Некорректный ID контейнера")
    if action not in {"start", "stop", "restart"}:
        raise ValueError("Недопустимое действие")
    inspected = await _get(f"/containers/{container_id}/json")
    name = str(inspected.get("Name") or "").lstrip("/").lower()
    if name in PROTECTED_CONTAINERS:
        raise PermissionError("Управление контейнером Dashboard запрещено")
    await _post(f"/containers/{container_id}/{action}")
    return {"ok": True, "action": action}
