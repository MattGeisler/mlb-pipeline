"""Shared HTTP client: retries + a politeness delay between requests.

Both upstream sources are free, unauthenticated and have no published rate
limit — docs/data-sources.md asks us to self-limit to ~1 req/sec rather than
lean on that goodwill.
"""
from __future__ import annotations

import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from mlb_pipeline.config import REQUEST_INTERVAL_SECONDS

_USER_AGENT = "mlb-pipeline/0.1 (personal, non-commercial; contact via github)"

_last_request_at = 0.0


def _throttle() -> None:
    global _last_request_at
    elapsed = time.monotonic() - _last_request_at
    wait = REQUEST_INTERVAL_SECONDS - elapsed
    if wait > 0:
        time.sleep(wait)
    _last_request_at = time.monotonic()


def build_session() -> requests.Session:
    session = requests.Session()
    session.headers["User-Agent"] = _USER_AGENT
    retry = Retry(
        total=5,
        backoff_factor=1.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


_session = build_session()


def get(url: str, **kwargs) -> requests.Response:
    # The Retry adapter mounted on the session only covers failures at
    # request-send time (connection refused, 5xx, etc) - a timeout while
    # streaming the response body (observed live against Savant's /gf,
    # which can hang mid-transfer) surfaces as requests.exceptions.
    # ConnectionError *after* the adapter has already handed back a
    # response, so urllib3's own retry logic never sees it. Retry that
    # case here instead.
    for attempt in range(3):
        _throttle()
        try:
            response = _session.get(url, timeout=30, **kwargs)
            response.raise_for_status()
            return response
        except requests.exceptions.ConnectionError:
            if attempt == 2:
                raise
