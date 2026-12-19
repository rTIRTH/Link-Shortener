"""Unshorten: follow a short link and say where it really leads, without showing the page.

Safe by design (the server is the one that calls the address, so it must be careful):
  * redirects are followed by hand, a few steps, and every step's host is looked up first: an
    address that points into a private network is never called;
  * addresses on the owner's blocklist are never called either;
  * HEAD is asked first (no page is sent back); GET is only the fallback for sites that refuse HEAD,
    and its answer is never read, only its headers;
  * only normal web ports, a small number of steps and a time limit.

Links made on this site are answered from the database (`own`), so no click is counted and a
password-protected, switched-off or expired link never gives its destination away.
"""

import socket
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import httpx

from .linkcheck import REDIRECT_CODES, _addresses, host_blocked

MAX_STEPS = 10  # addresses looked at, in all
REQUEST_TIMEOUT = 4.0  # seconds for one address
BUDGET = 12.0  # seconds, in all
WEB_PORTS = (None, 80, 443, 8080, 8443)
HEAD_REFUSED = (400, 403, 404, 405, 406, 501)  # some sites only know GET: ask again that way
MAX_ADDRESS = 2048
_TRANSPORT: httpx.BaseTransport | None = None  # tests put a fake network here

# The short English notes the page shows (translated by the page; listed in app/i18n.py).
UNSAFE = "This address is on a list of unsafe sites, so we did not open it."
PRIVATE = "This address points inside a private network, so we did not open it."
ODD = "This is not a normal web address, so we did not open it."
MISSING = "We could not find that address. Check that it is typed correctly."
NO_ANSWER = "That site did not answer, so we stopped here."
TOO_SLOW = "This took too long, so we stopped here."
TOO_MANY = "This link redirects too many times, so we stopped after {n} steps."
CIRCLE = "This link goes round in a circle, so we stopped here."
LOCKED = "This link is protected by a password, so its destination is not shown."
OUR_PAGE = "This is a page of this site, not a short link."
NOTES = (UNSAFE, PRIVATE, ODD, MISSING, NO_ANSWER, TOO_SLOW, TOO_MANY, CIRCLE, LOCKED, OUR_PAGE)


@dataclass(frozen=True)
class Step:
    url: str
    code: int | None = None  # what the address answered (None: not asked, or this site's own link)


@dataclass(frozen=True)
class Local:
    """What this site itself says about one of its own addresses (no network call is made)."""

    next_url: str | None = None  # where the short link points
    problem: str = ""  # an English note, when the link cannot be followed


@dataclass
class Trace:
    steps: list[Step] = field(default_factory=list)
    final: str = ""
    problem: str = ""  # one of the notes above, or a message of the site's own (see Local)
    params: dict = field(default_factory=dict)
    can_open: bool = True  # False when the address is unsafe or private: no Open button

    @property
    def redirects(self) -> int:
        return max(0, len(self.steps) - 1)


def _ask(client: httpx.Client, url: str, timeout: float, heard: dict) -> tuple[int, str | None]:
    """(status, where it points). HEAD first, GET (headers only) if refused.

    `heard` is filled by a hook with each answer's headers as they arrive, because httpx itself
    refuses a Location it cannot use (like "javascript:...") before we can look at it.
    """
    code, location = 0, None
    for method in ("HEAD", "GET"):
        heard.clear()
        try:
            with client.stream(method, url, timeout=timeout) as reply:
                code, location = reply.status_code, reply.headers.get("location")
        except (httpx.RemoteProtocolError, httpx.InvalidURL):
            if "code" not in heard:
                raise
            code, location = heard["code"], heard["location"]
        if method == "HEAD" and code in HEAD_REFUSED and not location:
            continue
        break
    return code, location


def trace(url: str, own: Callable[[str], Local | None] | None = None) -> Trace:
    """Follow `url` (already checked with validate_url) and describe every step."""
    result = Trace(final=url)
    seen: set[str] = set()
    started = time.monotonic()
    headers = {"User-Agent": "LinkShortenerUnshorten/1.0 (shows where a short link leads)"}
    heard: dict = {}

    def listen(reply: httpx.Response) -> None:
        heard["code"], heard["location"] = reply.status_code, reply.headers.get("location")

    with httpx.Client(follow_redirects=False, headers=headers, transport=_TRANSPORT,
                      event_hooks={"response": [listen]}) as client:
        for _count in range(MAX_STEPS):
            result.final = url
            parts = urlparse(url)
            host = (parts.hostname or "").lower().rstrip(".")
            try:
                port = parts.port
            except ValueError:
                port = -1
            if parts.scheme not in ("http", "https") or not host or port not in WEB_PORTS:
                result.steps.append(Step(url))
                result.problem, result.can_open = ODD, False
                return result
            if url in seen:
                result.problem = CIRCLE
                return result
            seen.add(url)
            if host_blocked(host):
                result.steps.append(Step(url))
                result.problem, result.can_open = UNSAFE, False
                return result

            local = own(url) if own else None
            if local is not None:
                if local.next_url:
                    result.steps.append(Step(url, 302))
                    url = local.next_url
                    continue
                result.steps.append(Step(url))
                result.problem = local.problem
                return result

            try:
                addresses = _addresses(host)
            except socket.gaierror:
                result.steps.append(Step(url))
                result.problem = MISSING
                return result
            except (OSError, ValueError):  # the name could not be looked up just now
                result.steps.append(Step(url))
                result.problem = NO_ANSWER
                return result
            if not addresses or not all(a.is_global for a in addresses):
                result.steps.append(Step(url))
                result.problem, result.can_open = PRIVATE, False
                return result

            remaining = BUDGET - (time.monotonic() - started)
            if remaining <= 0:
                result.steps.append(Step(url))
                result.problem = TOO_SLOW
                return result
            try:
                code, location = _ask(client, url, min(REQUEST_TIMEOUT, remaining), heard)
            except (httpx.HTTPError, httpx.InvalidURL):
                result.steps.append(Step(url))
                result.problem = NO_ANSWER
                return result

            result.steps.append(Step(url, code))
            if code in REDIRECT_CODES and location:
                following = urljoin(url, location)
                if len(following) > MAX_ADDRESS:
                    result.problem, result.can_open = ODD, False
                    return result
                url = following
                continue
            return result  # a real answer: this is where the link leads
    result.problem, result.params = TOO_MANY, {"n": MAX_STEPS}
    return result
