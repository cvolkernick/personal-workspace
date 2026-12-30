# Loaded by bland_relay.py into the bland_relay module namespace.
# Do not import this file directly.
# bland-relay access log (#1115). One line per request:
#   access method=<METHOD> route=<route name> status=<code> latency_ms=<n> seat=<seat>
# The route is a fixed name, never the secret path. Query strings (which carry
# phone numbers on caller-context), bodies, headers, and tokens are never read
# into the line. The seat is a label chosen by which configured token matched,
# or "none" / "unmatched".
if __name__ not in ("bland_relay", "__main__"):
    raise RuntimeError("load relay_access.py through bland_relay.py")

_ACCESS_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"})

# Token env -> seat label. Order matters only for reporting the first match.
_ACCESS_TOKEN_SEATS = (
    ("CALLER_FORGET_TOKEN", "grok"),
    ("CALLER_CONTEXT_TOKEN", "bland-caller-context"),
    ("MEETING_CHECK_TOKEN", "bland-meeting-check"),
    ("SEND_TOKEN", "send"),
    ("FWD_TOKEN", "fwd-904"),
    ("RCS_HOOK_TOKEN", "rcs"),
    ("TURO_EMAIL_TOKEN", "turo-email"),
)


def access_route(path):
    """Fixed route name for a request path. Unknown paths are "unknown"."""
    p = (path or "").split("?", 1)[0]
    if p == caller_context.TOOL_ROUTE:
        return "caller-context"
    if p == meeting_check.ROUTE:
        return "meeting-check"
    if p.startswith(MEDIA_ROUTE_PREFIX):
        return "media"
    if p == TURO_EMAIL_PATH:
        return "turo-email"
    for secret, name in (
        (relay_path(), "bland-webhook"),
        (fwd_path(), "fwd-904"),
        (send_path(), "send"),
        (smsgate_path(), "smsgate"),
        (rcs_path(), "rcs"),
        (fc_path(), "first-contact"),
    ):
        if path_is(p, secret):
            return name
    return "unknown"


def _access_presented_tokens(headers):
    got = []
    for name in ("X-Caller-Context-Token", "X-Caller-Forget-Token", "X-Meeting-Check-Token"):
        value = (headers.get(name) or "").strip()
        if value:
            got.append(value)
    value = token_from_headers(headers)
    if value:
        got.append(value)
    return got


def access_seat(headers):
    """Seat label for the request. Never returns or logs a token."""
    try:
        presented = _access_presented_tokens(headers)
    except Exception:  # noqa: BLE001
        return "none"
    if not presented:
        if (headers.get("X-Webhook-Signature") or "").strip():
            return "bland-webhook"
        if (headers.get("X-Signature") or "").strip():
            return "smsgate"
        return "none"
    for value in presented:
        for key, seat in _ACCESS_TOKEN_SEATS:
            if token_ok(value, env(key)):
                return seat
    return "unmatched"


def access_line(method, path, status, latency_ms, headers):
    verb = method if method in _ACCESS_METHODS else "OTHER"
    try:
        route = access_route(path)
    except Exception:  # noqa: BLE001
        route = "unknown"
    try:
        seat = access_seat(headers) if headers is not None else "none"
    except Exception:  # noqa: BLE001
        seat = "none"
    return "access method=%s route=%s status=%s latency_ms=%d seat=%s" % (
        verb, route, status if status else "-", max(0, int(latency_ms)), seat,
    )


class AccessLogMixin:
    """Wraps one request: records status and writes exactly one access line."""

    def handle_one_request(self):
        self._access_started = time.perf_counter()
        self._access_status = 0
        self._access_done = False
        try:
            super().handle_one_request()
        finally:
            self._access_emit()

    def send_response(self, code, message=None):
        self._access_status = code
        super().send_response(code, message)

    def send_response_only(self, code, message=None):
        self._access_status = code
        super().send_response_only(code, message)

    def _access_emit(self):
        if getattr(self, "_access_done", True):
            return
        self._access_done = True
        started = getattr(self, "_access_started", None)
        if started is None:
            return
        try:
            line = access_line(
                getattr(self, "command", "") or "",
                getattr(self, "path", "") or "",
                getattr(self, "_access_status", 0),
                (time.perf_counter() - started) * 1000,
                getattr(self, "headers", None),
            )
            log.info("%s", line)
        except Exception:  # noqa: BLE001 -- logging must never break a request
            pass


class H(AccessLogMixin, H):  # noqa: F811
    pass


class TuroEmailHandler(AccessLogMixin, TuroEmailHandler):  # noqa: F811
    pass
