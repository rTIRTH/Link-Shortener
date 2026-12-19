"""Unshorten: paste a short link, see where it really goes (nothing else on the site moves)."""

import re
import socket
from datetime import timedelta
from html import unescape
from pathlib import Path

import httpx
import pytest

from app import features, linkcheck, unshorten
from app.config import Settings, settings
from app.models import Link, User, utcnow
from app.unshorten import Local, trace


@pytest.fixture()
def net(monkeypatch):
    """A pretend internet. routes: 'host/path' -> status, (status, location), 'refused', 'slow'
    or {'HEAD': ..., 'GET': ...}. calls: every request as 'METHOD host/path'."""

    class Net:
        def __init__(self):
            self.routes: dict = {}
            self.calls: list[str] = []
            self.addresses: dict[str, str] = {}  # host -> the address its name points to
            self.dns_missing: set[str] = set()

    n = Net()

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.url.host + request.url.path
        n.calls.append(f"{request.method} {key}")
        what = n.routes.get(key, 200)
        if isinstance(what, dict):
            what = what.get(request.method, 200)
        if what == "refused":
            raise httpx.ConnectError("refused", request=request)
        if what == "slow":
            raise httpx.ReadTimeout("slow", request=request)
        if isinstance(what, tuple):
            return httpx.Response(what[0], headers={"location": what[1]})
        return httpx.Response(what, content=b"THE PAGE" if request.method == "GET" else b"")

    def resolve(host, *args, **kwargs):
        if host in n.dns_missing:
            raise socket.gaierror("no such name")
        address = n.addresses.get(host, "93.184.216.34")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))]

    monkeypatch.setattr(unshorten, "_TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(linkcheck.socket, "getaddrinfo", resolve)
    return n


def codes(found):
    return [step.code for step in found.steps]


def make_link(app, slug="promo", url="https://example.com/shop", owner="alice", **fields):
    with app.state.session_factory() as db:
        user = db.query(User).filter_by(username=owner).one()
        db.add(Link(user_id=user.id, slug=slug, original_url=url, **fields))
        db.commit()


@pytest.fixture(autouse=True)
def our_name(monkeypatch):
    """The site is short.test here (a real name has a dot; 'testserver' has none)."""
    monkeypatch.setattr(settings, "base_url", "https://short.test")


def ask(client, text, **extra):
    return client.post("/unshorten", data={"short_url": text, **extra})


def result_box(page):
    found = re.search(r'<section class="panel us-result".*?</section>', page, re.S)
    return unescape(found.group(0)) if found else ""


# ---- the engine ----------------------------------------------------------------------------


def test_a_chain_is_followed_and_every_step_is_listed(net):
    net.routes = {"bit.ly/a": (301, "https://t.co/b"), "t.co/b": (302, "/page"),
                  "t.co/page": (302, "https://example.com/shop?x=1")}
    found = trace("https://bit.ly/a")
    assert [s.url for s in found.steps] == [
        "https://bit.ly/a", "https://t.co/b", "https://t.co/page", "https://example.com/shop?x=1"]
    assert codes(found) == [301, 302, 302, 200]
    assert found.final == "https://example.com/shop?x=1"
    assert found.redirects == 3 and found.problem == "" and found.can_open


def test_a_link_that_does_not_redirect_is_one_step(net):
    found = trace("https://example.com/page")
    assert codes(found) == [200] and found.redirects == 0 and found.final.endswith("/page")


def test_only_headers_are_asked_for_never_the_page(net):
    net.routes = {"bit.ly/a": (301, "https://example.com/shop")}
    trace("https://bit.ly/a")
    assert net.calls == ["HEAD bit.ly/a", "HEAD example.com/shop"]


def test_a_site_that_refuses_head_is_asked_with_get(net):
    net.routes = {"old.test/a": {"HEAD": 405, "GET": (302, "https://example.com/x")}}
    found = trace("https://old.test/a")
    assert net.calls[:2] == ["HEAD old.test/a", "GET old.test/a"]
    assert codes(found) == [302, 200]


def test_a_real_error_page_is_reported_not_retried(net):
    net.routes = {"example.com/gone": {"HEAD": 410}}
    found = trace("https://example.com/gone")
    assert codes(found) == [410] and net.calls == ["HEAD example.com/gone"]


def test_a_private_address_is_never_called(net):
    net.addresses["intranet.test"] = "10.0.0.5"
    found = trace("https://intranet.test/admin")
    assert net.calls == [] and found.problem == unshorten.PRIVATE and not found.can_open
    assert codes(found) == [None]


@pytest.mark.parametrize("address", ["127.0.0.1", "192.168.1.9", "169.254.169.254", "::1"])
def test_loopback_and_cloud_metadata_addresses_are_never_called(net, address):
    net.addresses["sneaky.test"] = address
    assert trace("https://sneaky.test/").problem == unshorten.PRIVATE and net.calls == []


def test_a_redirect_into_a_private_network_stops_before_the_call(net):
    net.addresses["inside.test"] = "10.1.2.3"
    net.routes = {"bit.ly/a": (302, "https://inside.test/secret")}
    found = trace("https://bit.ly/a")
    assert net.calls == ["HEAD bit.ly/a"]
    assert found.final == "https://inside.test/secret" and found.problem == unshorten.PRIVATE
    assert not found.can_open


def test_the_blocklist_is_respected_with_subdomains(net, monkeypatch):
    monkeypatch.setattr(settings, "blocked_domains", ("bad.test",))
    found = trace("https://www.bad.test/x")
    assert net.calls == [] and found.problem == unshorten.UNSAFE and not found.can_open
    net.routes = {"bit.ly/a": (302, "https://bad.test/y")}
    assert trace("https://bit.ly/a").problem == unshorten.UNSAFE and net.calls == ["HEAD bit.ly/a"]


@pytest.mark.parametrize("where", ["ftp://files.test/a", "javascript:alert(1)", "mailto:a@b.test"])
def test_a_redirect_to_something_that_is_not_a_web_page_is_not_followed(net, where):
    net.routes = {"bit.ly/a": (302, where)}
    found = trace("https://bit.ly/a")
    assert found.problem == unshorten.ODD and not found.can_open and net.calls == ["HEAD bit.ly/a"]


def test_only_normal_web_ports_are_called(net):
    found = trace("https://example.com:22/")
    assert found.problem == unshorten.ODD and net.calls == []
    assert trace("https://example.com:8443/").problem == ""


def test_too_many_redirects_stop_the_chase(net):
    net.routes = {f"loop.test/{i}": (302, f"https://loop.test/{i + 1}") for i in range(30)}
    found = trace("https://loop.test/0")
    assert found.problem == unshorten.TOO_MANY and found.params == {"n": unshorten.MAX_STEPS}
    assert len(found.steps) == unshorten.MAX_STEPS == len(net.calls)


def test_a_circle_is_noticed(net):
    net.routes = {"a.test/": (302, "https://b.test/"), "b.test/": (302, "https://a.test/")}
    found = trace("https://a.test/")
    assert found.problem == unshorten.CIRCLE and len(found.steps) == 2


@pytest.mark.parametrize("route, note", [("refused", unshorten.NO_ANSWER),
                                         ("slow", unshorten.NO_ANSWER)])
def test_a_site_that_does_not_answer_is_reported(net, route, note):
    net.routes = {"down.test/": route}
    found = trace("https://down.test/")
    assert found.problem == note and found.can_open and found.final == "https://down.test/"


def test_a_name_that_does_not_exist_is_reported(net):
    net.dns_missing.add("nothing.test")
    assert trace("https://nothing.test/").problem == unshorten.MISSING


def test_too_slow_overall_stops_without_calling(net, monkeypatch):
    monkeypatch.setattr(unshorten, "BUDGET", 0)
    assert trace("https://example.com/").problem == unshorten.TOO_SLOW and net.calls == []


def test_a_huge_address_in_a_redirect_is_refused(net):
    net.routes = {"bit.ly/a": (302, "https://example.com/" + "a" * 3000)}
    assert trace("https://bit.ly/a").problem == unshorten.ODD


def test_this_sites_own_links_are_answered_without_the_network(net):
    answers = {"https://me.test/u/a": Local(next_url="https://example.com/dest"),
               "https://me.test/u/locked": Local(problem=unshorten.LOCKED)}
    found = trace("https://me.test/u/a", own=answers.get)
    assert codes(found) == [302, 200] and net.calls == ["HEAD example.com/dest"]
    found = trace("https://me.test/u/locked", own=answers.get)
    assert found.problem == unshorten.LOCKED and found.final == "https://me.test/u/locked"
    assert net.calls == ["HEAD example.com/dest"]  # nothing new was called


# ---- the page ------------------------------------------------------------------------------


def test_the_page_needs_a_login(client, net):
    for answer in (client.get("/unshorten"), ask(client, "https://example.com")):
        assert answer.status_code == 303 and answer.headers["location"] == "/login"
    assert net.calls == []


def test_the_empty_page_has_the_form_the_badge_and_the_three_steps(alice):
    page = alice.get("/unshorten").text
    assert "Unshorten a link" in page and "Free for now" in page
    assert 'action="/unshorten"' in page and 'name="short_url"' in page
    assert ">Unshorten</button>" in page
    for words in ("Paste the short link", "We follow the redirects", "You see the real address"):
        assert words in page
    assert "us-result" not in page and "disabled" not in page.split("<main", 1)[-1]


def test_the_top_bar_reads_dashboard_bulk_unshorten_guide(alice, make_client):
    page = alice.get("/dashboard").text
    left = page.split('class="topbar-left"', 1)[1].split("</div>", 1)[0]
    assert re.findall(r'<a class="navlink[^"]*" href="([^"]+)"', left) == [
        "/dashboard", "/dashboard/bulk", "/unshorten", "/guide"]
    assert '<a class="navlink nav-unshorten" href="/unshorten">Unshorten</a>' in page
    assert '<a class="navlink" href="/guide">Guide</a>' in page  # unchanged
    assert "/unshorten" not in make_client().get("/").text  # visitors do not see it


def test_on_the_narrowest_phones_the_link_moves_into_the_avatar_menu(alice):
    page = alice.get("/dashboard").text
    assert '<a class="menu-item menu-unshorten" href="/unshorten">Unshorten</a>' in page
    assert page.index("menu-bulk") < page.index("menu-unshorten") < page.index("/account")
    css = alice.get("/static/style.css").text
    assert re.search(r"\.menu-unshorten \{ display: none; \}", css)
    start = css.index(".menu-unshorten { display: none; }")
    small = css[start:css.index("}\n}", start) + 3]
    assert "@media (max-width: 370px)" in small
    assert ".nav-unshorten { display: none; }" in small
    assert ".menu-unshorten { display: block; }" in small


def test_a_short_link_is_followed_and_shown(alice, net):
    net.routes = {"bit.ly/3xYz": (301, "https://t.co/Ab12"), "t.co/Ab12": (302, "https://example.com/shop")}
    page = ask(alice, "https://bit.ly/3xYz").text
    box = result_box(page)
    assert 'id="us-final">https://example.com/shop</div>' in box
    assert "Final status 200" in box and "2 redirects" in box and "Site: example.com" in box
    assert "Path it followed" in box
    steps = r'<li><span class="mono us-n">(\d)</span><span class="mono us-url">(\S+)</span>'
    assert re.findall(steps, box) == [
        ("1", "https://bit.ly/3xYz"), ("2", "https://t.co/Ab12"), ("3", "https://example.com/shop")]
    assert re.findall(r'us-code">(\d+)<', box) == ["301", "302", "200"]
    assert 'value="https://bit.ly/3xYz"' in page  # what was typed stays in the box
    assert 'id="us-copy"' in box and 'href="https://example.com/shop"' in box
    assert 'target="_blank" rel="noopener noreferrer nofollow"' in box
    assert "Paste the short link" not in page  # the three steps are only for the empty page


def test_an_address_without_https_is_accepted(alice, net):
    box = result_box(ask(alice, "example.com/x").text)
    assert 'id="us-final">https://example.com/x</div>' in box


def test_one_redirect_is_singular_and_none_is_none(alice, net):
    net.routes = {"bit.ly/a": (302, "https://example.com/")}
    assert "1 redirect<" in result_box(ask(alice, "https://bit.ly/a").text)
    assert "0 redirects" in result_box(ask(alice, "https://example.com/plain").text)


def test_a_broken_destination_is_marked_as_bad(alice, net):
    net.routes = {"bit.ly/a": (302, "https://example.com/gone"),
                  "example.com/gone": {"HEAD": 404, "GET": 404}}
    box = result_box(ask(alice, "https://bit.ly/a").text)
    assert '<span class="tag bad">Final status 404</span>' in box
    ok = result_box(ask(alice, "https://example.com/fine").text)
    assert '<span class="tag ok">Final status 200</span>' in ok


def test_whatever_the_link_contains_is_shown_as_plain_text(alice, net):
    sneaky = 'https://example.com/"><script>alert(1)</script>'
    page = ask(alice, sneaky).text
    assert "<script>alert(1)" not in page and "&lt;script&gt;alert(1)" in page
    assert "<script>alert(1)" not in ask(alice, sneaky.replace("https", 'x"><b>')).text


def test_a_link_with_a_user_name_trick_shows_the_real_site(alice, net):
    box = result_box(ask(alice, "https://paypal.com@evil.test/login").text)
    assert "Site: evil.test" in box


def test_a_private_address_shows_a_note_and_no_open_button(alice, net):
    net.addresses["intranet.test"] = "10.0.0.5"
    page = ask(alice, "https://intranet.test/admin").text
    box = result_box(page)
    assert "points inside a private network" in box and net.calls == []
    assert "Open</a>" not in box and 'id="us-copy"' in box


def test_an_address_on_the_blocklist_is_not_opened(alice, net, monkeypatch):
    monkeypatch.setattr(settings, "blocked_domains", ("bad.test",))
    box = result_box(ask(alice, "https://bad.test/x").text)
    assert "list of unsafe sites" in box and net.calls == [] and "Open</a>" not in box


@pytest.mark.parametrize("text, message", [
    ("", "Enter a URL."), ("   ", "Enter a URL."),
    ("ftp://files.test/a", "Only http and https links are allowed."),
    ("https://exa mple.com", "URL cannot contain spaces."),
    ("http://localhost/x", "That host is not allowed."),
    ("http://127.0.0.1/x", "Private or local addresses are not allowed."),
    ("https://example.com/" + "a" * 2100, "URL is too long (max 2048 characters)."),
])
def test_a_bad_address_is_refused_with_the_reason(alice, net, text, message):
    answer = ask(alice, text)
    assert answer.status_code == 400 and message in unescape(answer.text) and net.calls == []
    assert "us-result" not in answer.text


def test_a_form_posted_without_the_box_is_refused(alice, net):
    answer = alice.post("/unshorten", data={})
    assert answer.status_code == 400 and "Enter a URL." in answer.text and net.calls == []


# ---- links made on this site ---------------------------------------------------------------


def test_our_own_link_is_read_from_the_database_and_no_click_is_counted(alice, app, net):
    make_link(app, "promo", "https://example.com/shop")
    box = result_box(ask(alice, "https://short.test/alice/promo").text)
    assert 'id="us-final">https://example.com/shop</div>' in box and "1 redirect<" in box
    assert not any("testserver" in call for call in net.calls)
    with app.state.session_factory() as db:
        assert db.query(Link).filter_by(slug="promo").one().click_count == 0


def test_our_own_link_pointing_at_another_shortener_is_followed_on(alice, app, net):
    make_link(app, "promo", "https://bit.ly/zz")
    net.routes = {"bit.ly/zz": (301, "https://example.com/final")}
    box = result_box(ask(alice, "https://short.test/alice/promo/").text)  # a trailing slash is fine
    assert 'id="us-final">https://example.com/final</div>' in box and "2 redirects" in box
    assert net.calls == ["HEAD bit.ly/zz", "HEAD example.com/final"]


def test_a_password_link_never_gives_its_destination_away(alice, app, net):
    make_link(app, "secret", "https://example.com/private-offer", password_hash="x")
    page = ask(alice, "https://short.test/alice/secret").text
    box = result_box(page)
    assert "protected by a password" in box and "private-offer" not in page and net.calls == []
    assert 'id="us-final">https://short.test/alice/secret</div>' in box


@pytest.mark.parametrize("fields, message", [
    ({"is_active": False}, "This short link is turned off."),
    ({"expires_at": utcnow() - timedelta(days=1)}, "This short link has expired."),
    ({"starts_at": utcnow() + timedelta(days=1)}, "This short link is not active yet."),
    ({"click_limit": 3, "click_count": 3}, "This short link has reached its click limit."),
])
def test_a_link_that_does_not_work_right_now_does_not_give_its_destination_away(
        alice, app, net, fields, message):
    make_link(app, "later", "https://example.com/hidden-offer", **fields)
    page = ask(alice, "https://short.test/alice/later").text
    assert message in unescape(page) and "hidden-offer" not in page and net.calls == []


def test_a_link_that_is_not_there_says_so(alice, net):
    assert "This short link does not exist." in ask(alice, "https://short.test/alice/nope").text


def test_another_page_of_this_site_is_not_called(alice, net):
    box = result_box(ask(alice, "https://short.test/dashboard").text)
    assert "page of this site" in box and net.calls == []


def test_a_click_limit_with_clicks_left_still_shows_the_destination(alice, app, net):
    make_link(app, "few", "https://example.com/few", click_limit=3, click_count=2)
    assert "https://example.com/few" in result_box(ask(alice, "https://short.test/alice/few").text)


# ---- the limits ----------------------------------------------------------------------------


def test_each_person_has_an_hourly_limit(alice, make_client, net, monkeypatch):
    monkeypatch.setattr(settings, "unshorten_per_hour", 2)
    assert ask(alice, "https://example.com/1").status_code == 200
    assert ask(alice, "https://example.com/2").status_code == 200
    third = ask(alice, "https://example.com/3")
    assert third.status_code == 429 and "Too many attempts. Try again later." in third.text
    assert net.calls == ["HEAD example.com/1", "HEAD example.com/2"]
    assert ask(alice, "").status_code == 400  # a mistake in the box does not use up the limit


def test_the_limit_is_read_from_the_environment(monkeypatch):
    assert Settings().unshorten_per_hour == 30
    monkeypatch.setenv("UNSHORTEN_PER_HOUR", "7")
    assert Settings().unshorten_per_hour == 7


# ---- a feature that can be switched off later ----------------------------------------------


def test_the_feature_is_in_the_gate_and_free_for_now():
    assert "unshorten" in features.FEATURES and features.is_free("unshorten")
    with pytest.raises(KeyError):
        features.is_free("nonsense")


def test_when_it_becomes_a_paid_feature_the_page_is_locked_and_posts_are_refused(
        alice, net, monkeypatch):
    monkeypatch.setattr(features, "PAID", frozenset({"unshorten"}))
    page = alice.get("/unshorten").text
    assert "This feature is part of a paid plan." in page and "Free for now" not in page
    assert page.count("disabled") >= 2 and 'class="lock-note"' in page
    answer = ask(alice, "https://example.com/x")
    assert answer.status_code == 400 and "paid plan" in answer.text and net.calls == []
    assert "us-result" not in answer.text


# ---- languages, scripts, names ---------------------------------------------------------------


@pytest.mark.parametrize("lang, title, nav, note", [
    ("hi", "छोटे लिंक का असली पता देखें", "असली लिंक", "निजी नेटवर्क के अंदर"),
    ("gu", "ટૂંકી લિંકનું અસલી સરનામું જુઓ", "અસલી લિંક", "ખાનગી નેટવર્કની અંદર"),
])
def test_the_page_reads_in_every_language(alice, net, lang, title, nav, note):
    net.addresses["intranet.test"] = "10.0.0.5"
    alice.cookies.set("lang", lang)
    empty = alice.get("/unshorten").text
    assert title in empty and f'href="/unshorten">{nav}</a>' in empty
    assert "Unshorten a link" not in empty and "Free for now" not in empty
    for english in ("Paste the short link", "We follow the redirects"):
        assert english not in empty
    page = ask(alice, "https://intranet.test/x").text
    assert note in page and "points inside a private network" not in page
    assert "Path it followed" not in page and "Original link" not in page


@pytest.mark.parametrize("lang, digits", [("hi", "१"), ("gu", "૧")])
def test_numbers_are_written_in_the_languages_own_digits(alice, net, lang, digits):
    alice.cookies.set("lang", lang)
    box = result_box(ask(alice, "https://example.com/x").text)
    assert f'us-n">{digits}</span>' in box and "200" not in box


def test_the_copy_script_is_served_and_loaded_only_on_this_page(alice):
    assert "/static/unshorten.js?v=" in alice.get("/unshorten").text
    assert "unshorten.js" not in alice.get("/dashboard").text
    js = alice.get("/static/unshorten.js")
    assert js.status_code == 200 and "us-copy" in js.text and "share_copied" in js.text


def test_nobody_can_take_unshorten_as_a_username(client):
    answer = client.post("/register", data={"username": "unshorten", "email": "u@example.com",
                                            "password": "password123"})
    assert "reserved" in answer.text


def test_the_page_style_uses_only_the_colour_variables():
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    chunk = css.split("/* ---- Unshorten page ---- */", 1)[1]
    chunk = chunk.split("/* ---- Bulk page ---- */", 1)[0]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", chunk)
    assert "var(--" in chunk
