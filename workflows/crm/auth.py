"""Per-seat scopes. write:* does not include delete."""

from __future__ import annotations

from dataclasses import dataclass

# Alexandra cannot create parties or delete. Buzz writes interactions and lead status.
SEAT_SCOPES: dict[str, tuple[str, ...]] = {
    "grok": (
        "read:*",
        "write:party",
        "write:interaction",
        "write:note",
        "write:task",
        "write:status",
        "write:suppression",
        "merge",
        "contact:forget",
    ),
    "alexandra": (
        "read:party",
        "read:vehicle",
        "write:interaction",
        "write:note",
        "write:task",
        "write:lead-status",
    ),
    "buzz": ("read:*", "read:phone", "write:interaction", "write:status"),
    "roadside-pipeline": (
        "read:*",
        "write:party",
        "write:interaction",
        "write:note",
        "write:task",
        "write:status",
        "write:suppression",
    ),
    "chris": ("read:*", "write:*", "delete", "merge"),
    "relay": ("write:interaction", "write:linked-task"),
    "gmail-poller": ("ingest:gmail",),
    "caller-context": ("read:caller-context",),
    # In-process only. No network token can be issued for this seat.
    "retention": ("retention:run",),
}

FORGET_SCOPE = "contact:forget"
RESTRICTED_SEATS = frozenset({"relay", "gmail-poller", "caller-context", "retention"})
INTERNAL_SEATS = frozenset({"retention"})


@dataclass(frozen=True)
class Actor:
    seat: str
    cred_id: str
    scopes: frozenset[str]


class CrmError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def validate_scopes(seat: str, scopes) -> None:
    if seat not in SEAT_SCOPES:
        raise CrmError(400, "unknown seat")
    if FORGET_SCOPE in scopes and seat != "grok":
        raise CrmError(403, "contact:forget is restricted to the grok seat")
    if seat in RESTRICTED_SEATS and not set(scopes) <= set(SEAT_SCOPES[seat]):
        raise CrmError(403, "scope not allowed for this seat")
    if "retention:run" in scopes and seat != "retention":
        raise CrmError(403, "retention:run is in-process only")


def require(actor: Actor | None, scope: str) -> None:
    if actor is None:
        raise CrmError(401, "unauthorized")
    held = actor.scopes
    # Never implied by a wildcard, and only an issued grok credential has it.
    if scope == FORGET_SCOPE:
        if (
            actor.seat == "grok"
            and actor.cred_id not in ("", "in-process")
            and FORGET_SCOPE in held
        ):
            return
        raise CrmError(403, "forbidden")
    if actor.seat in RESTRICTED_SEATS:
        held = held & frozenset(SEAT_SCOPES[actor.seat])
    if scope in held:
        return
    if scope.startswith("read:") and "read:*" in held:
        return
    if scope.startswith("write:") and "write:*" in held:
        return
    if scope == "write:interaction" and actor.seat == "gmail-poller" and "ingest:gmail" in held:
        return
    raise CrmError(403, "forbidden")
