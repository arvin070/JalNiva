"""Outbound HTTP with an on-disk response cache.

Cached responses are keyed by method + URL + query + body and reused within a TTL, so
repeated requests for the same tile or query don't hit the provider again.
"""

import hashlib
import ipaddress
import json
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.core.config import Settings
from app.core.exceptions import AppError, ValidationAppError

USER_AGENT = "JALNIVA/0.1 (water-conservation decision-support prototype; httpx)"


class SourceUnavailableError(AppError):
    status_code = 502
    code = "source_unavailable"


def default_client(settings: Settings) -> httpx.Client:
    return httpx.Client(timeout=settings.http_timeout_s, follow_redirects=True,
                        headers={"User-Agent": USER_AGENT})


# Replaced in tests with a client backed by httpx.MockTransport.
client_factory: Callable[[Settings], httpx.Client] = default_client


@dataclass
class Fetched:
    path: Path
    url: str
    status: int
    content_type: str | None
    fetched_at: float
    cache_hit: bool


def fetch(client: httpx.Client, cache_dir: Path, method: str, url: str, *,
          params: dict | None = None, data: dict | None = None, headers: dict | None = None,
          ttl_s: int = 86400, allow_404: bool = False) -> Fetched | None:
    key_src = json.dumps([method, url, params, data], sort_keys=True, default=str)
    key = hashlib.sha256(key_src.encode()).hexdigest()
    body, meta_path = cache_dir / f"{key}.bin", cache_dir / f"{key}.json"
    if body.exists() and meta_path.exists():
        meta = json.loads(meta_path.read_text())
        if time.time() - meta["fetched_at"] < ttl_s:
            return Fetched(body, meta["url"], meta["status"], meta.get("content_type"),
                           meta["fetched_at"], cache_hit=True)
    try:
        with client.stream(method, url, params=params, data=data, headers=headers) as r:
            if r.status_code == 404 and allow_404:
                return None
            if r.status_code >= 400:
                r.read()
                raise SourceUnavailableError(
                    f"{urlparse(url).netloc} answered HTTP {r.status_code}",
                    details={"url": str(r.url), "body": r.text[:500]})
            tmp = body.with_suffix(".part")
            with open(tmp, "wb") as fh:
                for chunk in r.iter_bytes():
                    fh.write(chunk)
            tmp.replace(body)
            meta = {"url": str(r.url), "status": r.status_code,
                    "content_type": r.headers.get("content-type"), "fetched_at": time.time()}
    except httpx.HTTPError as exc:
        raise SourceUnavailableError(f"Request to {urlparse(url).netloc} failed: {exc}") from exc
    meta_path.write_text(json.dumps(meta))
    return Fetched(body, meta["url"], meta["status"], meta["content_type"], meta["fetched_at"],
                   cache_hit=False)


def check_public_https(url: str, allowed_hosts: set[str]) -> str:
    """Guard for user-supplied URLs: https, allow-listed host, and not a private address."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        raise ValidationAppError("Only https:// URLs are accepted")
    if not any(host == h or host.endswith("." + h) for h in allowed_hosts):
        raise ValidationAppError(f"Host {host} is not in this source's authorised host list")
    try:
        for info in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                raise ValidationAppError("URL resolves to a non-public address")
    except socket.gaierror as exc:
        raise ValidationAppError(f"Cannot resolve {host}") from exc
    return host
