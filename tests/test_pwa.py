"""Install on a phone (a PWA): the manifest, icons, the small service worker, the offline page."""

import io
import json
import re

import pytest
from PIL import Image

from app.templating import templates


def manifest(client):
    return json.loads(client.get("/manifest.webmanifest").text)


# ---- the manifest and the icons -------------------------------------------------------------


def test_the_manifest_has_everything_a_phone_needs_to_offer_install(client):
    answer = client.get("/manifest.webmanifest")
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("application/manifest+json")
    data = json.loads(answer.text)
    assert data["name"] == "Link Shortener" and data["short_name"]
    assert data["start_url"] == "/dashboard" and data["scope"] == "/" and data["id"] == "/"
    assert data["display"] == "standalone"
    for colour in (data["theme_color"], data["background_color"]):
        assert re.fullmatch(r"#[0-9a-f]{6}", colour)
    sizes = {(i["sizes"], i["purpose"]) for i in data["icons"]}
    assert ("192x192", "any") in sizes and ("512x512", "any") in sizes
    assert ("512x512", "maskable") in sizes
    assert "prefer_related_applications" not in data  # that would send people to a store instead


def test_the_manifest_needs_no_login(client, make_client):
    assert make_client().get("/manifest.webmanifest").status_code == 200


@pytest.mark.parametrize("purpose", ["any", "maskable"])
def test_every_icon_in_the_manifest_is_a_real_png_of_the_size_it_says(client, purpose):
    for icon in manifest(client)["icons"]:
        answer = client.get(icon["src"])
        assert answer.status_code == 200 and answer.headers["content-type"] == "image/png"
        picture = Image.open(io.BytesIO(answer.content))
        width = int(icon["sizes"].split("x")[0])
        assert picture.size == (width, width) and icon["type"] == "image/png"


def test_the_round_icon_fills_its_corners_and_the_plain_one_is_rounded(client):
    def corner(name):
        data = client.get(f"/static/icons/{name}.png").content
        return Image.open(io.BytesIO(data)).convert("RGBA").getpixel((0, 0))

    assert corner("icon-maskable-512")[3] == 255  # the phone cuts the shape, so it must be full
    assert corner("icon-512")[3] == 0 and corner("icon-192")[3] == 0  # rounded like the logo


def test_the_maskable_icon_keeps_the_logo_inside_the_safe_middle(client):
    picture = Image.open(io.BytesIO(client.get("/static/icons/icon-maskable-512.png").content))
    picture = picture.convert("RGB")
    white = [(x, y) for x in range(0, 512, 4) for y in range(0, 512, 4)
             if min(picture.getpixel((x, y))) > 240]  # the white logo strokes
    assert white
    middle = 512 / 2
    assert all(((x - middle) ** 2 + (y - middle) ** 2) ** 0.5 <= 0.4 * 512 for x, y in white)


# ---- the head of every page -----------------------------------------------------------------


def test_every_page_points_at_the_manifest_and_names_the_app(make_client, alice):
    for page in (make_client().get("/login").text, alice.get("/dashboard").text,
                 alice.get("/guide").text, alice.get("/unshorten").text):
        assert '<link rel="manifest" href="/manifest.webmanifest">' in page
        assert '<meta name="theme-color" content="#f8f9fc">' in page
        assert '<meta name="mobile-web-app-capable" content="yes">' in page
        assert '<meta name="apple-mobile-web-app-capable" content="yes">' in page
        assert '<meta name="apple-mobile-web-app-title" content="Shortener">' in page
        assert 'rel="apple-touch-icon" href="/static/apple-touch-icon.png"' in page
        assert "/static/pwa.js?v=" in page


def test_the_page_script_registers_the_worker_and_follows_the_page_colours(client):
    js = client.get("/static/pwa.js").text
    assert "serviceWorker.register('/sw.js'" in js and "scope: '/'" in js
    assert "meta[name=\"theme-color\"]" in js and "--card" in js
    assert "MutationObserver" in js and "data-theme" in js and "data-scheme" in js
    assert "prefers-color-scheme" in js


# ---- the service worker ---------------------------------------------------------------------


def test_the_worker_comes_from_the_top_of_the_site_and_is_never_kept_by_the_browser(client):
    answer = client.get("/sw.js")
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("text/javascript")
    assert answer.headers["service-worker-allowed"] == "/"
    assert answer.headers["cache-control"] == "no-cache"


def test_the_worker_only_answers_page_loads_with_the_offline_page(client):
    js = client.get("/sw.js").text
    assert 'addEventListener("fetch"' in js
    assert 'event.request.mode !== "navigate"' in js and "return;" in js  # all else is untouched
    assert "fetch(event.request).catch(() => caches.match(OFFLINE))" in js


def test_the_worker_keeps_only_the_offline_page_and_what_it_needs(client):
    js = client.get("/sw.js").text
    version = templates.env.globals["css_version"]
    assert f'const CACHE = "ls-offline-{version}";' in js  # every deploy starts a fresh cache
    block = js.split("const FILES = [", 1)[1].split("];", 1)[0]
    assert block.strip().startswith("OFFLINE,") and 'const OFFLINE = "/offline";' in js
    listed = ["/offline"] + re.findall(r'"(/[^"]*)"', block)
    assert listed == ["/offline", f"/static/style.css?v={version}", "/static/favicon.svg",
                      "/static/brand/logo-mark.svg"]
    for address in listed:  # every address it keeps really exists
        assert client.get(address).status_code == 200, address
    assert js.count("cache.addAll") == 1 and "cache.put" not in js  # nothing else is ever stored


# ---- the offline page -----------------------------------------------------------------------


def test_the_offline_page_is_a_plain_page_for_anybody(client, alice):
    page = client.get("/offline").text
    assert "You are offline" in page and "Check your internet connection, then try again." in page
    assert 'href="/dashboard">Try again</a>' in page
    assert "/static/style.css?v=" in page and "<header" not in page  # no top bar, no menus


def test_the_offline_page_never_holds_anything_about_a_logged_in_person(alice):
    page = alice.get("/offline").text
    assert "alice" not in page and "avatar" not in page and "/account" not in page
    assert "/logout" not in page and "/dashboard/bulk" not in page


@pytest.mark.parametrize("lang, title, hint, again", [
    ("hi", "आप ऑफ़लाइन हैं", "अपना इंटरनेट कनेक्शन जाँचें", "दोबारा कोशिश करें"),
    ("gu", "તમે ઑફલાઇન છો", "તમારું ઇન્ટરનેટ કનેક્શન તપાસો", "ફરી પ્રયત્ન કરો"),
])
def test_the_offline_page_reads_in_every_language(client, lang, title, hint, again):
    client.cookies.set("lang", lang)
    page = client.get("/offline").text
    assert title in page and hint in page and again in page
    assert "You are offline" not in page and "Try again" not in page


def test_the_offline_page_follows_the_chosen_colours(client):
    client.cookies.set("theme", "dark")
    client.cookies.set("scheme", "neon")
    page = client.get("/offline").text
    assert 'data-theme="dark"' in page and 'data-scheme="neon"' in page


def test_the_offline_page_style_uses_no_colours_of_its_own():
    css = open("app/static/style.css", encoding="utf-8").read()
    rules = [line for line in css.splitlines() if line.startswith(".offline")]
    assert len(rules) == 2
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", "\n".join(rules))


def test_nobody_can_take_offline_as_a_username(client):
    answer = client.post("/register", data={"username": "offline", "email": "o@example.com",
                                            "password": "password123"})
    assert "reserved" in answer.text


# ---- the Guide card -------------------------------------------------------------------------


def test_the_guide_explains_how_to_install_it(client):
    page = client.get("/guide").text
    assert "Install as an app" in page and 'id="install"' in page
    assert "tap Install app" in page and "Add to Home Screen" in page


# ---- the "Install app" button (start page and login page) -----------------------------------


@pytest.mark.parametrize("path", ["/", "/login"])
def test_the_start_page_and_the_login_page_have_the_install_button(make_client, path):
    page = make_client().get(path).text
    assert '<p class="install-row" id="install-row" hidden>' in page  # shown only where it can work
    assert 'id="install-app">' in page and "<span>Install app</span>" in page
    assert '<dialog id="install-dialog" class="share-dialog install-dialog"' in page
    assert "Install the app" in page and 'id="install-close"' in page


def test_the_start_page_keeps_its_buttons_where_they_were(make_client):
    page = make_client().get("/").text
    create = page.index('<a class="btn" href="/register">Create a free account</a>')
    login = page.index('<a class="btn ghost" href="/login">Log in</a>')
    assert create < login < page.index("install-row")
    assert page.index("install-row") < page.index('<section class="facts">')


def test_only_the_start_page_and_the_login_page_have_it(make_client, alice):
    for path in ("/dashboard", "/guide", "/account", "/unshorten", "/dashboard/bulk"):
        assert "install-dialog" not in alice.get(path).text, path
    assert "install-dialog" not in make_client().get("/register").text


def test_the_box_has_steps_for_iphone_and_for_android(make_client):
    page = make_client().get("/login").text
    ios = page.split('id="install-ios"', 1)[1].split("</div>", 1)[0]
    android = page.split('id="install-android"', 1)[1].split("</div>", 1)[0]
    assert "On iPhone or iPad" in ios and "Safari" in ios and "Add to Home Screen" in ios
    assert "On Android" in android and "Chrome" in android and "Install app" in android
    assert ios.count("<li>") == 3 and android.count("<li>") == 3
    assert "hidden" in page.split('id="install-ios"', 1)[1][:10]  # the script shows the right one


@pytest.mark.parametrize("lang, button, title, ios, android", [
    ("hi", "ऐप इंस्टॉल करें", "ऐप को इंस्टॉल करें", "iPhone या iPad पर", "Android पर"),
    ("gu", "એપ ઇન્સ્ટોલ કરો", "એપ ઇન્સ્ટોલ કરો", "iPhone અથવા iPad પર", "Android પર"),
])
def test_the_install_button_and_box_read_in_every_language(make_client, lang, button, title, ios,
                                                           android):
    visitor = make_client()
    visitor.cookies.set("lang", lang)
    page = visitor.get("/").text
    for words in (button, title, ios, android):
        assert words in page
    for english in ("Install app<", "Install the app", "On iPhone or iPad", "Tap the Share button.",
                    "Open this page in Chrome."):
        assert english not in page


def test_the_button_script_uses_the_browsers_own_install_box_and_keeps_a_fallback(client):
    js = client.get("/static/pwa.js").text
    for part in ("beforeinstallprompt", "event.preventDefault()", "offer.prompt()", "userChoice",
                 "appinstalled", "(display-mode: standalone)", "window.navigator.standalone",
                 "iPad|iPhone|iPod", "/Android/i", "showModal", "install-ios", "install-android"):
        assert part in js, part
    assert "row.hidden = true" in js  # gone once the app is installed


def test_the_install_box_style_uses_no_colours_of_its_own():
    css = open("app/static/style.css", encoding="utf-8").read()
    starts = (".install-row", ".install-body")
    rules = [line for line in css.splitlines() if line.startswith(starts)]
    assert len(rules) == 5
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", "\n".join(rules))


def test_the_start_page_cards_describe_what_the_site_does_now(make_client):
    page = make_client().get("/").text
    assert "See every change of each link" in page
    assert "See today&#39;s clicks hour by hour, in your own time zone." in page
    assert "day by day" not in page and "Open any day" not in page
