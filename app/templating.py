import hashlib
from datetime import timezone
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context

from .config import settings
from .features import can, is_free
from .i18n import (
    LANGUAGES,
    format_date,
    get_lang,
    js_data,
    native_digits,
    translate,
    translate_html,
    translate_plural,
)
from .profile import SCHEMES, THEMES
from .tags import tag_color

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

# Changes whenever style.css changes, so browsers never keep showing an old stylesheet.
def _version(*names: str) -> str:
    digest = hashlib.md5()
    for name in names:
        digest.update((BASE_DIR / "static" / name).read_bytes())
    return digest.hexdigest()[:10]


templates.env.globals["css_version"] = _version("style.css")
templates.env.globals["js_version"] = _version(
    "app.js", "datetime-picker.js", "photo-editor.js", "tags.js", "back.js", "utm.js", "mode.js",
    "bulk.js", "unshorten.js", "pwa.js",
)


def avatar_src(user) -> str:
    """The person's own photo if they have one, otherwise their animal avatar."""
    if user.photo_updated_at:
        stamp = int(_utc(user.photo_updated_at).timestamp() * 1000)  # new photo = new URL
        return f"/account/photo?v={stamp}"
    return f"/static/avatars/{user.avatar}.svg"


templates.env.globals["avatar_src"] = avatar_src
templates.env.globals["tag_color"] = tag_color


def _utc(dt):
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# Times are stored in UTC. The page shows the UTC text, then app.js swaps in local time.
templates.env.filters["utc_iso"] = lambda dt: _utc(dt).isoformat() if dt else ""
templates.env.filters["utc_pretty"] = (
    lambda dt: _utc(dt).strftime("%A, %d/%m/%Y, %I:%M:%S %p") if dt else ""
)
templates.env.filters["utc_input"] = lambda dt: _utc(dt).strftime("%Y-%m-%dT%H:%M") if dt else ""


@pass_context
def _utc_text(context, dt) -> str:
    """'09 Nov 2026 14:30 UTC' in the page language (until app.js shows local time)."""
    if not dt:
        return ""
    lang, moment = context.get("lang", "en"), _utc(dt)
    clock = native_digits(lang, moment.strftime("%H:%M"))
    return f"{format_date(moment, lang, year=True)} {clock} UTC"


templates.env.filters["utc_text"] = _utc_text


@pass_context
def _num(context, value) -> str:
    """{{ 12|num }}: a number written in the page language's own digits (Hindi/Gujarati)."""
    return native_digits(context.get("lang", "en"), value)


templates.env.filters["num"] = _num


def flash(request: Request, message: str, category: str = "info", **params) -> None:
    """Queue a message for the next page. It is translated now, into the visitor's language."""
    text = translate(get_lang(request), message, **params)
    # Re-assign the list (instead of appending in place) so the session
    # middleware notices the change and saves the cookie.
    flashes = list(request.session.get("_flashes", []))
    flashes.append([category, text])
    request.session["_flashes"] = flashes


def render(request: Request, name: str, user=None, status_code: int = 200, **context):
    theme = user.theme if user else request.cookies.get("theme")
    context["theme"] = theme if theme in THEMES else "system"
    scheme = user.color_scheme if user else request.cookies.get("scheme")
    context["scheme"] = scheme if scheme in SCHEMES else "default"
    lang = get_lang(request)
    if context.get("error"):
        context["error"] = translate(lang, context["error"])
    context["lang"] = lang
    context["languages"] = LANGUAGES
    context["current_language"] = LANGUAGES[lang]
    context["_"] = lambda text, **params: translate(lang, text, **params)
    context["_n"] = lambda one, many, n: translate_plural(lang, one, many, n)
    context["_h"] = lambda text, **params: translate_html(lang, text, **params)
    context["js_i18n"] = js_data(lang)
    context["user"] = user
    context["can"] = lambda feature: can(user, feature)  # paid-plan gate (see features.py)
    context["free_now"] = is_free  # True while the feature needs no plan ("Free for now" badge)
    context["is_admin"] = bool(user and user.username in settings.admin_usernames)
    context["flashes"] = request.session.pop("_flashes", [])
    return templates.TemplateResponse(request, name, context, status_code=status_code)
