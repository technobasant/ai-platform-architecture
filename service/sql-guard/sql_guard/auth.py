"""Optional bearer-token identity and a per-principal rate limit for /v1/query.

The tokens file holds one line per principal, `<principal> <sha256 hex of the token>`; blank lines and lines that start
with # are ignored. Only hashes are stored, so the file can sit in a repository or a mounted secret without exposing a
usable token. Make a line with:  printf '%s' "$TOKEN" | shasum -a 256

The principal goes in the request log. It is never a metric label (it is unbounded in principle); refusals are counted
by reason instead (sqlguard_rejections_total{reason}).
"""

import hashlib
import hmac
import math
import re
import time

ANONYMOUS = "anonymous"  # the principal of every request while authentication is off
_PRINCIPAL = re.compile(r"[A-Za-z0-9_.@-]{1,64}")
_SHA256 = re.compile(r"[0-9a-fA-F]{64}")


class AuthError(Exception):
    """A request the guard turns away before the pipeline. `reason` is a REJECTION_REASONS value."""

    def __init__(self, reason, status, message, retry_after=None):
        super().__init__(message)
        self.reason, self.status, self.message, self.retry_after = reason, status, message, retry_after


def load_tokens(path):
    """{sha256 hex: principal}. A malformed line raises ValueError naming the line number, never its content."""
    out = {}
    with open(path) as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) != 2 or not _PRINCIPAL.fullmatch(parts[0]) or not _SHA256.fullmatch(parts[1]):
                raise ValueError(f"{path}:{n}: expected '<principal> <sha256 hex of the token>'")
            digest = parts[1].lower()
            if digest in out:
                raise ValueError(f"{path}:{n}: the same token hash appears twice")
            out[digest] = parts[0]
    if not out:
        raise ValueError(
            f"{path}: no tokens (leave SQLGUARD_TOKENS_FILE unset to run without authentication)"
        )
    return out


class Access:
    """Authentication (when tokens are loaded) and a token bucket per principal (when rate_per_min > 0).

    The bucket holds up to max(1, rate_per_min) requests and refills at rate_per_min / 60 per second. With
    authentication off there is one principal, so the limit is shared by every caller."""

    def __init__(self, tokens=None, rate_per_min=0.0, clock=time.monotonic):
        self.tokens = dict(tokens or {})
        self.rate_per_min = float(rate_per_min)
        self.clock = clock
        self._buckets = {}

    @property
    def auth_enabled(self):
        return bool(self.tokens)

    def principal(self, authorization):
        """The principal for an Authorization header value, or AuthError(unauthorized)."""
        if not self.auth_enabled:
            return ANONYMOUS
        scheme, _, token = (authorization or "").partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            raise AuthError("unauthorized", 401, "a bearer token is required")
        digest = hashlib.sha256(token.encode()).hexdigest()
        found = None
        for known, who in self.tokens.items():  # no early exit: the time does not tell which entry matched
            if hmac.compare_digest(known, digest):
                found = who
        if found is None:
            raise AuthError("unauthorized", 401, "unknown token")
        return found

    def check_rate(self, principal):
        """Takes one request from the principal's bucket, or raises AuthError(rate_limited)."""
        if self.rate_per_min <= 0:
            return
        rate = self.rate_per_min / 60.0
        cap = max(1.0, self.rate_per_min)
        now = self.clock()
        level, last = self._buckets.get(principal, (cap, now))
        level = min(cap, level + (now - last) * rate)
        if level < 1.0:
            self._buckets[principal] = (level, now)
            raise AuthError(
                "rate_limited",
                429,
                "rate limit exceeded",
                retry_after=max(1, math.ceil((1.0 - level) / rate)),
            )
        self._buckets[principal] = (level - 1.0, now)

    def admit(self, authorization):
        """Authenticate, then rate-limit. Returns the principal."""
        who = self.principal(authorization)
        self.check_rate(who)
        return who
