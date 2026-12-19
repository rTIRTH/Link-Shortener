"""Unshorten: paste a short link and see where it really goes, without opening the page.

Only for people who are logged in (the server calls other sites for them, so each person has a
small hourly limit). Links made on this site are looked up in the database, not called.
"""
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy.orm import Session

from .. import unshorten
from ..cache import rate_limit
from ..config import settings
from ..database import get_db
from ..deps import require_user
from ..features import require
from ..i18n import get_lang, translate
from ..models import User
from ..resettoken import site_url
from ..templating import render
from ..utils import validate_url
from .redirect import check_window, limit_reached, load_link

router = APIRouter()


def own_hosts(request: Request) -> set[str]:
    """The names this site answers to (so its own links can be read from the database)."""
    names = {urlparse(settings.base_url).hostname, urlparse(site_url(request)).hostname,
             request.url.hostname}
    return {name.lower() for name in names if name}


def local_answer(request: Request, db: Session):
    """A function that says what this site knows about an address of its own (else None)."""
    hosts = own_hosts(request)

    def look(url: str) -> unshorten.Local | None:
        parts = urlparse(url)
        if (parts.hostname or "").lower() not in hosts:
            return None
        pieces = parts.path.rstrip("/").split("/")  # ['', 'username', 'slug']
        if len(pieces) != 3 or not pieces[1] or not pieces[2]:
            return unshorten.Local(problem=unshorten.OUR_PAGE)
        try:
            data = load_link(db, pieces[1], pieces[2])
            check_window(data)
            if data["limit"] and limit_reached(db, data["id"]):
                raise HTTPException(410, "This short link has reached its click limit.")
        except HTTPException as stop:
            return unshorten.Local(problem=str(stop.detail))
        if data["locked"]:
            return unshorten.Local(problem=unshorten.LOCKED)
        return unshorten.Local(next_url=data["url"])

    return look


@router.get("/unshorten")
def unshorten_page(request: Request, user: User = Depends(require_user)):
    return render(request, "unshorten.html", user, typed="", result=None)


@router.post("/unshorten")
def unshorten_run(
    request: Request,
    short_url: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    def again(message: str, status: int):
        return render(request, "unshorten.html", user, status_code=status,
                      typed=short_url[:2048], result=None, error=message)

    try:
        require(user, "unshorten")  # a hand-made form cannot get round a locked feature
        url = validate_url(short_url)
    except ValueError as problem:
        return again(str(problem), 400)
    if not rate_limit(f"unshorten:{user.id}", settings.unshorten_per_hour, 3600,
                      local_fallback=True):
        return again("Too many attempts. Try again later.", 429)

    found = unshorten.trace(url, own=local_answer(request, db))
    lang = get_lang(request)
    return render(
        request, "unshorten.html", user, typed=short_url[:2048],
        result={
            "trace": found,
            "host": (urlparse(found.final).hostname or "").lower(),
            "problem": translate(lang, found.problem, **found.params) if found.problem else "",
        },
    )
