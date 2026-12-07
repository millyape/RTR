"""Polite HTTP layer shared by all providers.

- per-host token-bucket throttling (min interval between requests)
- on-disk cache with TTL plus conditional requests (ETag / Last-Modified)
- retry with exponential backoff on 429 / 5xx / transport errors, honouring Retry-After
- every live response is stored as an immutable raw snapshot (sha256-addressed, gzip)
- request accounting for resource tracking (spec section 40)
"""
from __future__ import annotations

import gzip
import hashlib
import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import httpx

from rtr.core.provenance import utcnow


class ProviderError(RuntimeError):
    pass


@dataclass
class Response:
    url: str
    status: int
    content: bytes
    fetched_at: str
    sha256: str
    from_cache: bool
    snapshot_path: str | None

    def json(self):
        return json.loads(self.content)

    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")


@dataclass
class HostPolicy:
    min_interval_s: float
    ttl_s: float
    headers: dict[str, str]


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()
        self._clock, self._sleep = clock, sleep

    def wait(self, host: str, min_interval: float) -> float:
        with self._lock:
            now = self._clock()
            last = self._last.get(host)
            delay = 0.0 if last is None else max(0.0, last + min_interval - now)
            if delay:
                self._sleep(delay)
            self._last[host] = self._clock()
            return delay


class HttpClient:
    def __init__(
        self,
        cache_dir: Path,
        raw_dir: Path,
        policies: dict[str, HostPolicy],
        transport: httpx.BaseTransport | None = None,
        offline: bool = False,
        max_retries: int = 4,
        sleep: Callable[[float], None] = time.sleep,
        on_request: Callable[[dict], None] | None = None,
    ):
        self.cache_dir, self.raw_dir = Path(cache_dir), Path(raw_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.policies = policies
        self.offline = offline
        self.max_retries = max_retries
        self._sleep = sleep
        self.limiter = RateLimiter(sleep=sleep)
        self.on_request = on_request
        self.stats = {"requests": 0, "cache_hits": 0, "not_modified": 0, "bytes": 0, "errors": 0}
        self._client = httpx.Client(transport=transport, timeout=30.0, follow_redirects=True)

    def _policy(self, host: str) -> HostPolicy:
        for suffix, pol in self.policies.items():
            if host == suffix or host.endswith("." + suffix):
                return pol
        return HostPolicy(min_interval_s=1.0, ttl_s=3600, headers={})

    def _cache_paths(self, url: str) -> tuple[Path, Path]:
        key = hashlib.sha256(url.encode()).hexdigest()
        return self.cache_dir / f"{key}.bin.gz", self.cache_dir / f"{key}.meta.json"

    def _store_snapshot(self, host: str, content: bytes, sha: str) -> str:
        p = self.raw_dir / host / sha[:2] / f"{sha}.gz"
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_bytes(gzip.compress(content))
            tmp.replace(p)
        return str(p)

    def get(self, url: str, params: dict | None = None, ttl_s: float | None = None,
            headers: dict | None = None) -> Response:
        full = str(httpx.URL(url, params=params)) if params else url
        host = urlparse(full).hostname or ""
        pol = self._policy(host)
        ttl = pol.ttl_s if ttl_s is None else ttl_s
        body_p, meta_p = self._cache_paths(full)
        meta = json.loads(meta_p.read_text()) if meta_p.exists() else None

        if meta and body_p.exists():
            age = time.time() - meta["stored_epoch"]
            if age < ttl or self.offline:
                self.stats["cache_hits"] += 1
                return Response(full, meta["status"], gzip.decompress(body_p.read_bytes()), meta["fetched_at"],
                                meta["sha256"], True, meta.get("snapshot_path"))
        if self.offline:
            raise ProviderError(f"offline and no cached copy of {full}")

        headers = {**pol.headers, **(headers or {})}
        if meta:
            if meta.get("etag"):
                headers["If-None-Match"] = meta["etag"]
            if meta.get("last_modified"):
                headers["If-Modified-Since"] = meta["last_modified"]

        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self.limiter.wait(host, pol.min_interval_s)
            t0 = time.monotonic()
            try:
                r = self._client.get(full, headers=headers)
            except httpx.TransportError as e:
                last_err = e
                self.stats["errors"] += 1
                self._sleep(min(60, 2 ** attempt))
                continue
            self.stats["requests"] += 1
            self._record(host, full, r.status_code, time.monotonic() - t0, len(r.content))
            if r.status_code == 304 and meta and body_p.exists():
                self.stats["not_modified"] += 1
                meta["stored_epoch"] = time.time()
                meta_p.write_text(json.dumps(meta))
                return Response(full, meta["status"], gzip.decompress(body_p.read_bytes()), meta["fetched_at"],
                                meta["sha256"], True, meta.get("snapshot_path"))
            if r.status_code == 429 or r.status_code >= 500:
                self.stats["errors"] += 1
                ra = r.headers.get("Retry-After")
                wait = float(ra) if ra and ra.isdigit() else min(60, 2 ** attempt)
                last_err = ProviderError(f"{r.status_code} from {host}")
                self._sleep(wait)
                continue
            if r.status_code >= 400:
                self.stats["errors"] += 1
                raise ProviderError(f"HTTP {r.status_code} for {full}: {r.text[:200]}")
            content = r.content
            sha = hashlib.sha256(content).hexdigest()
            snap = self._store_snapshot(host, content, sha)
            fetched = utcnow().isoformat()
            self.stats["bytes"] += len(content)
            body_p.write_bytes(gzip.compress(content))
            meta_p.write_text(json.dumps({
                "status": r.status_code, "fetched_at": fetched, "sha256": sha, "stored_epoch": time.time(),
                "etag": r.headers.get("ETag"), "last_modified": r.headers.get("Last-Modified"),
                "snapshot_path": snap,
            }))
            return Response(full, r.status_code, content, fetched, sha, False, snap)
        raise ProviderError(f"giving up on {full}: {last_err}")

    def _record(self, host, url, status, latency, nbytes):
        if self.on_request:
            self.on_request({"host": host, "url": url, "status": status, "latency_s": round(latency, 3),
                             "bytes": nbytes, "ts": utcnow().isoformat()})

    def close(self):
        self._client.close()


def default_policies(sec_user_agent: str | None) -> dict[str, HostPolicy]:
    sec_headers = {"User-Agent": sec_user_agent, "Accept-Encoding": "gzip, deflate"} if sec_user_agent else {}
    generic = {"User-Agent": "RTR-research/0.1 (private, non-commercial)"}
    return {
        # SEC fair access: max 10 req/s; we stay at <=5 req/s.
        "sec.gov": HostPolicy(0.2, 24 * 3600, sec_headers),
        # FRED drops connections for our custom UA (observed 2026-12-07 on the user's Mac); default httpx UA works.
        "stlouisfed.org": HostPolicy(1.0, 12 * 3600, {}),
        "europa.eu": HostPolicy(1.0, 12 * 3600, generic),
        "stooq.com": HostPolicy(2.0, 12 * 3600, generic),
        # Alpha Vantage free tier: 25 requests/day; cache for a day.
        "alphavantage.co": HostPolicy(15.0, 24 * 3600, generic),
        "tiingo.com": HostPolicy(1.0, 12 * 3600, {**generic, "Content-Type": "application/json"}),
    }
