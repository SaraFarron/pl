import threading
import time
from collections import deque

from fastapi import HTTPException, Request

from app.core.i18n import gettext as _

# Attempts allowed and the window in seconds. A scope counts per client address, and
# per email when the route has one. Codes count too, so no one can flood a mailbox.
POLICIES: dict[str, tuple[tuple[int, int], tuple[int, int] | None]] = {
    "sign_in": ((30, 15 * 60), (10, 15 * 60)),
    "sign_up": ((10, 60 * 60), None),
    "code": ((20, 60 * 60), (5, 60 * 60)),
    # Verification and password reset codes are guessed here.
    "confirm": ((30, 15 * 60), (10, 15 * 60)),
}
MAX_WINDOW = 60 * 60
SWEEP_SECONDS = 60


class RateLimited(HTTPException):
    def __init__(self, retry_after: int) -> None:
        super().__init__(
            status_code=429,
            detail=_("Too many attempts. Wait a few minutes and try again."),
            headers={"Retry-After": str(retry_after)},
        )


class RateLimiter:
    """A sliding window counter. It lives in this process, so a restart clears it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._attempts: dict[str, deque[float]] = {}
        self._swept_at = 0.0

    def hit(self, key: str, limit: int, window: int) -> None:
        now = time.monotonic()
        with self._lock:
            if now - self._swept_at >= SWEEP_SECONDS:
                self._sweep(now)
            attempts = self._attempts.setdefault(key, deque())
            while attempts and now - attempts[0] >= window:
                attempts.popleft()
            if len(attempts) >= limit:
                raise RateLimited(retry_after=max(1, int(window - (now - attempts[0]))))
            attempts.append(now)

    def reset(self) -> None:
        with self._lock:
            self._attempts.clear()

    def _sweep(self, now: float) -> None:
        # Forget keys with no attempt in the longest window, so memory stays bounded.
        self._attempts = {
            key: attempts
            for key, attempts in self._attempts.items()
            if attempts and now - attempts[-1] < MAX_WINDOW
        }
        self._swept_at = now


limiter = RateLimiter()


def client_ip(request: Request) -> str:
    # Caddy appends the address it saw to X-Forwarded-For. The last entry is the client.
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def throttle(request: Request, scope: str, email: str | None = None) -> None:
    """Count one attempt. Raise RateLimited when the address or email is over."""
    (ip_limit, ip_window), email_policy = POLICIES[scope]
    limiter.hit(f"{scope}:ip:{client_ip(request)}", ip_limit, ip_window)
    if email is not None and email_policy is not None:
        limiter.hit(f"{scope}:email:{email}", *email_policy)
