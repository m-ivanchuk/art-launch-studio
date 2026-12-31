"""Pure-stdlib HTTP, multipart, retry, and .env helpers."""

from __future__ import annotations

import json
import mimetypes
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any


class HttpError(RuntimeError):
    """Structured HTTP error preserving status code and response body."""

    def __init__(self, status: int, url: str, body: str, headers: dict[str, str] | None = None):
        self.status = status
        self.url = url
        self.body = body
        self.headers = headers or {}
        snippet = body[:600].replace("\n", " ")
        super().__init__(f"HTTP {status} for {url}: {snippet}")


def load_dotenv(path: Path) -> None:
    """Load key=value pairs from .env without overriding existing environment variables."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key and key not in os.environ:
            os.environ[key] = val


def env_str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def env_int(name: str, default: int) -> int:
    raw = env_str(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def env_bool(name: str, default: bool = False) -> bool:
    raw = env_str(name).lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def http_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
    form_body: dict[str, Any] | None = None,
    raw_body: bytes | None = None,
    timeout: int = 120,
    retries: int = 2,
    retry_statuses: tuple[int, ...] = (429, 500, 502, 503, 504),
) -> tuple[int, dict[str, str], bytes]:
    """Perform an HTTP request with optional exponential backoff on transient failures."""
    req_headers = {"User-Agent": "Art Project-Publisher/1.0"}
    if headers:
        req_headers.update(headers)

    if params:
        clean_params = {k: str(v) for k, v in params.items() if v is not None}
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{urllib.parse.urlencode(clean_params)}"

    body: bytes | None = raw_body
    if json_body is not None:
        body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json; charset=utf-8")
    elif form_body is not None:
        clean_form = {k: str(v) for k, v in form_body.items() if v is not None}
        body = urllib.parse.urlencode(clean_form).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded; charset=utf-8")

    attempt = 0
    while True:
        attempt += 1
        req = urllib.request.Request(url=url, data=body, headers=req_headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, resp_headers, resp.read()
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            err_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            if exc.code in retry_statuses and attempt <= retries + 1:
                delay = min(30, 2 ** attempt)
                time.sleep(delay)
                continue
            raise HttpError(exc.code, url, err_body, err_headers) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt <= retries + 1:
                delay = min(30, 2 ** attempt)
                time.sleep(delay)
                continue
            raise RuntimeError(f"Network error for {url}: {exc}") from exc


def http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
    form_body: dict[str, Any] | None = None,
    raw_body: bytes | None = None,
    timeout: int = 120,
    retries: int = 2,
) -> dict[str, Any]:
    """Perform an HTTP request and decode a JSON object response."""
    _, _, data = http_request(
        method,
        url,
        headers=headers,
        params=params,
        json_body=json_body,
        form_body=form_body,
        raw_body=raw_body,
        timeout=timeout,
        retries=retries,
    )
    if not data:
        return {}
    return json.loads(data.decode("utf-8"))


def build_multipart_form(
    fields: dict[str, str],
    file_field: str,
    file_path: Path,
    content_type: str | None = None,
) -> tuple[str, bytes]:
    """Build a multipart/form-data payload (suitable for S3/Pinterest video uploads)."""
    boundary = f"----Art ProjectBoundary{uuid.uuid4().hex}"
    parts: list[bytes] = []

    for name, value in fields.items():
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode("utf-8")
        )

    ctype = content_type or mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    parts.append(
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{file_field}"; filename="{file_path.name}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n".encode("utf-8")
    )
    parts.append(file_path.read_bytes())
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


def download_file(url: str, dest: Path, *, timeout: int = 180) -> Path:
    """Stream-download a URL to a local file atomically."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url=url, headers={"User-Agent": "Art Project-Publisher/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, tmp.open("wb") as out:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
    tmp.replace(dest)
    return dest
