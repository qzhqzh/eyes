"""Read-only, bounded Docker project inventory; no commands, env or raw labels."""

import copy
import hashlib
import http.client
import json
import re
import socket
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlencode


DOCKER_SOCKET = "/var/run/docker.sock"
PAGE_SIZE = 25
CONTAINER_LIST_PATH = f"/containers/json?all=1&limit={PAGE_SIZE}"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
CONTAINER_STATES = {
    "running", "exited", "created", "paused", "restarting", "dead", "removing",
}
TEST_NAME = re.compile(r"(?:^|[-_.])(test|testing|smoke|candidate|e2e|qa)(?:[-_.]|$)", re.I)


def _text(value, limit=200):
    if not isinstance(value, str):
        return ""
    return "".join(character for character in value if character.isprintable())[:limit]


def _extract_ports(raw_ports):
    """Allowlist bounded integer ports and transport protocol only."""
    if not isinstance(raw_ports, list):
        return []
    seen = set()
    ports = []
    for entry in raw_ports:
        if not isinstance(entry, dict):
            continue
        private_port = entry.get("PrivatePort")
        public_port = entry.get("PublicPort")
        proto = entry.get("Type")
        if type(private_port) is not int or not (1 <= private_port <= 65535):
            continue
        if proto not in ("tcp", "udp", "sctp"):
            proto = "tcp"
        if public_port is not None and (type(public_port) is not int or not (1 <= public_port <= 65535)):
            public_port = None
        label = f"{public_port}→{private_port}/{proto}" if public_port else f"{private_port}/{proto}"
        if label not in seen:
            seen.add(label)
            ports.append(label)
            if len(ports) >= 12:
                break
    return sorted(ports, key=lambda item: ("→" not in item, item))


def _summary(containers):
    return {
        "total": len(containers),
        "running": sum(item["state"] == "running" for item in containers),
        "inactive": sum(item["state"] != "running" for item in containers),
        "created": sum(item["state"] == "created" for item in containers),
        "unhealthy": sum(item["health"] == "unhealthy" for item in containers),
        "one_off": sum(item["one_off"] for item in containers),
        "test_hint": sum(item["test_hint"] for item in containers),
    }


def group_containers(records):
    """Project labels are authoritative; never merge unlabeled name prefixes."""
    if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
        raise ValueError("invalid container inventory")
    projects = {}
    seen = set()
    for record in records:
        container_id = record.get("Id", "")
        if not isinstance(container_id, str) or not re.fullmatch(r"[a-f0-9]{12,64}", container_id):
            raise ValueError("invalid container identity")
        if container_id in seen:
            continue
        seen.add(container_id)
        labels = record.get("Labels") or {}
        if not isinstance(labels, dict):
            raise ValueError("invalid container labels")
        compose = _text(labels.get("com.docker.compose.project"))
        stack = _text(labels.get("com.docker.stack.namespace"))
        source = "compose" if compose else "swarm" if stack else "unassigned"
        project_name = compose or stack or "未归属项目"
        key = f"{source}:{project_name}" if source != "unassigned" else "unassigned"
        project = projects.setdefault(key, {
            "key": key, "name": project_name, "source": source, "containers": [],
        })
        names = record.get("Names") or []
        name = _text(names[0] if isinstance(names, list) and names else "").lstrip("/")
        name = name or container_id[:12]
        state = record.get("State")
        state = state if isinstance(state, str) and state in CONTAINER_STATES else "unknown"
        # Parse health enum only. Never return raw Status, Command, Mounts or labels.
        raw_status = record.get("Status", "")
        match = re.search(r"\((healthy|unhealthy|health: starting)\)", raw_status) if isinstance(raw_status, str) else None
        health = ("starting" if match[1] == "health: starting" else match[1]) if match else None
        image = _text(record.get("Image"), 256)
        # Images normally contain no credentials; suppress unexpected URL/userinfo forms.
        if "://" in image or ("@" in image and not re.fullmatch(r"[^@]+@sha256:[a-f0-9]{64}", image)):
            image = "[非标准镜像引用]"
        service = _text(labels.get("com.docker.compose.service") if compose else labels.get("com.docker.swarm.service.name") if stack else "")
        project["containers"].append({
            "id": container_id[:12], "name": name, "image": image, "service": service,
            "identity": container_id,
            "service_key": hashlib.sha256(json.dumps([key, service], ensure_ascii=False).encode()).hexdigest()
            if service and source != "unassigned" and str(labels.get("com.docker.compose.oneoff", "")).lower() != "true" else None,
            "state": state, "health": health,
            "ports": _extract_ports(record.get("Ports")),
            "one_off": str(labels.get("com.docker.compose.oneoff", "")).lower() == "true",
            "test_hint": bool(TEST_NAME.search(name) or TEST_NAME.search(project_name)),
        })
    all_containers = []
    for project in projects.values():
        project["containers"].sort(key=lambda item: (item["service"].casefold(), item["name"].casefold(), item["id"]))
        project["summary"] = _summary(project["containers"])
        all_containers.extend(project["containers"])
    summary = _summary(all_containers)
    summary["projects"] = sum(item["source"] != "unassigned" for item in projects.values())
    summary["unassigned"] = sum(len(item["containers"]) for item in projects.values() if item["source"] == "unassigned")
    return {
        "scope": {"label": "Hub 本机 Docker"},
        "projects": sorted(projects.values(), key=lambda item: (
            item["source"] == "unassigned", -item["summary"]["total"], item["name"].casefold(),
        )),
        "summary": summary,
    }


def _read_container_page(before=None, timeout=8):
    """Bounded fixed list endpoint; pagination cursor can only be a Docker ID."""
    path = CONTAINER_LIST_PATH
    if before is not None:
        if not isinstance(before, str) or not re.fullmatch(r"[a-f0-9]{64}", before):
            raise ValueError("invalid inventory cursor")
        path += "&" + urlencode({"filters": json.dumps({"before": [before]})})
    deadline = time.monotonic() + timeout
    connection = http.client.HTTPConnection("localhost", timeout=timeout)
    docker_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        docker_socket.settimeout(timeout)
        docker_socket.connect(DOCKER_SOCKET)
        connection.sock = docker_socket
        connection.request("GET", path, headers={"Accept": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Docker inventory unavailable")
        body = bytearray()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Docker inventory deadline")
            docker_socket.settimeout(remaining)
            chunk = response.read1(min(65536, MAX_RESPONSE_BYTES + 1 - len(body)))
            if not chunk:
                break
            body.extend(chunk)
            if len(body) > MAX_RESPONSE_BYTES:
                raise ValueError("Docker inventory exceeds size limit")
        return json.loads(body)
    finally:
        connection.close()
        docker_socket.close()


def collect_container_projects(timeout=8, on_progress=None, max_duration=120):
    """Page newest to oldest; expose partial progress, never call it a full snapshot."""
    deadline = time.monotonic() + max_duration
    records, seen, before = [], set(), None
    for _ in range(100):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Docker inventory deadline")
        page = _read_container_page(before, timeout=min(timeout, remaining))
        group_containers(page)  # Validate response before any cursor or partial snapshot.
        if len(page) > PAGE_SIZE:
            raise ValueError("Docker inventory ignored page limit")
        for item in page:
            if item["Id"] in seen:
                raise ValueError("Docker inventory cursor did not advance")
            seen.add(item["Id"])
            # Keep only bounded display fields across pages, not raw Docker payloads.
            labels = item.get("Labels") or {}
            names = item.get("Names") or []
            raw_ports = item.get("Ports")
            bounded_ports = [
                {
                    "PrivatePort": entry.get("PrivatePort"),
                    "PublicPort": entry.get("PublicPort"),
                    "Type": entry.get("Type"),
                }
                for entry in (raw_ports if isinstance(raw_ports, list) else [])[:24]
                if isinstance(entry, dict)
            ]
            records.append({
                "Id": item["Id"], "Names": [_text(names[0]) if isinstance(names, list) and names else ""],
                "Image": _text(item.get("Image"), 256), "State": _text(item.get("State")),
                "Status": _text(item.get("Status")),
                "Ports": bounded_ports,
                "Labels": {key: _text(labels.get(key)) for key in (
                    "com.docker.compose.project", "com.docker.compose.service",
                    "com.docker.compose.oneoff", "com.docker.stack.namespace", "com.docker.swarm.service.name",
                )},
            })
        snapshot = group_containers(records)
        snapshot["partial"] = len(page) == PAGE_SIZE
        if not snapshot["partial"]:
            return snapshot
        if on_progress:
            on_progress(snapshot)
        before = page[-1]["Id"]
    raise ValueError("Docker inventory exceeds page limit")


class ContainerInventoryCache:
    """Single-flight refresh without blocking Flask; failures retain a labeled snapshot."""

    def __init__(self, collector=None, clock=time.monotonic,
                 fresh_ttl=45, max_stale=300, retry_interval=15):
        self.collector = collector
        self.clock = clock
        self.fresh_ttl = fresh_ttl
        self.max_stale = max_stale
        self.retry_interval = retry_interval
        self._lock = threading.Lock()
        self._snapshot = None
        self._snapshot_at = None
        self._checked_at = None
        self._last_attempt = None
        self._refreshing = False
        self._error = None
        self._thread = None

    def _publish_progress(self, snapshot):
        with self._lock:
            # Keep a previous complete snapshot visible until its replacement is complete.
            if self._snapshot is None or self._snapshot.get("partial", False):
                self._snapshot = snapshot
                self._snapshot_at = self.clock()
                self._checked_at = datetime.now(timezone.utc).isoformat()

    def _refresh(self):
        try:
            snapshot = self.collector() if self.collector else collect_container_projects(on_progress=self._publish_progress)
            with self._lock:
                self._snapshot = snapshot
                self._snapshot_at = self.clock()
                self._checked_at = datetime.now(timezone.utc).isoformat()
                self._error = None
        except Exception:
            # Do not expose Docker errors: they may contain commands or secret labels.
            with self._lock:
                self._error = "Docker 清单读取失败或超时，请稍后重试或检查 Docker 服务响应。"
        finally:
            with self._lock:
                self._refreshing = False

    def get(self, force=False):
        with self._lock:
            now = self.clock()
            age = None if self._snapshot_at is None else max(0, now - self._snapshot_at)
            partial = bool(self._snapshot and self._snapshot.get("partial", False))
            fresh = age is not None and age < self.fresh_ttl and self._error is None and not partial
            retry_in = 0 if self._last_attempt is None else max(0, self.retry_interval - (now - self._last_attempt))
            if (force or not fresh) and not self._refreshing and retry_in <= 0:
                self._refreshing = True
                self._last_attempt = now
                self._thread = threading.Thread(target=self._refresh, name="eyes-container-inventory", daemon=True)
                self._thread.start()
            payload = copy.deepcopy(self._snapshot) if self._snapshot is not None else {
                "scope": {"label": "Hub 本机 Docker"}, "projects": [], "summary": None,
            }
            payload["meta"] = {
                "has_snapshot": self._snapshot is not None,
                "partial": partial,
                "refreshing": self._refreshing,
                "stale": self._snapshot is not None and not fresh,
                "expired": age is not None and age > self.max_stale,
                "checked_at": self._checked_at,
                "age_seconds": round(age, 1) if age is not None else None,
                "fresh_ttl_seconds": self.fresh_ttl,
                "retry_after_seconds": self.retry_interval,
                "error": self._error,
            }
            return payload

    def wait_for_idle(self, timeout=10):
        with self._lock:
            thread = self._thread
        if thread:
            thread.join(timeout)
        with self._lock:
            return not self._refreshing
