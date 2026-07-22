"""Start the local collection API and Streamlit UI with one command."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx


def build_commands(
    *,
    python: str,
    project_root: Path,
    backend_port: int,
    frontend_port: int,
) -> tuple[list[str], list[str]]:
    backend = [
        python,
        "-m",
        "uvicorn",
        "polymarket_dashboard.cross_market.server:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(backend_port),
    ]
    frontend = [
        python,
        "-m",
        "streamlit",
        "run",
        str(project_root / "src" / "polymarket_dashboard" / "app.py"),
        "--server.address",
        "127.0.0.1",
        "--server.port",
        str(frontend_port),
        "--server.headless",
        "true",
    ]
    return backend, frontend


def _stop(process: Any) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _wait_for_backend(url: str, process: Any, *, timeout_seconds: int = 30) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("cross-market backend exited before becoming healthy")
        try:
            response = httpx.get(f"{url}/health", timeout=1)
            if response.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    raise TimeoutError("cross-market backend did not become healthy within 30 seconds")


def main() -> int:
    project_root = Path(__file__).resolve().parents[3]
    backend_port = int(os.environ.get("CROSS_MARKET_BACKEND_PORT", "8765"))
    frontend_port = int(os.environ.get("CROSS_MARKET_FRONTEND_PORT", "8501"))
    backend_url = f"http://127.0.0.1:{backend_port}"
    backend_command, frontend_command = build_commands(
        python=sys.executable,
        project_root=project_root,
        backend_port=backend_port,
        frontend_port=frontend_port,
    )
    environment = os.environ.copy()
    source_path = str(project_root / "src")
    environment["PYTHONPATH"] = source_path + os.pathsep + environment.get("PYTHONPATH", "")
    environment["CROSS_MARKET_API_URL"] = backend_url

    backend = subprocess.Popen(backend_command, cwd=project_root, env=environment)
    frontend = None
    try:
        _wait_for_backend(backend_url, backend)
        frontend = subprocess.Popen(frontend_command, cwd=project_root, env=environment)
        return frontend.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        if frontend is not None:
            _stop(frontend)
        _stop(backend)


if __name__ == "__main__":
    raise SystemExit(main())
