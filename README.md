# NEBULA 4 DEEP

A local-first server observability lab built with Python, FastAPI, SQLite, and psutil.

## Features

- Real host CPU, memory, disk, uptime, and platform metrics.
- Network interface byte/packet counters and throughput estimates.
- Local TCP/UDP listening socket and connection metadata (subject to OS permissions).
- HTTP request inspector for requests received by the NEBULA application.
- SQLite database browser and read-only SELECT query console.
- API endpoint monitor.
- Lab-root-confined file manager and text editor.
- Restricted diagnostic terminal (no arbitrary shell execution).
- Application event and runtime logs.
- Masked environment configuration viewer.
- XML and sitemap parser.
- 24-hour request retention.

## Important traffic scope note

NEBULA can observe host network counters and local socket metadata for accessible local services. It does **not** transparently capture arbitrary HTTP request bodies from every process, and it does not decrypt HTTPS traffic. Full HTTP request records are captured for traffic that passes through the NEBULA FastAPI middleware. To inspect another local application at HTTP level, add an explicit middleware/plugin to that application or configure it to send telemetry to an authorized collector.

## Requirements

- Python 3.10 or newer
- Windows, macOS, or Linux
- Android can run the project through a Python environment such as Termux, subject to Android process/network permission limits.

## Setup

### Windows PowerShell

```powershell
cd nebula-4-deep
py -3 -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
python run.py
```

If PowerShell blocks activation, use:

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe run.py
```

### Linux / macOS

```bash
cd nebula-4-deep
python3 -m venv venv
source venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env
python run.py
```

### Android / Termux

Install Python in Termux, extract the project into a writable Termux directory, then:

```bash
cd nebula-4-deep
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python run.py
```

## Open dashboard

Visit:

`http://127.0.0.1:8000`

The server binds to loopback by default. It is intentionally not exposed to your LAN.

## Safety notes

- Keep the server bound to `127.0.0.1`.
- Do not expose this dashboard to the public internet.
- The file manager is restricted to this project directory.
- The terminal supports a small fixed command allowlist, not arbitrary shell commands.
- SQL console accepts only one read-only SELECT statement.
- Environment values with names containing `secret`, `token`, `password`, or `key` are masked in the UI.
- Avoid storing real credentials in sample data or screenshots.

## Configuration

Edit `.env`:

```dotenv
NEBULA_NAME=NEBULA 4 DEEP
NEBULA_HOST=127.0.0.1
NEBULA_PORT=8000
NEBULA_RETENTION_HOURS=24
NEBULA_DATA_DIR=data
NEBULA_LOG_DIR=logs
```

## Data

SQLite database: `data/nebula.db`  
Runtime log: `logs/nebula.log`

Request history is automatically pruned to the configured retention period when requests arrive.

## Troubleshooting

- If port 8000 is busy, set `NEBULA_PORT=8001` in `.env`.
- Some process connection details may require elevated OS permissions. NEBULA does not attempt privilege escalation.
- If `psutil.net_connections()` is restricted, network counters and available interface details remain available.

## Author

**Farelouzy**  
GitHub: [@farelouzy-io](https://github.com/farelouzy-io)
Instagram: [@nebula4deep](https://instagram.com/nebula4deep)