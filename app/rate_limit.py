"""Lightweight in-memory sliding-window rate limiter for public scraping endpoints."""

from __future__ import annotations

import threading
import time
from collections import deque

from fastapi import HTTPException, Request


def get_client_ip(request: Request) -> str:
    """Resolve client IP behind reverse proxies (Render, Railway, Fly.io)."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first = forwarded.split(",", 1)[0].strip()
        if first:
            return first
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class SlidingWindowRateLimiter:
    """Thread-safe per-IP sliding window limiter."""

    def __init__(self, max_requests: int = 20, window_seconds: float = 60.0) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, request: Request) -> None:
        if self.max_requests <= 0:
            return
        ip = get_client_ip(request)
        now = time.monotonic()
        cutoff = now - self.window_seconds

        with self._lock:
            bucket = self._hits.setdefault(ip, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (now - bucket[0])))
                raise HTTPException(
                    status_code=429,
                    detail=f"Rate limit exceeded ({self.max_requests} requests/min). Please wait {retry_after}s and try again.",
                    headers={"Retry-After": str(retry_after)},
                )
            bucket.append(now)

            # Opportunistic cleanup so memory stays bounded
            if len(self._hits) > 2000:
                stale_ips = [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]
                for k in stale_ips:
                    del self._hits[k]
