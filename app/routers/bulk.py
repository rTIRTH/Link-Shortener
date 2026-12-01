"""Bulk: pick many links, then edit them all on one page.

The editing page has two parts. At the top, "the same for all": each setting has a "Change this"
box. Below, one card per link with that link's own boxes. What is typed on a card always wins
over the top, so a hand-made change is never overwritten.

Everything is checked before a link is touched. A link that cannot take the new settings is left
exactly as it was and shows the reason on its own card; the others are still saved.
"""
from collections import Counter
from urllib.parse import urlencode, urlparse

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import alerts
from ..cache import cache_delete, rate_limit
from ..database import get_db
from ..deps import require_user
from ..features import require
from ..i18n import get_lang, translate
from ..linkcheck import UNSAFE_MESSAGE, host_blocked
from ..mailer import email_enabled
from ..models import Link, LinkEdit, LinkToggle, User, UsernameAlias, as_utc, utcnow
from ..qr import DEFAULT_BG, DEFAULT_FG, check_colors, parse_color
from ..security import hash_password
from ..tags import clean_tag, parse_tags, prune_tags, set_link_tags, tag_color
from ..templating import flash, render
from ..utils import (
    MAX_BULK,
    parse_click_limit,
    parse_moment,
    parse_preview_message,
    validate_link_password,
    validate_url,
)
from ..utm import split_utm
from .dashboard import cache_key, short_url, tag_chips, user_links

router = APIRouter(prefix="/dashboard/bulk")

SETTINGS = ("password", "start", "end", "limit", "status", "preview", "alerts", "qr")


def forget_links(db: Session, user: User, slugs: list[str]) -> None:
    """Visitors must see the new settings straight away: drop the links from the cache."""
    names = [user.username, *db.scalars(
        select(UsernameAlias.username).where(UsernameAlias.user_id == user.id))]
    for slug in slugs:
        for name in names:
            cache_delete(cache_key(name, slug))


# ---------- the Bulk page: import, and pick the links to edit ----------

@router.get("")
def bulk_page(
    request: Request,
    tag: str = Query(""),
    last: str = Query(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    links = user_links(db, user, archived=False)
    newest = db.scalar(select(func.max(Link.imported_at)).where(Link.user_id == user.id))
    from_last = [x for x in links if newest and x.imported_at
                 and as_utc(x.imported_at) == as_utc(newest)]
    tag_name = "" if last == "1" else clean_tag(tag)
    if last == "1":
        shown = from_last
    elif tag_name:
        shown = [x for x in links if tag_name in {t.name for t in x.tags}]
    else:
        shown = links
    counts = Counter(t.name for link in links for t in link.tags)
    return render(
        request, "bulk.html", user,
        rows=[{"link": x, "short_url": short_url(request, user, x), "tags": tag_chips(x)}
              for x in shown],
        tag_name=tag_name, last_on=last == "1", last_count=len(from_last), max_bulk=MAX_BULK,
        tag_bar=[{"name": n, "count": c, "color": tag_color(n)}
                 for n, c in sorted(counts.items())],
    )


# ---------- the editing page ----------

async def read_form(request: Request):
    """The posted form as it is: the cards' boxes are named per link (url_12, limit_12 ...)."""
    return await request.form()


def _same_second(a, b) -> bool:
    """Times compare to the second: the page shows (and posts back) whole seconds, and an
    untouched 'end of the day' must not count as a change."""
    def cut(value):
        return as_utc(value).replace(microsecond=0) if value else None
    return cut(a) == cut(b)


def _iso(value) -> str:
    return as_utc(value).isoformat(timespec="seconds") if value else ""


def each_rows(request: Request, user: User, links, posted=None, errors=None):
    """What the page shows for each link: its stored settings, or what was typed if it failed."""
    posted, errors = posted or {}, errors or {}
    rows = []
    for link in links:
        typed = posted.get(link.id, {})
        rows.append({
            "link": link, "short_url": short_url(request, user, link),
            "has_password": bool(link.password_hash), "error": errors.get(link.id, ""),
            "url": typed.get("url", link.original_url),
            "start": typed.get("start", _iso(link.starts_at)),
            "end": typed.get("end", _iso(link.expires_at)),
            "limit": typed.get("limit", link.click_limit if link.click_limit is not None else ""),
            "active": typed.get("active", "1" if link.is_active else "0"),
            "tags": typed.get("tags", ", ".join(t.name for t in link.tags)),
            "touched": typed.get("touched", ""),
        })
    return rows


def edit_page(request, user, db, ids, posted=None, errors=None, top=None, top_error="",
              status_code=200):
    links = user_links(db, user, list(ids))
    return render(
        request, "bulk_edit.html", user, status_code=status_code,
        rows=each_rows(request, user, links, posted, errors),
        top=top or {}, top_error=top_error, max_bulk=MAX_BULK, email_ready=email_enabled(),
        qr_fg=DEFAULT_FG, qr_bg=DEFAULT_BG,
    )


def _ids(raw) -> list[int]:
    found = []
    for value in raw:
        if str(value).isdigit() and int(value) not in found:
            found.append(int(value))
    return found[:MAX_BULK]


@router.get("/edit")
def edit_get(
    request: Request,
    ids: list[int] = Query(default=[]),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Several links on one page. A single link goes to its own Edit page, as it always did."""
    links = user_links(db, user, _ids(ids)) if ids else []
    if not links:
        flash(request, "Select at least one link first.", "error")
        return RedirectResponse("/dashboard/bulk", status_code=303)
    if len(links) == 1:
        return RedirectResponse(f"/dashboard/links/{links[0].id}/edit", status_code=303)
    return edit_page(request, user, db, [x.id for x in links])


def read_top(user: User, form) -> dict:
    """Check the 'same for all' settings once. Returns {"on": {...ticked}, <setting>: value}.
    Raises ValueError, and then nothing at all is saved."""
    top = {"on": {name for name in SETTINGS if form.get(f"change_{name}") == "1"}}
    on = top["on"]
    if "password" in on:
        action = form.get("password_action", "set")
        if action == "set":
            top["password"] = hash_password(validate_link_password(form.get("new_password") or ""))
        elif action == "remove":
            top["password"] = None
        else:
            raise ValueError("Unknown password option.")
    if "start" in on:
        top["start"] = parse_moment(form.get("starts_at_utc") or "", form.get("starts_at") or "")
    if "end" in on:
        top["end"] = parse_moment(form.get("expires_at_utc") or "", form.get("expires_at") or "",
                                  end_of_day=True)
    if "start" in on and "end" in on and top["start"] and top["end"] \
            and top["start"] >= top["end"]:
        raise ValueError("The end time must be after the start time.")
    if "limit" in on:
        top["limit"] = parse_click_limit(form.get("click_limit") or "")
        if top["limit"] is not None:  # taking a limit off is always allowed; putting one on is not
            require(user, "click_limit")
    if "status" in on:
        top["status"] = form.get("status", "on") != "off"
    if "preview" in on:
        show = form.get("preview") == "1"
        top["preview"] = (show, parse_preview_message(form.get("preview_message") or "")
                          if show else None)
        if show:
            require(user, "preview")
    if "alerts" in on:
        top["alert_limit"] = form.get("alert_limit") == "1"
        top["alert_expiry"] = form.get("alert_expiry") == "1"
        top["alert_clicks"] = form.get("alert_clicks") or ""
        if top["alert_limit"] or top["alert_expiry"] \
                or alerts.parse_alert_clicks(top["alert_clicks"]) is not None:
            require(user, "alerts")
    if "qr" in on:
        top["qr_reset"] = form.get("qr_action") == "reset"  # back to the plain code: always ok
        if not top["qr_reset"]:
            fg = parse_color(form.get("qr_fg") or DEFAULT_FG)
            bg = parse_color(form.get("qr_bg") or DEFAULT_BG)
            check_colors(fg, bg)
            if (fg, bg) != (DEFAULT_FG, DEFAULT_BG):
                require(user, "qr_style")
            top["qr"] = (fg, bg)
    return top


def read_row(user: User, link, form, own_host: str, top: dict) -> dict:
    """What changes for one link: the top settings, then whatever was typed on its card.

    A field the card says was touched by hand (touched_<id>) keeps the card's value; a field
    that is missing (the page had it switched off) means "leave it". Returns only differences.
    Raises ValueError before anything is touched, so a bad card can be skipped whole.
    """
    i, on, change = link.id, top["on"], {}
    touched = {x for x in (form.get(f"touched_{i}") or "").split(",") if x}

    if f"url_{i}" in form:
        url = (form.get(f"url_{i}") or "").strip()
        if url != link.original_url:
            url = validate_url(url, blocked_hosts=(own_host,))
            if host_blocked(urlparse(url).hostname or ""):
                raise ValueError(UNSAFE_MESSAGE)
            if url != link.original_url:
                if split_utm(url)[1] != split_utm(link.original_url)[1]:
                    require(user, "utm")
                change["url"] = url

    if "password" in on and "password" not in touched:
        if top["password"] is not None or link.password_hash:
            change["password"] = top["password"]
    elif form.get(f"clear_password_{i}") == "1":
        if link.password_hash:
            change["password"] = None
    elif form.get(f"password_{i}"):
        change["password"] = hash_password(validate_link_password(form.get(f"password_{i}")))

    start, end = link.starts_at, link.expires_at
    if "start" in on and "start" not in touched:
        start = top["start"]
    elif f"start_{i}" in form:
        start = parse_moment(form.get(f"start_{i}"), "")
    if not _same_second(start, link.starts_at):
        change["start"] = start
    if "end" in on and "end" not in touched:
        end = top["end"]
    elif f"end_{i}" in form:
        end = parse_moment(form.get(f"end_{i}"), "", end_of_day=True)
    if not _same_second(end, link.expires_at):
        change["end"] = end
    if ("start" in change or "end" in change) and start and end and as_utc(start) >= as_utc(end):
        raise ValueError("The end time must be after the start time.")

    limit = link.click_limit
    if "limit" in on and "limit" not in touched:
        limit = top["limit"]
    elif f"limit_{i}" in form:
        limit = parse_click_limit(form.get(f"limit_{i}"))
    if limit != link.click_limit:
        if limit is not None:
            require(user, "click_limit")
        change["limit"] = limit

    active = link.is_active
    if "status" in on and "active" not in touched:
        active = top["status"]
    elif f"active_{i}" in form:
        active = form.get(f"active_{i}") != "0"
    if active != link.is_active:
        change["active"] = active

    if f"tags_{i}" in form:
        names = parse_tags(form.get(f"tags_{i}"))
        if set(names) != {t.name for t in link.tags}:
            require(user, "tags")
            change["tags"] = names

    # settings that only exist at the top
    if "preview" in on and top["preview"] != (link.preview, link.preview_message):
        change["preview"] = top["preview"]
    if "alerts" in on:
        current = (link.alert_limit, link.alert_expiry, link.alert_clicks)
        wanted = alerts.read_alert_settings(
            top["alert_limit"], top["alert_expiry"], top["alert_clicks"], limit=limit, end=end,
            used=link.click_count, old_clicks=link.alert_clicks,
        )
        if wanted != current:
            change["alerts"] = wanted
    if "qr" in on:
        if top["qr_reset"]:
            if link.qr_fg or link.qr_bg or link.qr_logo:
                change["qr"] = (None, None, True)
        else:
            fg = top["qr"][0] if top["qr"][0] != DEFAULT_FG else None
            bg = top["qr"][1] if top["qr"][1] != DEFAULT_BG else None
            if (fg, bg) != (link.qr_fg, link.qr_bg):
                change["qr"] = (fg, bg, False)
    return change


@router.post("/edit")
def edit_save(
    request: Request,
    form=Depends(read_form),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    ids = _ids(form.getlist("ids"))
    typed_top = {k: form.get(k) for k in form.keys() if not k.endswith(tuple("0123456789"))}
    try:
        require(user, "bulk_edit")
    except ValueError as e:
        flash(request, str(e), "error")
        return RedirectResponse("/dashboard/bulk", status_code=303)
    if not ids:
        flash(request, "Select at least one link first.", "error")
        return RedirectResponse("/dashboard/bulk", status_code=303)
    back = "/dashboard/bulk/edit?" + urlencode([("ids", i) for i in ids])
    if not rate_limit(f"rl:bulk:{user.id}", 10, 60):
        flash(request, "Too many attempts. Try again later.", "error")
        return RedirectResponse(back, status_code=303)

    lang = get_lang(request)
    try:
        top = read_top(user, form)
    except ValueError as e:  # a mistake at the top: nothing is saved, and the page says so
        return edit_page(request, user, db, ids, top=typed_top, top_error=translate(lang, str(e)),
                         status_code=400)

    own_host = request.url.hostname or ""
    changed, errors, posted, done = 0, {}, {}, []
    for link in user_links(db, user, ids):  # only the person's own links can match
        try:
            change = read_row(user, link, form, own_host, top)
            if "tags" in change:  # first: it can still refuse, and nothing is touched yet
                set_link_tags(db, user, link, change["tags"])
                db.flush()
        except ValueError as e:
            errors[link.id] = translate(lang, str(e))
            posted[link.id] = {
                k: form.get(f"{k}_{link.id}")
                for k in ("url", "start", "end", "limit", "active", "tags", "touched")
                if f"{k}_{link.id}" in form
            }
            continue
        if not change:
            continue
        limit = change.get("limit", link.click_limit)
        alert = change.get("alerts", (link.alert_limit, link.alert_expiry, link.alert_clicks))
        alerts.apply_alert_settings(  # a new limit or end time arms its alert again
            link, *alert, limit_changed="limit" in change, end_changed="end" in change,
        )
        if "url" in change:  # remember where it used to go (shown in the activity log)
            link.edits.append(LinkEdit(old_url=link.original_url, new_url=change["url"]))
            link.original_url = change["url"]
        if "password" in change:
            link.password_hash = change["password"]
        if "start" in change:
            link.starts_at = change["start"]
        if "end" in change:
            link.expires_at = change["end"]
        if "limit" in change:  # a new limit starts afresh
            link.limit_reached_at = None
            if limit is not None and link.click_count >= limit:
                link.limit_reached_at = utcnow()
            link.click_limit = limit
        if "active" in change:
            link.is_active = change["active"]
            link.toggles.append(LinkToggle(active=link.is_active))
        if "preview" in change:
            link.preview, link.preview_message = change["preview"]
        if "qr" in change:
            link.qr_fg, link.qr_bg, reset = change["qr"]
            if reset:
                link.qr_logo = None
        changed += 1
        done.append(link.slug)
    db.flush()
    prune_tags(db, user)
    db.commit()
    forget_links(db, user, done)

    if changed:
        flash(request, "Saved {n} link(s).", "success", n=changed)
    else:
        flash(request, "Nothing was changed.", "warn")
    if not errors:
        return RedirectResponse(back, status_code=303)  # a clean page, showing what was saved
    flash(request, "{n} link(s) were not saved. The reason is written on each one below.",
          "warn", n=len(errors))
    return edit_page(request, user, db, ids, posted=posted, errors=errors, top=typed_top,
                     status_code=400)
