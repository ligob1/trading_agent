"""HTTP GET (module net) with an on-disk cache, retries and polite pacing per host. Standard library only.

SEC requires a User-Agent naming a person and an email; other sites get a generic one. Pacing keeps SEC well under
its 10 requests a second and Yahoo at about one a second.
"""

import gzip
import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from . import paths

GENERIC_UA = "Mozilla/5.0 (compatible; trading-agent/1.0)"
SEC_HOSTS = ("www.sec.gov", "data.sec.gov", "efts.sec.gov")
MIN_INTERVAL = {"www.sec.gov": 0.15, "data.sec.gov": 0.15, "efts.sec.gov": 0.15,
                "query1.finance.yahoo.com": 1.0, "query2.finance.yahoo.com": 1.0,
                "feeds.finance.yahoo.com": 1.0, "stooq.com": 1.0}


class HttpError(Exception):
    def __init__(self, message, status=None):
        Exception.__init__(self, message)
        self.status = status


class Http:
    def __init__(self, sec_user_agent=None, cache_dir=None, opener=None, sleep=time.sleep,
                 clock=time.monotonic, retries=3, timeout=30):
        self.sec_user_agent = sec_user_agent
        self.cache_dir = cache_dir or os.path.join(paths.CACHE, "http")
        self.opener = opener or urllib.request.urlopen
        self.sleep = sleep
        self.clock = clock
        self.retries = retries
        self.timeout = timeout
        self._last = {}
        self.fetched = 0  # network requests made (for logs and tests)

    def _headers(self, host):
        if host in SEC_HOSTS:
            if not self.sec_user_agent:
                raise HttpError("SEC needs a User-Agent with your name and email: run "
                                "`python3 -m scripts.setup_secrets --only sec`")
            ua = self.sec_user_agent
        else:
            ua = GENERIC_UA
        return {"User-Agent": ua, "Accept-Encoding": "gzip", "Accept": "*/*"}

    def _pace(self, host):
        gap = MIN_INTERVAL.get(host, 0.5)
        last = self._last.get(host)
        if last is not None:
            wait = gap - (self.clock() - last)
            if wait > 0:
                self.sleep(wait)
        self._last[host] = self.clock()

    def cache_path(self, url):
        return os.path.join(self.cache_dir, hashlib.sha256(url.encode("utf-8")).hexdigest()[:32])

    def get(self, url, ttl=None):
        """Bytes at `url`. With ttl (seconds), a cached copy younger than that is returned without a request;
        ttl=float('inf') means "cached forever" (backtest data)."""
        path = self.cache_path(url)
        if ttl is not None and os.path.isfile(path) and time.time() - os.path.getmtime(path) < ttl:
            with open(path, "rb") as fh:
                raw = fh.read()
            return gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
        host = urllib.parse.urlparse(url).netloc
        headers = self._headers(host)
        last_error = None
        for attempt in range(self.retries + 1):
            self._pace(host)
            req = urllib.request.Request(url, headers=headers)
            try:
                with self.opener(req, timeout=self.timeout) as resp:
                    data = resp.read()
                    if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                        data = gzip.decompress(data)
                self.fetched += 1
                break
            except urllib.error.HTTPError as e:
                last_error = HttpError("%s answered HTTP %d for %s" % (host, e.code, url), e.code)
                try:
                    e.close()
                except Exception:
                    pass
                if e.code in (400, 401, 403, 404, 410):
                    raise last_error
            except (urllib.error.URLError, OSError) as e:
                last_error = HttpError("network error for %s: %s" % (url, e))
            if attempt < self.retries:
                self.sleep(min(2 ** attempt * 2, 30))
        else:
            raise last_error
        os.makedirs(self.cache_dir, exist_ok=True)
        tmp = "%s.%d.tmp" % (path, os.getpid())  # two processes sharing the cache never write the same file
        with open(tmp, "wb") as fh:
            fh.write(gzip.compress(data, compresslevel=6))  # SEC company facts shrink about 10x
        os.replace(tmp, path)
        return data

    def get_json(self, url, ttl=None):
        data = self.get(url, ttl)
        try:
            return json.loads(data)  # bytes straight in: one copy fewer of a large document
        except ValueError:
            # a cached error page must not stick around
            try:
                os.unlink(self.cache_path(url))
            except OSError:
                pass
            raise HttpError("not JSON from %s" % url)

    def get_text(self, url, ttl=None):
        return self.get(url, ttl).decode("utf-8", errors="replace")
