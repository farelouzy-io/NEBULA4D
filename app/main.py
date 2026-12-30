from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psutil
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

APP_NAME = os.getenv("NEBULA_NAME", "NEBULA 4 DEEP")
HOST = os.getenv("NEBULA_HOST", "127.0.0.1")
PORT = int(os.getenv("NEBULA_PORT", "8000"))
RETENTION_HOURS = max(1, int(os.getenv("NEBULA_RETENTION_HOURS", "24")))
DATA_DIR = (BASE_DIR / os.getenv("NEBULA_DATA_DIR", "data")).resolve()
LOG_DIR = (BASE_DIR / os.getenv("NEBULA_LOG_DIR", "logs")).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "nebula.db"
LAB_ROOT = BASE_DIR.resolve()

logging.basicConfig(
    filename=LOG_DIR / "nebula.log",
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("nebula")

app = FastAPI(title=APP_NAME, version="1.0.0")
app.mount("/static", StaticFiles(directory=BASE_DIR / "app" / "static"), name="static")

started_at = time.time()
traffic_ring: deque[dict[str, Any]] = deque(maxlen=500)
previous_net = psutil.net_io_counters()
previous_net_time = time.time()
cpu_history: deque[float] = deque(maxlen=60)
ram_history: deque[float] = deque(maxlen=60)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def db_connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    with db_connect() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                method TEXT NOT NULL,
                path TEXT NOT NULL,
                status INTEGER NOT NULL,
                duration_ms REAL NOT NULL,
                client TEXT,
                content_length INTEGER
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS idx_requests_timestamp ON requests(timestamp)")
        con.execute("""
            CREATE TABLE IF NOT EXISTS app_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                level TEXT NOT NULL,
                message TEXT NOT NULL
            )
        """)


def add_event(level: str, message: str) -> None:
    logger.log(getattr(logging, level.upper(), logging.INFO), message)
    try:
        with db_connect() as con:
            con.execute(
                "INSERT INTO app_events(timestamp, level, message) VALUES (?, ?, ?)",
                (utc_now(), level.upper(), message[:1000]),
            )
    except Exception:
        logger.exception("Could not store event")


def prune_old_traffic() -> int:
    with db_connect() as con:
        cur = con.execute(
            "DELETE FROM requests WHERE timestamp < datetime('now', ?)",
            (f"-{RETENTION_HOURS} hours",),
        )
        return cur.rowcount


@app.on_event("startup")
async def startup() -> None:
    init_db()
    psutil.cpu_percent(interval=None)
    add_event("INFO", "NEBULA 4 DEEP started")


@app.middleware("http")
async def capture_http_requests(request: Request, call_next):
    start = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    except Exception:
        add_event("ERROR", f"Unhandled request error: {request.method} {request.url.path}")
        raise
    finally:
        duration = (time.perf_counter() - start) * 1000
        client = request.client.host if request.client else "unknown"
        length = request.headers.get("content-length")
        try:
            with db_connect() as con:
                con.execute(
                    """INSERT INTO requests(timestamp, method, path, status, duration_ms, client, content_length)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (utc_now(), request.method, request.url.path, status, duration, client,
                     int(length) if length and length.isdigit() else None),
                )
            traffic_ring.append({
                "timestamp": utc_now(), "method": request.method, "path": request.url.path,
                "status": status, "duration_ms": round(duration, 2), "client": client,
            })
            prune_old_traffic()
        except Exception:
            logger.exception("Request capture failed")


@app.get("/", response_class=HTMLResponse)
async def home():
    html = (BASE_DIR / "app" / "templates" / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(html)


@app.get("/api/health")
async def health():
    return {"name": APP_NAME, "status": "online", "time": utc_now(), "retention_hours": RETENTION_HOURS}


@app.get("/api/system")
async def system_stats():
    cpu = psutil.cpu_percent(interval=0.1)
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage(str(LAB_ROOT))
    boot = psutil.boot_time()
    cpu_history.append(cpu)
    ram_history.append(vm.percent)
    return {
        "hostname": socket.gethostname(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "cpu_percent": cpu,
        "cpu_count": psutil.cpu_count() or 1,
        "ram_percent": vm.percent,
        "ram_used": vm.used,
        "ram_total": vm.total,
        "disk_percent": disk.percent,
        "disk_used": disk.used,
        "disk_total": disk.total,
        "uptime_seconds": int(time.time() - boot),
        "nebula_uptime_seconds": int(time.time() - started_at),
        "cpu_history": list(cpu_history),
        "ram_history": list(ram_history),
    }


@app.get("/api/network")
async def network_stats():
    global previous_net, previous_net_time
    current = psutil.net_io_counters()
    now = time.time()
    elapsed = max(0.001, now - previous_net_time)
    sent_rate = (current.bytes_sent - previous_net.bytes_sent) / elapsed
    recv_rate = (current.bytes_recv - previous_net.bytes_recv) / elapsed
    previous_net, previous_net_time = current, now
    interfaces = []
    pernic = psutil.net_io_counters(pernic=True)
    addrs = psutil.net_if_addrs()
    for name, stats in pernic.items():
        ipv4 = next((a.address for a in addrs.get(name, []) if a.family == socket.AF_INET), "")
        interfaces.append({
            "name": name, "ipv4": ipv4,
            "bytes_sent": stats.bytes_sent, "bytes_recv": stats.bytes_recv,
            "packets_sent": stats.packets_sent, "packets_recv": stats.packets_recv,
        })
    return {
        "bytes_sent": current.bytes_sent, "bytes_recv": current.bytes_recv,
        "send_bps": max(0, sent_rate), "recv_bps": max(0, recv_rate),
        "interfaces": interfaces,
    }


@app.get("/api/services")
async def local_services():
    listeners, connections = [], []
    try:
        for c in psutil.net_connections(kind="inet"):
            item = {
                "family": "IPv6" if c.family == socket.AF_INET6 else "IPv4",
                "type": "TCP" if c.type == socket.SOCK_STREAM else "UDP",
                "local": f"{c.laddr.ip}:{c.laddr.port}" if c.laddr else "",
                "remote": f"{c.raddr.ip}:{c.raddr.port}" if c.raddr else "",
                "status": c.status or "—",
                "pid": c.pid,
            }
            if c.status == psutil.CONN_LISTEN:
                listeners.append(item)
            elif c.status not in ("NONE",):
                connections.append(item)
    except (psutil.AccessDenied, OSError) as exc:
        add_event("WARNING", f"Some connection details are restricted: {exc}")
    return {"listeners": listeners[:250], "connections": connections[:250],
            "note": "Connection metadata only. Other applications' HTTP bodies and HTTPS plaintext are not captured."}


@app.get("/api/traffic")
async def traffic(limit: int = 100):
    limit = max(1, min(limit, 500))
    with db_connect() as con:
        rows = con.execute(
            "SELECT * FROM requests WHERE timestamp >= datetime('now', ?) ORDER BY id DESC LIMIT ?",
            (f"-{RETENTION_HOURS} hours", limit),
        ).fetchall()
        total = con.execute(
            "SELECT COUNT(*) AS n FROM requests WHERE timestamp >= datetime('now', ?)",
            (f"-{RETENTION_HOURS} hours",),
        ).fetchone()["n"]
        status_rows = con.execute(
            "SELECT status, COUNT(*) AS n FROM requests WHERE timestamp >= datetime('now', ?) GROUP BY status ORDER BY status",
            (f"-{RETENTION_HOURS} hours",),
        ).fetchall()
    return {"items": [dict(r) for r in rows], "total": total,
            "statuses": [{"status": r["status"], "count": r["n"]} for r in status_rows],
            "retention_hours": RETENTION_HOURS}


@app.get("/api/logs")
async def logs(limit: int = 100):
    limit = max(1, min(limit, 500))
    with db_connect() as con:
        rows = con.execute("SELECT * FROM app_events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    file_lines = []
    log_file = LOG_DIR / "nebula.log"
    if log_file.exists():
        try:
            file_lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
        except OSError:
            pass
    return {"events": [dict(r) for r in rows], "file_lines": list(reversed(file_lines))}


def safe_path(relative: str) -> Path:
    target = (LAB_ROOT / relative).resolve()
    if target != LAB_ROOT and LAB_ROOT not in target.parents:
        raise HTTPException(403, "Path is outside the NEBULA lab directory.")
    return target


@app.get("/api/files")
async def list_files(path: str = ""):
    target = safe_path(path)
    if not target.exists():
        raise HTTPException(404, "Path not found.")
    if not target.is_dir():
        raise HTTPException(400, "Path is not a directory.")
    items = []
    for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:300]:
        items.append({"name": child.name, "path": str(child.relative_to(LAB_ROOT)),
                      "directory": child.is_dir(), "size": child.stat().st_size if child.is_file() else None})
    return {"current": str(target.relative_to(LAB_ROOT)), "items": items}


@app.get("/api/file")
async def read_file(path: str):
    target = safe_path(path)
    if not target.is_file():
        raise HTTPException(404, "File not found.")
    if target.stat().st_size > 1_000_000:
        raise HTTPException(413, "File is larger than the 1 MB preview limit.")
    try:
        content = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise HTTPException(415, "This file is not a UTF-8 text file.")
    return {"path": str(target.relative_to(LAB_ROOT)), "content": content}


class FileWrite(BaseModel):
    path: str
    content: str


@app.put("/api/file")
async def write_file(payload: FileWrite):
    target = safe_path(payload.path)
    if target.suffix.lower() in {".py", ".sh", ".bat", ".ps1"}:
        raise HTTPException(403, "Editing executable scripts through the file manager is disabled.")
    if len(payload.content.encode("utf-8")) > 1_000_000:
        raise HTTPException(413, "File exceeds the 1 MB write limit.")
    if not target.parent.exists():
        raise HTTPException(404, "Parent directory does not exist.")
    target.write_text(payload.content, encoding="utf-8")
    add_event("INFO", f"File updated: {target.relative_to(LAB_ROOT)}")
    return {"saved": True}


@app.get("/api/env")
async def env_view():
    path = BASE_DIR / ".env"
    if not path.exists():
        return {"exists": False, "content": ""}
    lines = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if "=" in stripped and not stripped.startswith("#"):
            key, value = stripped.split("=", 1)
            if any(word in key.lower() for word in ("secret", "token", "password", "key")):
                line = f"{key}=********"
        lines.append(line)
    return {"exists": True, "content": "\n".join(lines),
            "note": "Sensitive values are masked in this view. Edit .env directly from the lab directory if needed."}


@app.get("/api/xml")
async def xml_view(path: str = "sitemap.xml"):
    target = safe_path(path)
    if not target.is_file():
        raise HTTPException(404, "XML file not found.")
    if target.suffix.lower() not in {".xml", ".xhtml"}:
        raise HTTPException(400, "Only XML and XHTML files are supported.")
    if target.stat().st_size > 1_000_000:
        raise HTTPException(413, "XML file exceeds the 1 MB preview limit.")
    content = target.read_text(encoding="utf-8", errors="replace")
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(content)
        root_name = root.tag
        nodes = sum(1 for _ in root.iter())
    except ET.ParseError as exc:
        raise HTTPException(400, f"Invalid XML: {exc}")
    return {"path": str(target.relative_to(LAB_ROOT)), "root": root_name, "nodes": nodes, "content": content}


ALLOWED_COMMANDS = {
    "help": ["help"],
    "pwd": ["pwd"],
    "list": ["list"],
    "python-version": ["python-version"],
    "platform": ["platform"],
    "disk": ["disk"],
    "uptime": ["uptime"],
}


class TerminalCommand(BaseModel):
    command: str


@app.post("/api/terminal")
async def terminal(payload: TerminalCommand):
    command = payload.command.strip().lower()
    if command not in ALLOWED_COMMANDS:
        raise HTTPException(403, "Command not allowed. Use: help, pwd, list, python-version, platform, disk, uptime.")
    if command == "help":
        output = "Available commands:\nhelp\npwd\nlist\npython-version\nplatform\ndisk\nuptime"
    elif command == "pwd":
        output = str(LAB_ROOT)
    elif command == "list":
        output = "\n".join(("DIR  " if p.is_dir() else "FILE ") + p.name for p in sorted(LAB_ROOT.iterdir()))
    elif command == "python-version":
        output = sys.version
    elif command == "platform":
        output = platform.platform()
    elif command == "disk":
        d = psutil.disk_usage(str(LAB_ROOT))
        output = f"Total: {d.total}\nUsed: {d.used}\nFree: {d.free}\nPercent: {d.percent}%"
    else:
        output = f"System uptime: {int(time.time() - psutil.boot_time())} seconds"
    return {"output": output, "command": command}


@app.get("/api/database")
async def database_info():
    with db_connect() as con:
        tables = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        table_info = []
        for row in tables:
            name = row["name"]
            count = con.execute(f'SELECT COUNT(*) AS n FROM "{name}"').fetchone()["n"]
            columns = con.execute(f'PRAGMA table_info("{name}")').fetchall()
            table_info.append({"name": name, "rows": count,
                               "columns": [{"name": c["name"], "type": c["type"]} for c in columns]})
    return {"database": str(DB_PATH.relative_to(LAB_ROOT)), "tables": table_info}


class QueryPayload(BaseModel):
    query: str


@app.post("/api/database/query")
async def database_query(payload: QueryPayload):
    query = payload.query.strip()
    if not query.lower().startswith("select") or ";" in query.rstrip(";"):
        raise HTTPException(403, "Only a single read-only SELECT query is allowed.")
    try:
        with db_connect() as con:
            rows = con.execute(query).fetchmany(100)
            result = [dict(r) for r in rows]
        return {"rows": result, "count": len(result)}
    except sqlite3.Error as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/api-monitor")
async def api_monitor():
    endpoints = [
        {"method": "GET", "path": "/api/health", "description": "Application health"},
        {"method": "GET", "path": "/api/system", "description": "System metrics"},
        {"method": "GET", "path": "/api/network", "description": "Network counters"},
        {"method": "GET", "path": "/api/services", "description": "Local service metadata"},
        {"method": "GET", "path": "/api/traffic", "description": "Captured HTTP requests"},
        {"method": "GET", "path": "/api/database", "description": "SQLite overview"},
    ]
    return {"endpoints": endpoints}


@app.websocket("/ws/live")
async def websocket_live(websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            data = await system_stats()
            net = await network_stats()
            await websocket.send_json({
                "time": utc_now(),
                "cpu": data["cpu_percent"], "ram": data["ram_percent"],
                "disk": data["disk_percent"],
                "send_bps": net["send_bps"], "recv_bps": net["recv_bps"],
            })
            await asyncio.sleep(2)
    except WebSocketDisconnect:
        return


def run():
    import uvicorn
    uvicorn.run("app.main:app", host=HOST, port=PORT, reload=False, access_log=False)
