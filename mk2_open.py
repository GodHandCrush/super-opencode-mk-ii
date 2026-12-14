"""Open the loopback UI at the configured local port."""
import http.client
import json
import os
from pathlib import Path

STORE = Path(__file__).resolve().parent / ".job_store"


def open_ui():
    port = int(json.loads((STORE / "ports.json").read_text(encoding="utf-8-sig"))["app"])
    if not 1 <= port <= 65535:
        raise ValueError("invalid port")
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
    try:
        client.request("GET", "/healthz")
        response = client.getresponse()
        if response.status != 200 or json.loads(response.read(256)).get("ok") is not True:
            raise ValueError("service not ready")
    finally:
        client.close()
    os.startfile(f"http://127.0.0.1:{port}/")


if __name__ == "__main__":
    try:
        open_ui()
    except (OSError, ValueError, KeyError, http.client.HTTPException):
        raise SystemExit("请确认 MK-II-Start.cmd 已经启动服务，再重新打开。") from None
