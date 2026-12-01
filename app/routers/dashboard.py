import csv
import io
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload, undefer

from .. import alerts
from ..activity import day_state, day_window, link_events, local_date, visitor_timezone
from ..cache import cache_delete, rate_limit
from ..charts import chart_set, donut_svg, heatmap_svg
from ..config import settings
from ..database import get_db
from ..deps import require_user
from ..features import can, require
from ..i18n import format_date, get_lang, native_digits, translate
from ..importer import MAX_IMPORT_BYTES, TEMPLATE_ROWS, import_links, read_rows
from ..insights import audience, weekday_name
from ..linkcheck import NO_ANSWER_MESSAGE, UNSAFE_MESSAGE, check_destination
from ..mailer import email_enabled
from ..models import (
    Click,
    Link,
    LinkEdit,
    LinkToggle,
    Tag,
    User,
    UsernameAlias,
    as_utc,
    link_tags,
    utcnow,
)
from ..qr import (
    DEFAULT_BG,
    DEFAULT_FG,
    MAX_LOGO_BYTES,
    QrStyle,
    check_colors,
    parse_color,
    png_bytes,
    process_logo,
    svg_text,
)
from ..resettoken import site_url
from ..security import hash_password
from ..tags import (
    MAX_TAGS_PER_LINK,
    clean_tag,
    parse_tags,
    prune_tags,
    set_link_tags,
    tag_color,
)
from ..templating import flash, render
from ..utils import (
    MAX_BULK,
    csv_safe,
    generate_slug,
    parse_click_limit,
    parse_moment,
    parse_preview_message,
    validate_link_password,
    validate_slug,
    validate_url,
)
from ..utm import UTM_KEYS, clean_value, merge, split_utm, with_utm

router = APIRouter(prefix="/dashboard")

def digits_in(lang: str):
    """A function that writes a number in the page language's digits (for chart labels)."""
    def write(value) -> str:
        return native_digits(lang, value)
    return write


MAX_COMPARE = 8  # how many links can share one graph
LOG_DAYS = 30  # how many days the activity log shows
AUDIENCE_RANGES = (7, 30, 90, 365)  # the choices on the audience switch (days)
DEFAULT_RANGE = 30
# Colour-blind-friendly palette (Okabe-Ito); one colour per compared link.
COMPARE_COLORS = [
    "#0072B2", "#E69F00", "#009E73", "#D55E00", "#CC79A7", "#56B4E9", "#F0E442", "#999999",
]


def cache_key(username: str, slug: str) -> str:
    return f"link:{username}:{slug}"


def forget_link(db: Session, user: User, slug: str) -> None:
    """Remove a link from the Redis cache under the current AND previous usernames."""
    old = db.scalars(select(UsernameAlias.username).where(UsernameAlias.user_id == user.id))
    for name in [user.username, *old]:
        cache_delete(cache_key(name, slug))


def schedule_status(link: Link, now: datetime | None = None) -> str:
    """What the schedule alone says: 'expired', 'scheduled' (not started yet) or 'active'."""
    now = now or utcnow()
    if link.expires_at and as_utc(link.expires_at) <= now:
        return "expired"
    if link.starts_at and as_utc(link.starts_at) > now:
        return "scheduled"
    return "active"


def limit_used_up(link: Link) -> bool:
    limit = getattr(link, "click_limit", None)
    return limit is not None and link.click_count >= limit


def link_status(link: Link, now: datetime | None = None) -> str:
    """'inactive' (switched off), else expired / scheduled, 'limit' (no clicks left) or active."""
    if not link.is_active:
        return "inactive"
    status = schedule_status(link, now)
    return "limit" if status == "active" and limit_used_up(link) else status


def read_schedule(starts_at: str, starts_at_utc: str, expires_at: str, expires_at_utc: str):
    """Parse the start/end form fields. Raises ValueError with a friendly message."""
    start = parse_moment(starts_at_utc, starts_at)
    end = parse_moment(expires_at_utc, expires_at, end_of_day=True)
    if start and end and start >= end:
        raise ValueError("The end time must be after the start time.")
    return start, end


def read_settings(
    link: Link, starts_at: str, starts_at_utc: str, expires_at: str, expires_at_utc: str,
    password_action: str, new_password: str,
):
    """Schedule + password choice from a form -> (start, end, new_password_hash)."""
    start, end = read_schedule(starts_at, starts_at_utc, expires_at, expires_at_utc)
    if password_action == "set":
        new_hash = hash_password(validate_link_password(new_password))
    elif password_action == "remove":
        new_hash = None
    elif password_action == "keep":
        new_hash = link.password_hash
    else:
        raise ValueError("Unknown password option.")
    return start, end, new_hash


def short_url(request: Request, user: User, link: Link) -> str:
    base = settings.base_url or str(request.base_url).rstrip("/")
    return f"{base}/{user.username}/{link.slug}"


def user_links(
    db: Session, user: User, ids: list[int] | None = None, *, archived: bool | None = None,
    with_logos: bool = False,
) -> list[Link]:
    """The user's links, newest first. archived: True = only archived, False = hide archived."""
    stmt = (
        select(Link).where(Link.user_id == user.id).order_by(Link.created_at.desc())
        .options(selectinload(Link.tags))
    )
    if with_logos:  # the QR logos are big, so they are only loaded when they are needed
        stmt = stmt.options(undefer(Link.qr_logo))
    if ids:
        stmt = stmt.where(Link.id.in_(ids))
    if archived is True:
        stmt = stmt.where(Link.archived_at.is_not(None))
    elif archived is False:
        stmt = stmt.where(Link.archived_at.is_(None))
    return list(db.scalars(stmt))


def tag_chips(link: Link) -> list[dict]:
    return [{"name": t.name, "color": tag_color(t.name)} for t in link.tags]


def limit_reached_at(link: Link):
    """When the link used its last click (only known for limits reached since this was recorded)."""
    return link.limit_reached_at if limit_used_up(link) else None


SVG_HEADERS = {  # an SVG opened on its own page must never be able to run anything
    "Content-Security-Policy": "default-src 'none'; img-src data:; style-src 'unsafe-inline'",
    "X-Content-Type-Options": "nosniff",
}


def qr_file(text: str, style: QrStyle, fmt: str) -> tuple[bytes, str]:
    """(file contents, media type) of a QR code in "png" or "svg"."""
    if fmt == "svg":
        return svg_text(text, style).encode("utf-8"), "image/svg+xml"
    return png_bytes(text, style), "image/png"


@router.get("")
def dashboard(
    request: Request,
    background: BackgroundTasks,
    tag: str = Query(""),
    view: str = Query(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    # A visit is a good moment to send "your link ends soon" emails that are due (at most every
    # ten minutes, after the page is sent).
    background.add_task(alerts.maybe_sweep, request.app.state.session_factory, site_url(request))
    show_archived = view == "archived" and can(user, "archive")
    shown = user_links(db, user, archived=show_archived)
    tag_name = clean_tag(tag)
    tag_counts = Counter(t.name for link in shown for t in link.tags)
    links = [x for x in shown if tag_name in {t.name for t in x.tags}] if tag_name else shown
    rows = [
        {
            "link": link,
            "short_url": short_url(request, user, link),
            "status": link_status(link),
            "schedule": schedule_status(link),
            "locked": bool(link.password_hash),
            "tags": tag_chips(link),
        }
        for link in links
    ]
    archived_total = db.scalar(
        select(func.count()).select_from(Link).where(
            Link.user_id == user.id, Link.archived_at.is_not(None)
        )
    )
    all_total = db.scalar(select(func.count()).select_from(Link).where(Link.user_id == user.id))
    return render(
        request, "dashboard.html", user,
        rows=rows, total_clicks=sum(link.click_count for link in links),
        max_compare=MAX_COMPARE, show_archived=show_archived,
        archived_total=archived_total, active_total=all_total - archived_total,
        tag_name=tag_name,
        tag_bar=[
            {"name": n, "count": c, "color": tag_color(n)} for n, c in sorted(tag_counts.items())
        ],
        all_tags=[{"name": t.name, "color": tag_color(t.name)} for t in user.tags],
        email_ready=email_enabled(), bulk_max=MAX_BULK,
    )


@router.post("/links")
def create_link(
    request: Request,
    original_url: str = Form(...),
    slug: str = Form(""),
    starts_at: str = Form(""),
    starts_at_utc: str = Form(""),
    expires_at: str = Form(""),
    expires_at_utc: str = Form(""),
    link_password: str = Form(""),
    click_limit: str = Form(""),
    tags: str = Form(""),
    utm_source: str = Form(""),
    utm_medium: str = Form(""),
    utm_campaign: str = Form(""),
    preview: str = Form(""),
    preview_message: str = Form(""),
    alert_limit: str = Form(""),
    alert_expiry: str = Form(""),
    alert_clicks: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    def back(message: str, **params):
        flash(request, message, "error", **params)
        return RedirectResponse("/dashboard", status_code=303)

    if not rate_limit(f"rl:create:{user.id}", 30, 60):
        return back("You're creating links too quickly. Wait a minute.")
    try:
        url = validate_url(original_url, blocked_hosts=(request.url.hostname or "",))
        boxes = {
            "utm_source": clean_value(utm_source), "utm_medium": clean_value(utm_medium),
            "utm_campaign": clean_value(utm_campaign),
        }
        clean, campaign = merge(url, boxes)
        if campaign:
            require(user, "utm")
            url = validate_url(
                with_utm(clean, campaign), blocked_hosts=(request.url.hostname or "",)
            )
        show_preview = preview == "1"
        note = parse_preview_message(preview_message) if show_preview else None
        if show_preview:
            require(user, "preview")
    except ValueError as e:
        return back(str(e))
    destination = check_destination(url)
    if destination.verdict == "blocked":
        return back(UNSAFE_MESSAGE)

    try:
        start, end = read_schedule(starts_at, starts_at_utc, expires_at, expires_at_utc)
        if end and end <= utcnow():
            raise ValueError("The end time must be in the future.")
        pw_hash = hash_password(validate_link_password(link_password)) if link_password else None
        limit = parse_click_limit(click_limit)
        names = parse_tags(tags)
        if limit is not None:
            require(user, "click_limit")
        if names:
            require(user, "tags")
        alert = alerts.read_alert_settings(
            alert_limit == "1", alert_expiry == "1", alert_clicks, limit=limit, end=end, used=0,
        )
        if any(alert):
            require(user, "alerts")
    except ValueError as e:
        return back(str(e))

    custom = slug.strip()
    if custom:
        try:
            slug_value = validate_slug(custom)
        except ValueError as e:
            return back(str(e))
        taken = db.scalar(select(Link.id).where(Link.user_id == user.id, Link.slug == slug_value))
        if taken:
            return back("You already have a link called '{slug}'.", slug=slug_value)
    else:
        for _ in range(10):  # retry on the (very unlikely) collision
            slug_value = generate_slug()
            exists = db.scalar(
                select(Link.id).where(Link.user_id == user.id, Link.slug == slug_value)
            )
            if not exists:
                break
        else:
            return back("Could not generate a unique code. Try again.")

    link = Link(
        user_id=user.id,
        slug=slug_value,
        original_url=url,
        starts_at=start,
        expires_at=end,
        password_hash=pw_hash,
        click_limit=limit,
        preview=show_preview,
        preview_message=note,
        alert_limit=alert[0],
        alert_expiry=alert[1],
        alert_clicks=alert[2],
    )
    try:
        set_link_tags(db, user, link, names)
    except ValueError as e:
        db.rollback()
        return back(str(e))
    db.add(link)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return back("That alias was just taken. Try another.")
    flash(request, "Created {url}", "success", url=short_url(request, user, link))
    if destination.verdict == "unreachable":
        flash(request, NO_ANSWER_MESSAGE, "warn")
    return RedirectResponse("/dashboard", status_code=303)


@router.post("/links/bulk-delete")
def bulk_delete(
    request: Request,
    ids: list[int] = Form(default=[]),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not ids:
        flash(request, "Select at least one link first.", "error")
        return RedirectResponse("/dashboard", status_code=303)
    links = user_links(db, user, ids)  # only the user's own links can match
    for link in links:
        forget_link(db, user, link.slug)
        db.delete(link)
    db.flush()
    prune_tags(db, user)
    db.commit()
    flash(request, "Deleted {n} link(s).", "success", n=len(links))
    return RedirectResponse("/dashboard", status_code=303)


@router.post("/links/archive")
def bulk_archive(
    request: Request,
    ids: list[int] = Form(default=[]),
    action: str = Form("archive"),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Toolbar "Archive" / "Restore": hide links from the list (or bring them back)."""
    try:
        require(user, "archive")
    except ValueError as e:
        flash(request, str(e), "error")
        return RedirectResponse("/dashboard", status_code=303)
    if not ids:
        flash(request, "Select at least one link first.", "error")
        return RedirectResponse("/dashboard", status_code=303)
    restore = action == "restore"
    links = user_links(db, user, ids)
    for link in links:
        link.archived_at = None if restore else utcnow()
    db.commit()
    if restore:
        flash(request, "Restored {n} link(s).", "success", n=len(links))
        return RedirectResponse("/dashboard", status_code=303)
    flash(request, "Archived {n} link(s). They are hidden from your list but still work.",
          "success", n=len(links))
    return RedirectResponse("/dashboard", status_code=303)


@router.post("/links/tags")
def bulk_tags(
    request: Request,
    ids: list[int] = Form(default=[]),
    bulk_tags: str = Form(""),
    action: str = Form("add"),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Toolbar "Tag selected": put tags on several links at once, or take them off again."""
    def back(message: str, kind: str = "error", **params):
        flash(request, message, kind, **params)
        return RedirectResponse("/dashboard", status_code=303)

    try:
        require(user, "tags")
    except ValueError as e:
        return back(str(e))
    if not ids:
        return back("Select at least one link first.")
    try:
        names = parse_tags(bulk_tags)
    except ValueError as e:
        return back(str(e))
    if not names:
        return back("Type at least one tag first.")
    links = user_links(db, user, ids)  # only the user's own links can match

    if action == "remove":
        for link in links:
            link.tags = [t for t in link.tags if t.name not in names]
        db.flush()
        prune_tags(db, user)
        db.commit()
        return back("Tags removed from {n} link(s).", "success", n=len(links))

    skipped = 0
    try:
        for link in links:
            wanted = [t.name for t in link.tags]
            wanted += [n for n in names if n not in wanted]
            if len(wanted) > MAX_TAGS_PER_LINK:  # that link is full: leave it as it is
                skipped += 1
                continue
            set_link_tags(db, user, link, wanted)
            db.flush()  # the next link must see the tags just made
    except ValueError as e:
        db.rollback()
        return back(str(e))
    db.commit()
    if len(links) > skipped:
        flash(request, "Tags added to {n} link(s).", "success", n=len(links) - skipped)
    if skipped:
        flash(request, "{n} link(s) already have 5 tags, so they were skipped.", "warn", n=skipped)
    return RedirectResponse("/dashboard", status_code=303)


def free_copy_slug(db: Session, user: User, slug: str) -> str | None:
    """'promo' -> 'promo-copy', then 'promo-copy2' ... (a random code if those are all used)."""
    stem = slug[:25]  # room for '-copy49' inside the 32 characters a slug may have
    candidates = [f"{stem}-copy"] + [f"{stem}-copy{n}" for n in range(2, 50)]
    candidates += [generate_slug() for _ in range(5)]
    taken = set(db.scalars(select(Link.slug).where(Link.user_id == user.id)))
    return next((c for c in candidates if c not in taken), None)


def make_copy(request: Request, db: Session, user: User, link_id: int):
    """A new link with the same destination and settings as an old one: no clicks, no history."""
    source = get_owned_link(db, user, link_id)  # somebody else's link is simply "not found"
    if not rate_limit(f"rl:create:{user.id}", 30, 60):
        flash(request, "You're creating links too quickly. Wait a minute.", "error")
        return RedirectResponse("/dashboard", status_code=303)
    slug = free_copy_slug(db, user, source.slug)
    if slug is None:
        flash(request, "Could not generate a unique code. Try again.", "error")
        return RedirectResponse("/dashboard", status_code=303)

    keep_limit, keep_preview = can(user, "click_limit"), can(user, "preview")
    keep_qr, keep_alerts = can(user, "qr_style"), can(user, "alerts")
    copy = Link(
        user_id=user.id, slug=slug, original_url=source.original_url,
        starts_at=source.starts_at, expires_at=source.expires_at,
        password_hash=source.password_hash,
        click_limit=source.click_limit if keep_limit else None,
        preview=source.preview and keep_preview,
        preview_message=source.preview_message if keep_preview and source.preview else None,
        qr_fg=source.qr_fg if keep_qr else None, qr_bg=source.qr_bg if keep_qr else None,
        qr_logo=source.qr_logo if keep_qr else None,
        # alerts are copied armed, as new ones: nothing has been sent for the copy yet
        alert_limit=source.alert_limit and keep_alerts and keep_limit,
        alert_expiry=source.alert_expiry and keep_alerts,
        alert_clicks=source.alert_clicks if keep_alerts else None,
    )
    try:
        set_link_tags(db, user, copy, [t.name for t in source.tags] if can(user, "tags") else [])
    except ValueError as e:
        db.rollback()
        flash(request, str(e), "error")
        return RedirectResponse("/dashboard", status_code=303)
    db.add(copy)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        flash(request, "That alias was just taken. Try another.", "error")
        return RedirectResponse("/dashboard", status_code=303)
    flash(request, "Link duplicated as {slug}. Change what you like below.", "success", slug=slug)
    return RedirectResponse(f"/dashboard/links/{copy.id}/edit", status_code=303)


@router.post("/links/duplicate")
def duplicate_selected(
    request: Request,
    ids: list[int] = Form(default=[]),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Toolbar "Duplicate": only works when exactly one link is selected."""
    unique = list(dict.fromkeys(ids))
    if len(unique) != 1:
        flash(request, "Select exactly one link to duplicate.", "error")
        return RedirectResponse("/dashboard", status_code=303)
    return make_copy(request, db, user, unique[0])


@router.post("/links/{link_id}/duplicate")
def duplicate_one(
    request: Request, link_id: int,
    user: User = Depends(require_user), db: Session = Depends(get_db),
):
    """Edit page button."""
    return make_copy(request, db, user, link_id)


@router.get("/links/import")
def import_page(request: Request, user: User = Depends(require_user)):
    return render(request, "import_links.html", user, result=None, error=None)


@router.get("/links/import-template.csv")
def import_template(user: User = Depends(require_user)):
    buf = io.StringIO()
    csv.writer(buf).writerows(TEMPLATE_ROWS)
    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="link-shortener-import-sample.csv"'},
    )


@router.post("/links/import")
def import_run(
    request: Request,
    file: UploadFile | None = File(None),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    lang = get_lang(request)

    def show(status_code: int = 200, **context):
        context.setdefault("result", None)
        context.setdefault("error", None)
        return render(request, "import_links.html", user, status_code=status_code, **context)

    try:
        require(user, "csv_import")
    except ValueError as e:
        return show(403, error=translate(lang, str(e)))
    if not rate_limit(f"rl:import:{user.id}", 5, 60):
        return show(429, error=translate(lang, "You're importing too quickly. Wait a minute."))
    if file is None or not file.filename:
        return show(400, error=translate(lang, "Choose a CSV file first."))
    try:
        rows = read_rows(file.file.read(MAX_IMPORT_BYTES + 1))
    except ValueError as e:
        return show(400, error=translate(lang, str(e)))
    return show(result=import_links(db, user, rows, lang, request.url.hostname or ""))


@router.get("/links/export.csv")
def export_csv(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "short_url", "slug", "original_url", "clicks", "created_at",
        "starts_at", "expires_at", "password_protected", "active",
        "click_limit", "archived", "tags",
    ])
    for link in user_links(db, user):
        writer.writerow([
            short_url(request, user, link),
            csv_safe(link.slug),
            csv_safe(link.original_url),
            link.click_count,
            as_utc(link.created_at).isoformat(),
            as_utc(link.starts_at).isoformat() if link.starts_at else "",
            as_utc(link.expires_at).isoformat() if link.expires_at else "",
            "yes" if link.password_hash else "no",
            "yes" if link.is_active else "no",
            link.click_limit or "",
            "yes" if link.archived_at else "no",
            csv_safe(", ".join(t.name for t in link.tags)),
        ])
    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="link-shortener-links.csv"'},
    )


@router.get("/links/qr.zip")
def qr_zip(
    request: Request,
    ids: list[int] = Query(default=[]),
    format: str = Query("png"),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    fmt = "svg" if format == "svg" else "png"
    links = user_links(
        db, user, ids or None, archived=None if ids else False, with_logos=True
    )  # none picked = all the links you see
    if not links:
        raise HTTPException(404, "No links to download.")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for link in links:
            data, _kind = qr_file(short_url(request, user, link), QrStyle.of(link), fmt)
            zf.writestr(f"{link.slug}.{fmt}", data)
    return Response(
        buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="link-shortener-qr-codes.zip"'},
    )


def get_owned_link(db: Session, user: User, link_id: int) -> Link:
    link = db.scalar(select(Link).where(Link.id == link_id, Link.user_id == user.id))
    if not link:
        raise HTTPException(404, "Link not found.")
    return link


@router.get("/links/{link_id}/qr.png")
def qr_single(
    request: Request, link_id: int, download: bool = Query(False),
    user: User = Depends(require_user), db: Session = Depends(get_db),
):
    link = get_owned_link(db, user, link_id)
    headers = {}
    if download:  # the dashboard button: save the file instead of showing it
        headers["Content-Disposition"] = f'attachment; filename="{link.slug}-qr.png"'
    data, kind = qr_file(short_url(request, user, link), QrStyle.of(link), "png")
    return Response(data, media_type=kind, headers=headers)


@router.get("/links/{link_id}/qr.svg")
def qr_single_svg(
    request: Request, link_id: int, download: bool = Query(False),
    user: User = Depends(require_user), db: Session = Depends(get_db),
):
    """The same QR code as a vector picture: sharp at any size, good for printing."""
    link = get_owned_link(db, user, link_id)
    headers = dict(SVG_HEADERS)
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{link.slug}-qr.svg"'
    data, kind = qr_file(short_url(request, user, link), QrStyle.of(link), "svg")
    return Response(data, media_type=kind, headers=headers)


@router.post("/links/{link_id}/qr-style")
def qr_style_save(
    request: Request,
    link_id: int,
    qr_fg: str = Form(DEFAULT_FG),
    qr_bg: str = Form(DEFAULT_BG),
    reset: str = Form(""),
    remove_logo: str = Form(""),
    logo: UploadFile | None = File(None),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Edit page, QR code panel: colours and a centre logo (or back to the plain code)."""
    link = get_owned_link(db, user, link_id)
    edit_url = f"/dashboard/links/{link.id}/edit#qr"

    def finish(message: str, kind: str):
        flash(request, message, kind)
        return RedirectResponse(edit_url, status_code=303)

    if reset == "1":  # going back to the plain code is always allowed
        link.qr_fg = link.qr_bg = link.qr_logo = None
        db.commit()
        return finish("The QR code is back to the plain style.", "success")
    try:
        fg, bg = parse_color(qr_fg), parse_color(qr_bg)
        check_colors(fg, bg)
        picture = QrStyle.of(link).logo
        if logo is not None and logo.filename:
            picture = process_logo(logo.file.read(MAX_LOGO_BYTES + 1))
        elif remove_logo == "1":
            picture = None
        style = QrStyle(fg, bg, picture)
        if style != QrStyle.of(link) and not style.is_default:
            require(user, "qr_style")
    except ValueError as e:
        return finish(str(e), "error")
    link.qr_fg = fg if fg != DEFAULT_FG else None
    link.qr_bg = bg if bg != DEFAULT_BG else None
    link.qr_logo = picture
    db.commit()
    return finish("QR code style saved.", "success")


@router.get("/links/edit")
def edit_selected(
    request: Request,
    ids: list[int] = Query(default=[]),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Toolbar "Edit" button: one link opens its Edit page, several open the Bulk editing page."""
    unique = list(dict.fromkeys(ids))
    if not unique:
        flash(request, "Select at least one link first.", "error")
        return RedirectResponse("/dashboard", status_code=303)
    if len(unique) > 1:
        wanted = "&".join(f"ids={i}" for i in unique[:MAX_BULK])
        return RedirectResponse(f"/dashboard/bulk/edit?{wanted}", status_code=303)
    link = get_owned_link(db, user, unique[0])
    return RedirectResponse(f"/dashboard/links/{link.id}/edit", status_code=303)


@router.get("/links/compare")
def compare_links(
    request: Request,
    ids: list[int] = Query(default=[]),
    tag: str = Query(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Toolbar "Stats" button: one link -> its stats page, several -> one shared graph.

    With ?tag=name it compares the links that have that tag (the most-clicked ones, up to the
    same limit as picking them by hand).
    """
    unique = list(dict.fromkeys(ids))
    tag_name = clean_tag(tag)
    trimmed = False
    if tag_name:
        links = list(db.scalars(
            select(Link).join(link_tags, link_tags.c.link_id == Link.id)
            .join(Tag, Tag.id == link_tags.c.tag_id)
            .where(Tag.user_id == user.id, Tag.name == tag_name)
            .order_by(Link.click_count.desc(), Link.id)
        ))
        if not links:
            flash(request, "No links have that tag.", "error")
            return RedirectResponse("/dashboard", status_code=303)
        trimmed = len(links) > MAX_COMPARE
        links = links[:MAX_COMPARE]
    else:
        if not unique:
            flash(request, "Select at least one link first.", "error")
            return RedirectResponse("/dashboard", status_code=303)
        if len(unique) > MAX_COMPARE:
            flash(request, "You can compare up to {n} links at a time.", "error", n=MAX_COMPARE)
            return RedirectResponse("/dashboard", status_code=303)
        links = user_links(db, user, unique)  # only the user's own links can match
        if not links:
            raise HTTPException(404, "Link not found.")
    if len(links) == 1:
        return RedirectResponse(f"/dashboard/links/{links[0].id}", status_code=303)

    tz, _tz_name = visitor_timezone(request)  # the same local days as the single-link page
    today = local_date(utcnow(), tz)
    since = day_window(today - timedelta(days=13), tz)[0]
    link_ids = [link.id for link in links]
    clicks = list(
        db.scalars(select(Click).where(Click.link_id.in_(link_ids), Click.clicked_at >= since))
    )
    per_link_day: dict[int, Counter] = {link.id: Counter() for link in links}
    clicks_today = []
    for c in clicks:
        day = local_date(c.clicked_at, tz)
        per_link_day[c.link_id][day] += 1
        if day == today:
            clicks_today.append(c)

    lang = get_lang(request)
    num = digits_in(lang)
    days = [today - timedelta(days=i) for i in range(13, -1, -1)]
    entries = [
        {
            "link": link,
            "short_url": short_url(request, user, link),
            "color": COMPARE_COLORS[i],
            "recent": sum(per_link_day[link.id].values()),
        }
        for i, link in enumerate(links)
    ]
    # one line/bar/area per link, all on the same scale so they can be compared
    daily = chart_set(
        [num(f"{d.day:02d}") for d in days],
        [
            {"name": e["link"].slug, "color": e["color"],
             "values": [per_link_day[e["link"].id].get(d, 0) for d in days]}
            for e in entries
        ],
        aria=translate(lang, "Clicks per day for the last 14 days"), num=num,
        tip_labels=[format_date(d, lang) for d in days],
    )
    hour_now = as_utc(utcnow()).astimezone(tz).hour
    per_link_hour = {link.id: Counter() for link in links}
    for c in clicks_today:
        per_link_hour[c.link_id][as_utc(c.clicked_at).astimezone(tz).hour] += 1
    hourly = chart_set(
        [num(f"{h:02d}") for h in range(24)],
        [
            {"name": e["link"].slug, "color": e["color"],
             "values": [per_link_hour[e["link"].id].get(h, 0) if h <= hour_now else None
                        for h in range(24)]}
            for e in entries
        ],
        aria=translate(lang, "Clicks today, hour by hour"), num=num, label_every=3,
        tip_labels=[num(f"{h:02d}:00") for h in range(24)],
    )

    return render(
        request, "compare_links.html", user, entries=entries, daily_charts=daily,
        hourly_charts=hourly, today_total=len(clicks_today), tag_name=tag_name,
        trimmed=trimmed, max_compare=MAX_COMPARE,
    )


@router.get("/links/{link_id}")
def link_detail(
    request: Request, link_id: int,
    user: User = Depends(require_user), db: Session = Depends(get_db),
):
    link = get_owned_link(db, user, link_id)
    tz, tz_name = visitor_timezone(request)  # days are the visitor's own days, not UTC days
    lang = get_lang(request)
    now = utcnow()
    today = local_date(now, tz)
    created_day = local_date(link.created_at, tz)

    # the activity log: newest day first, from today back to the day the link was created
    first_log_day = max(created_day, today - timedelta(days=LOG_DAYS - 1))
    since = day_window(min(first_log_day, today - timedelta(days=13)), tz)[0]
    clicks = list(
        db.scalars(select(Click).where(Click.link_id == link.id, Click.clicked_at >= since))
    )
    per_day = Counter(local_date(c.clicked_at, tz) for c in clicks)

    days = [today - timedelta(days=i) for i in range(13, -1, -1)]
    num = digits_in(lang)
    color = {"name": None, "color": "var(--accent)"}
    daily = chart_set(
        [num(f"{d.day:02d}") for d in days],
        [{**color, "values": [per_day.get(d, 0) for d in days]}],
        aria=translate(lang, "Clicks per day for the last 14 days"), num=num,
        tip_labels=[format_date(d, lang) for d in days],
    )
    now_local = as_utc(now).astimezone(tz)
    per_hour = Counter(
        as_utc(c.clicked_at).astimezone(tz).hour
        for c in clicks
        if local_date(c.clicked_at, tz) == today
    )
    hourly = chart_set(
        [num(f"{h:02d}") for h in range(24)],
        [{**color, "values": [
            per_hour.get(h, 0) if h <= now_local.hour else None for h in range(24)
        ]}],
        aria=translate(lang, "Clicks today, hour by hour"), num=num, label_every=3,
        tip_labels=[num(f"{h:02d}:00") for h in range(24)],
    )

    # clicks vs unique visitors, day by day (a visitor is counted once per day here)
    seen_per_day: dict = {}
    for c in clicks:
        if c.visitor:
            seen_per_day.setdefault(local_date(c.clicked_at, tz), set()).add(c.visitor)
    visitors_daily = chart_set(
        [num(f"{d.day:02d}") for d in days],
        [
            {"name": translate(lang, "Clicks"), "color": "var(--accent)",
             "values": [per_day.get(d, 0) for d in days]},
            {"name": translate(lang, "Unique visitors"), "color": "var(--accent2)",
             "values": [len(seen_per_day.get(d, ())) for d in days]},
        ],
        aria=translate(lang, "Visitors per day"), num=num,
        tip_labels=[format_date(d, lang) for d in days],
    )
    unique_recent = len(set().union(*(seen_per_day.get(d, set()) for d in days)))

    # the audience section: sources, devices, places and the best time, for the chosen period
    try:
        period = int(request.query_params.get("range", DEFAULT_RANGE))
    except ValueError:
        period = DEFAULT_RANGE
    period = period if period in AUDIENCE_RANGES else DEFAULT_RANGE
    period_start = day_window(today - timedelta(days=period - 1), tz)[0]
    aud = audience(
        db.execute(
            select(
                Click.clicked_at, Click.device, Click.referrer, Click.source, Click.browser,
                Click.os, Click.country, Click.city, Click.visitor,
            ).where(Click.link_id == link.id, Click.clicked_at >= period_start)
        ),
        tz, lang,
    )
    hours = [num(f"{h:02d}") for h in range(24)]
    heat = heatmap_svg(
        aud["grid"],
        [weekday_name(lang, d, short=True) for d in range(7)],
        hours,
        [[f"{weekday_name(lang, d)} {num(f'{h:02d}:00')}: {num(aud['grid'][d][h])}"
          for h in range(24)] for d in range(7)],
        aria=translate(lang, "Clicks by weekday and hour ({tz})", tz=tz_name),
    )
    best = aud["best"]
    best_day = best_hours = ""
    if best:
        start, end = best["hour"], (best["hour"] + 1) % 24
        best_day = weekday_name(lang, best["day"])
        best_hours = f"{num(f'{start:02d}:00')}–{num(f'{end:02d}:00')}"
    device_donut = donut_svg(
        [{"n": r["n"], "tip": f"{r['label']}: {num(r['n'])}"} for r in aud["devices"]],
        aria=translate(lang, "Devices"), center=num(aud["total"]),
    )

    log = []
    for i in range((today - first_log_day).days + 1):
        d = today - timedelta(days=i)
        log.append({
            "iso": d.isoformat(), "label": format_date(d, lang, year=True),
            "state": day_state(link, d, tz, now, link.toggles, limit_reached_at(link)),
            "count": per_day.get(d, 0),
        })

    recent_start = day_window(today - timedelta(days=13), tz)[0]
    recent = [c for c in clicks if as_utc(c.clicked_at) >= recent_start]
    return render(
        request, "link_detail.html", user, qr_version=QrStyle.of(link).version,
        link=link,
        short_url=short_url(request, user, link),
        status=link_status(link),
        daily_charts=daily,
        hourly_charts=hourly,
        today_total=sum(per_hour.values()),
        recent_total=len(recent),
        visitors_charts=visitors_daily,
        unique_recent=unique_recent,
        aud=aud,
        period=period,
        periods=AUDIENCE_RANGES,
        heat=heat,
        best_day=best_day,
        best_hours=best_hours,
        device_donut=device_donut,
        returning_pct=round(100 * aud["returning"] / aud["unique"]) if aud["unique"] else 0,
        events=link_events(link, now, link.toggles, limit_reached_at(link), link.edits),
        tags=tag_chips(link),
        log=log,
        log_cut=created_day < first_log_day,
        log_days=LOG_DAYS,
        tz_name=tz_name,
    )


@router.get("/links/{link_id}/day/{day}")
def link_day(
    request: Request, link_id: int, day: str,
    user: User = Depends(require_user), db: Session = Depends(get_db),
):
    """One day of a link's life, hour by hour (in the visitor's own time zone)."""
    link = get_owned_link(db, user, link_id)
    tz, tz_name = visitor_timezone(request)
    lang = get_lang(request)
    now = utcnow()
    try:
        d = date.fromisoformat(day)
    except ValueError:
        raise HTTPException(404, "Page not found.") from None
    first, today = local_date(link.created_at, tz), local_date(now, tz)
    if not first <= d <= today:  # nothing happened before it was created, or has not happened yet
        raise HTTPException(404, "Page not found.")

    start, end = day_window(d, tz)
    clicks = list(
        db.scalars(
            select(Click).where(
                Click.link_id == link.id, Click.clicked_at >= start, Click.clicked_at < end
            )
        )
    )
    per_hour = Counter(as_utc(c.clicked_at).astimezone(tz).hour for c in clicks)
    num = digits_in(lang)
    hour_now = as_utc(now).astimezone(tz).hour
    hours = chart_set(
        [num(f"{h:02d}") for h in range(24)],
        [{"name": None, "color": "var(--accent)",
          "values": [
              per_hour.get(h, 0) if d < today or h <= hour_now else None for h in range(24)
          ]}],
        aria=translate(lang, "Clicks per hour"), num=num, label_every=3,
        tip_labels=[num(f"{h:02d}:00") for h in range(24)],
    )
    busiest = max(range(24), key=lambda h: (per_hour.get(h, 0), -h)) if clicks else None

    def link_to(other: date) -> str:
        return f"/dashboard/links/{link.id}/day/{other.isoformat()}"

    return render(
        request, "link_day.html", user,
        link=link,
        short_url=short_url(request, user, link),
        day_label=format_date(d, lang, year=True),
        state=day_state(link, d, tz, now, link.toggles, limit_reached_at(link)),
        hour_charts=hours,
        total=len(clicks),
        busiest=None if busiest is None else native_digits(
            lang, f"{busiest:02d}:00–{(busiest + 1) % 24:02d}:00"
        ),
        devices=Counter(c.device for c in clicks).most_common(),
        referrers=Counter(c.referrer or "Direct" for c in clicks).most_common(5),
        prev_url=link_to(d - timedelta(days=1)) if d > first else None,
        next_url=link_to(d + timedelta(days=1)) if d < today else None,
        tz_name=tz_name,
    )


@router.post("/links/{link_id}/delete")
def delete_one(
    request: Request, link_id: int,
    user: User = Depends(require_user), db: Session = Depends(get_db),
):
    link = get_owned_link(db, user, link_id)
    forget_link(db, user, link.slug)
    db.delete(link)
    db.flush()
    prune_tags(db, user)
    db.commit()
    flash(request, "Link deleted.", "success")
    return RedirectResponse("/dashboard", status_code=303)


@router.get("/links/{link_id}/edit")
def edit_page(
    request: Request, link_id: int,
    user: User = Depends(require_user), db: Session = Depends(get_db),
):
    link = get_owned_link(db, user, link_id)
    clean_url, campaign = split_utm(link.original_url)
    qr = QrStyle.of(link)
    return render(
        request, "edit_link.html", user,
        link=link, short_url=short_url(request, user, link), status=link_status(link),
        clean_url=clean_url, utm=campaign, utm_keys=UTM_KEYS,
        qr_fg=qr.fg, qr_bg=qr.bg, qr_has_logo=qr.logo is not None, qr_version=qr.version,
        tags=tag_chips(link), tag_text=", ".join(t.name for t in link.tags),
        all_tags=[{"name": t.name, "color": tag_color(t.name)} for t in user.tags],
        linked={t.name for t in link.tags},
        email_ready=email_enabled(),
    )


@router.post("/links/{link_id}/archive")
def archive_one(
    request: Request,
    link_id: int,
    archived: str = Form(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Edit page button: archive ("1") or restore ("0") one link. Repeating it is harmless."""
    link = get_owned_link(db, user, link_id)
    try:
        require(user, "archive")
    except ValueError as e:
        flash(request, str(e), "error")
        return RedirectResponse(f"/dashboard/links/{link.id}/edit", status_code=303)
    if archived == "1" and link.archived_at is None:
        link.archived_at = utcnow()
        db.commit()
        flash(request, "Link archived. It is hidden from your list but still works.", "success")
    elif archived == "0" and link.archived_at is not None:
        link.archived_at = None
        db.commit()
        flash(request, "Link restored.", "success")
    return RedirectResponse(f"/dashboard/links/{link.id}/edit", status_code=303)


@router.post("/links/{link_id}/toggle")
def toggle_active(
    request: Request,
    link_id: int,
    active: str = Form(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Edit page button: switch a link on ("1") or off ("0"). Repeating it is harmless."""
    link = get_owned_link(db, user, link_id)
    want = active == "1"
    if active in ("0", "1") and link.is_active != want:  # anything else changes nothing
        link.is_active = want
        link.toggles.append(LinkToggle(active=want))
        db.commit()
        forget_link(db, user, link.slug)  # visitors must see the change straight away
        if want:
            flash(request, "Link activated. It works again.", "success")
        else:
            flash(request, "Link deactivated. Visitors can no longer open it.", "success")
    return RedirectResponse(f"/dashboard/links/{link.id}/edit", status_code=303)


@router.post("/links/{link_id}/edit")
def edit_save(
    request: Request,
    link_id: int,
    original_url: str = Form(...),
    starts_at: str = Form(""),
    starts_at_utc: str = Form(""),
    expires_at: str = Form(""),
    expires_at_utc: str = Form(""),
    password_action: str = Form("keep"),
    new_password: str = Form(""),
    click_limit: str = Form(""),
    tags: str = Form(""),
    limit_box: str = Form(""),  # "1" when the click-limit box was on the page (not locked)
    tags_box: str = Form(""),  # same for the tags box; without it those settings stay as they are
    utm_source: str = Form(""),
    utm_medium: str = Form(""),
    utm_campaign: str = Form(""),
    utm_term: str = Form(""),
    utm_content: str = Form(""),
    utm_box: str = Form(""),
    preview: str = Form(""),
    preview_message: str = Form(""),
    preview_box: str = Form(""),
    alert_limit: str = Form(""),
    alert_expiry: str = Form(""),
    alert_clicks: str = Form(""),
    alerts_box: str = Form(""),  # "1" when the email-alerts box was on the page (not locked)
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    link = get_owned_link(db, user, link_id)
    edit_url = f"/dashboard/links/{link.id}/edit"

    def back(message: str):
        flash(request, message, "error")
        return RedirectResponse(edit_url, status_code=303)

    try:
        url = validate_url(original_url, blocked_hosts=(request.url.hostname or "",))
        clean, typed = split_utm(url)
        before = split_utm(link.original_url)[1]
        if utm_box == "1":  # the boxes win over tags typed into the address
            boxes = {
                "utm_source": clean_value(utm_source), "utm_medium": clean_value(utm_medium),
                "utm_campaign": clean_value(utm_campaign), "utm_term": clean_value(utm_term),
                "utm_content": clean_value(utm_content),
            }
            campaign = {**typed, **{k: v for k, v in boxes.items() if v}}
        else:  # the boxes were not on the page (locked): the tags stay as they were
            campaign = {**before, **typed}
        if campaign != before:
            require(user, "utm")
        url = validate_url(with_utm(clean, campaign), blocked_hosts=(request.url.hostname or "",))
        show_preview, note = link.preview, link.preview_message
        if preview_box == "1":
            show_preview = preview == "1"
            note = parse_preview_message(preview_message) if show_preview else None
        if (show_preview, note) != (link.preview, link.preview_message):
            require(user, "preview")
        destination = check_destination(url) if url != link.original_url else None
        if destination and destination.verdict == "blocked":
            raise ValueError(UNSAFE_MESSAGE)
        start, end, new_hash = read_settings(
            link, starts_at, starts_at_utc, expires_at, expires_at_utc,
            password_action, new_password,
        )
        limit = parse_click_limit(click_limit) if limit_box == "1" else link.click_limit
        if limit != link.click_limit:
            require(user, "click_limit")
        current = [t.name for t in link.tags]
        names = parse_tags(tags) if tags_box == "1" else current
        if set(names) != set(current):
            require(user, "tags")
            set_link_tags(db, user, link, names)
        alert = (link.alert_limit, link.alert_expiry, link.alert_clicks)
        if alerts_box == "1":
            alert = alerts.read_alert_settings(
                alert_limit == "1", alert_expiry == "1", alert_clicks, limit=limit, end=end,
                used=link.click_count, old_clicks=link.alert_clicks,
            )
        if alert != (link.alert_limit, link.alert_expiry, link.alert_clicks):
            require(user, "alerts")
    except ValueError as e:
        db.rollback()
        return back(str(e))

    if url != link.original_url:  # remember where it used to go (shown in the activity log)
        link.edits.append(LinkEdit(old_url=link.original_url, new_url=url))
    alerts.apply_alert_settings(  # whatever changed is armed again, so it can be sent once more
        link, *alert, limit_changed=limit != link.click_limit,
        end_changed=not alerts.same_moment(end, link.expires_at),
    )
    link.original_url = url
    link.starts_at = start
    link.expires_at = end
    link.password_hash = new_hash
    link.preview = show_preview
    link.preview_message = note
    if limit != link.click_limit:  # a new limit starts afresh: "reached" is judged again
        link.limit_reached_at = None
        if limit is not None and link.click_count >= limit:
            link.limit_reached_at = utcnow()
    link.click_limit = limit
    db.flush()
    prune_tags(db, user)
    db.commit()
    forget_link(db, user, link.slug)  # visitors must see the new settings straight away
    flash(request, "Link updated.", "success")
    if destination and destination.verdict == "unreachable":
        flash(request, NO_ANSWER_MESSAGE, "warn")
    return RedirectResponse("/dashboard", status_code=303)
