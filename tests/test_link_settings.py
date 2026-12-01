import csv
import io
from datetime import timedelta

import pytest

from app.models import Click, Link, utcnow
from app.utils import parse_moment, validate_link_password

URL = "https://example.com/secret/page"


def iso(delta):
    return (utcnow() + delta).isoformat()


def make(client, slug="lnk", **fields):
    data = {"original_url": URL, "slug": slug, **fields}
    return client.post("/dashboard/links", data=data)


def link_row(app, slug="lnk"):
    with app.state.session_factory() as db:
        return db.query(Link).filter_by(slug=slug).one()


def click_total(app):
    with app.state.session_factory() as db:
        return db.query(Click).count()


# ---------- parsing ----------

def test_parse_moment_variants():
    assert parse_moment("", "") is None
    date_only_end = parse_moment("", "2030-05-01", end_of_day=True)
    assert (date_only_end.hour, date_only_end.minute, date_only_end.second) == (23, 59, 59)
    assert parse_moment("", "2030-05-01").hour == 0
    exact = parse_moment("2030-05-01T10:30:00.000Z", "ignored")
    assert (exact.hour, exact.minute, exact.utcoffset()) == (10, 30, timedelta(0))
    # an offset is converted to UTC
    assert parse_moment("2030-05-01T10:30:00+05:30", "").hour == 5
    for bad in ("not a date", "1999-01-01", "2500-01-01"):
        with pytest.raises(ValueError):
            parse_moment("", bad)


def test_parse_moment_reads_the_picker_format():
    got = parse_moment("", "Sunday, 11/10/2026, 09:30:15 PM")
    parts = (got.year, got.month, got.day, got.hour, got.minute, got.second)
    assert parts == (2026, 10, 11, 21, 30, 15)
    assert parse_moment("", "Monday, 12/10/2026, 12:00:00 AM").hour == 0
    assert parse_moment("", "Monday, 12/10/2026, 12:00:00 PM").hour == 12
    assert parse_moment("", "12/10/2026, 07:05 pm").minute == 5  # seconds and weekday optional
    start = parse_moment("", "Monday, 12/10/2026")  # date only: start of day...
    end = parse_moment("", "Monday, 12/10/2026", end_of_day=True)  # ...or end of day
    assert (start.hour, end.hour, end.second) == (0, 23, 59)
    for bad in ("31/02/2026", "Monday, 12/13/2026", "12/10/2026, 13:00:00 PM", "12/10/2026, 10:99"):
        with pytest.raises(ValueError):
            parse_moment("", bad)


def test_link_password_rules():
    assert validate_link_password("abcd") == "abcd"
    for bad in ("abc", "x" * 73):
        with pytest.raises(ValueError):
            validate_link_password(bad)


# ---------- start and end times ----------

def test_link_not_active_before_start(alice, app):
    make(alice, starts_at_utc=iso(timedelta(days=1)))
    r = alice.get("/alice/lnk")
    assert r.status_code == 403 and "not active yet" in r.text
    assert click_total(app) == 0


def test_link_works_after_start_time_passes(alice, app):
    make(alice, starts_at_utc=iso(timedelta(days=1)))
    with app.state.session_factory() as db:
        db.query(Link).one().starts_at = utcnow() - timedelta(minutes=1)
        db.commit()
    assert alice.get("/alice/lnk").status_code == 302


def test_start_in_the_past_is_allowed(alice):
    make(alice, starts_at_utc=iso(-timedelta(days=1)))
    assert alice.get("/alice/lnk").status_code == 302


def test_end_time_stops_the_link(alice, app):
    make(alice, expires_at_utc=iso(timedelta(hours=2)))
    assert alice.get("/alice/lnk").status_code == 302
    with app.state.session_factory() as db:
        db.query(Link).one().expires_at = utcnow() - timedelta(seconds=5)
        db.commit()
    assert alice.get("/alice/lnk").status_code == 410


def test_schedule_validation(alice):
    make(alice, "bad1", starts_at_utc=iso(timedelta(days=3)), expires_at_utc=iso(timedelta(days=2)))
    make(alice, "bad2", expires_at_utc=iso(-timedelta(hours=1)))
    make(alice, "bad3", starts_at="garbage")
    for slug in ("bad1", "bad2", "bad3"):
        assert alice.get(f"/alice/{slug}").status_code == 404


def test_visible_field_is_read_as_utc_without_javascript(alice, app):
    make(alice, expires_at="2099-12-31T08:00")
    assert link_row(app).expires_at.hour == 8


def test_cached_schedule_is_respected(alice, redis_fake):
    make(alice, starts_at_utc=iso(timedelta(days=1)))
    assert alice.get("/alice/lnk").status_code == 403
    assert alice.get("/alice/lnk").status_code == 403  # served from cache this time


# ---------- passwords ----------

def test_password_gate_hides_destination(alice, app):
    make(alice, link_password="open-sesame")
    r = alice.get("/alice/lnk")
    assert r.status_code == 200 and 'type="password"' in r.text
    assert URL not in r.text and "location" not in r.headers
    assert click_total(app) == 0  # looking at the form is not a click


def test_correct_password_redirects_and_counts_click(alice, app):
    make(alice, link_password="open-sesame")
    r = alice.post("/alice/lnk", data={"password": "open-sesame"})
    assert r.status_code == 302 and r.headers["location"] == URL
    assert click_total(app) == 1


def test_wrong_password_is_refused(alice, app):
    make(alice, link_password="open-sesame")
    r = alice.post("/alice/lnk", data={"password": "nope-nope"})
    assert r.status_code == 403 and "Wrong password" in r.text
    assert "location" not in r.headers and click_total(app) == 0


def test_password_is_stored_hashed(alice, app):
    make(alice, link_password="open-sesame")
    stored = link_row(app).password_hash
    assert stored.startswith("$2") and "open-sesame" not in stored


def test_password_guessing_is_limited(alice):
    make(alice, link_password="open-sesame")
    codes = [
        alice.post("/alice/lnk", data={"password": f"guess-{i}"}).status_code for i in range(7)
    ]
    assert codes[:5] == [403] * 5 and codes[5:] == [429, 429]
    # even the right password is refused while locked out
    assert alice.post("/alice/lnk", data={"password": "open-sesame"}).status_code == 429


def test_cache_never_leaks_a_protected_link(alice, redis_fake):
    make(alice, link_password="open-sesame")
    for _ in range(2):  # second request comes from the cache
        r = alice.get("/alice/lnk")
        assert r.status_code == 200 and "location" not in r.headers
    cached = redis_fake.get("link:alice:lnk")
    assert '"locked": true' in cached
    assert "$2" not in cached  # no password hash in Redis


def test_short_password_rejected_on_create(alice):
    make(alice, link_password="abc")
    assert alice.get("/alice/lnk").status_code == 404


def test_post_to_open_link_just_redirects_to_get(alice):
    make(alice)
    r = alice.post("/alice/lnk", data={"password": "x"})
    assert r.status_code == 303 and r.headers["location"] == "/alice/lnk"


def test_expired_protected_link_gives_410_before_password(alice, app):
    make(alice, link_password="open-sesame", expires_at_utc=iso(timedelta(hours=1)))
    with app.state.session_factory() as db:
        db.query(Link).one().expires_at = utcnow() - timedelta(minutes=1)
        db.commit()
    assert alice.get("/alice/lnk").status_code == 410
    assert alice.post("/alice/lnk", data={"password": "open-sesame"}).status_code == 410


# ---------- managing a link ----------

def edit(client, link_id=1, **fields):
    data = {"original_url": URL, "password_action": "keep", **fields}
    return client.post(f"/dashboard/links/{link_id}/edit", data=data)


def test_edit_page_shows_current_settings(alice):
    make(alice, link_password="open-sesame", starts_at_utc="2099-01-02T03:04:00Z")
    page = alice.get("/dashboard/links/1/edit")
    assert page.status_code == 200
    assert "password protected" in page.text
    assert 'value="Friday, 02/01/2099, 03:04:00 AM"' in page.text
    assert 'data-utc="2099-01-02T03:04:00+00:00"' in page.text


def test_edit_destination_updates_redirect_and_cache(alice, redis_fake):
    make(alice)
    assert alice.get("/alice/lnk").headers["location"] == URL
    assert redis_fake.get("link:alice:lnk")
    edit(alice, original_url="https://new.example.org/")
    assert redis_fake.get("link:alice:lnk") is None
    assert alice.get("/alice/lnk").headers["location"] == "https://new.example.org/"


def test_add_change_and_remove_password(alice):
    make(alice)
    assert alice.get("/alice/lnk").status_code == 302

    edit(alice, password_action="set", new_password="first-pass")
    assert alice.get("/alice/lnk").status_code == 200
    assert alice.post("/alice/lnk", data={"password": "first-pass"}).status_code == 302

    edit(alice, password_action="set", new_password="second-pass")
    assert alice.post("/alice/lnk", data={"password": "first-pass"}).status_code == 403
    assert alice.post("/alice/lnk", data={"password": "second-pass"}).status_code == 302

    edit(alice, password_action="keep")  # saving other changes keeps it
    assert alice.get("/alice/lnk").status_code == 200

    edit(alice, password_action="remove")
    assert alice.get("/alice/lnk").status_code == 302


def test_cache_cleared_when_password_added(alice, redis_fake):
    make(alice)
    alice.get("/alice/lnk")  # caches it as an open link
    edit(alice, password_action="set", new_password="first-pass")
    assert alice.get("/alice/lnk").status_code == 200  # gate shows immediately


def test_edit_schedule_and_clear_it(alice, app):
    make(alice, expires_at_utc=iso(timedelta(days=5)))
    edit(alice, starts_at_utc=iso(timedelta(days=1)), expires_at_utc=iso(timedelta(days=9)))
    assert alice.get("/alice/lnk").status_code == 403
    edit(alice)  # empty fields remove the schedule
    row = link_row(app)
    assert row.starts_at is None and row.expires_at is None
    assert alice.get("/alice/lnk").status_code == 302


def test_edit_can_expire_a_link_now(alice):
    make(alice)
    edit(alice, expires_at_utc=iso(-timedelta(minutes=1)))
    assert alice.get("/alice/lnk").status_code == 410


def test_edit_validation_keeps_old_settings(alice, app):
    make(alice, link_password="open-sesame")
    edit(alice, original_url="javascript:alert(1)")
    edit(alice, password_action="set", new_password="x")
    edit(alice, password_action="explode")
    edit(alice, starts_at_utc=iso(timedelta(days=2)), expires_at_utc=iso(timedelta(days=1)))
    row = link_row(app)
    assert row.original_url == URL and row.starts_at is None
    assert alice.post("/alice/lnk", data={"password": "open-sesame"}).status_code == 302


def test_cannot_edit_someone_elses_link(alice, make_client):
    from tests.conftest import register

    bob = make_client()
    register(bob, "bob")
    make(bob, "bobs")
    assert alice.get("/dashboard/links/1/edit").status_code == 404
    r = edit(alice, original_url="https://evil.example.org/")
    assert r.status_code == 404
    assert bob.get("/bob/bobs").headers["location"] == URL


def test_edit_requires_login(client):
    assert client.get("/dashboard/links/1/edit").status_code == 303
    assert client.post("/dashboard/links/1/edit", data={"original_url": URL}).status_code == 303


# ---------- dashboard, detail page, export ----------

def test_dashboard_shows_status_and_lock(alice, app):
    make(alice, "open1")
    make(alice, "soon1", starts_at_utc=iso(timedelta(days=2)))
    make(alice, "lock1", link_password="open-sesame")
    make(alice, "old1", expires_at_utc=iso(timedelta(days=1)))
    with app.state.session_factory() as db:
        db.query(Link).filter_by(slug="old1").one().expires_at = utcnow() - timedelta(hours=1)
        db.commit()
    page = alice.get("/dashboard").text
    for label in ("tag ok", "tag warn", "tag bad", "tag lock", "Scheduled", "Expired", "Password"):
        assert label in page
    assert 'data-utc="' in page and "/edit" in page


def test_detail_page_shows_status_and_edit_button(alice):
    make(alice, link_password="open-sesame")
    page = alice.get("/dashboard/links/1").text
    assert "Password protected" in page and "/dashboard/links/1/edit" in page


def test_csv_has_schedule_and_password_columns(alice):
    make(alice, "csv1", link_password="open-sesame", starts_at_utc="2099-01-01T00:00:00Z")
    make(alice, "csv2")
    text = alice.get("/dashboard/links/export.csv").text
    rows = {r["slug"]: r for r in csv.DictReader(io.StringIO(text))}
    assert rows["csv1"]["password_protected"] == "yes"
    assert rows["csv2"]["password_protected"] == "no"
    assert rows["csv1"]["starts_at"].startswith("2099-01-01")
    assert rows["csv2"]["starts_at"] == ""


def test_script_is_versioned(client):
    import re
    assert re.search(r'/static/app\.js\?v=[0-9a-f]{10}"', client.get("/login").text)


# ---------- dashboard table ----------

def test_edit_and_stats_live_in_the_toolbar_not_in_the_rows(alice):
    make(alice, "one1")
    page = alice.get("/dashboard").text
    first = page.index('<form method="post" id="bulk"')
    bar = page[first:page.index("</form>", first)]
    # same look as Download QR codes / Export CSV, with an icon in front of the word
    look = 'class="btn small ghost" type="submit" formmethod="get" formaction='
    assert f'{look}"/dashboard/links/edit"' in bar
    assert f'{look}"/dashboard/links/compare"' in bar
    order = ["Export CSV", ">Edit<", ">Analytics<"]
    positions = [bar.index(text) for text in order]
    assert positions == sorted(positions)
    # disabled until links are ticked (script turns them on)
    assert 'id="edit-selected"' in bar and "disabled" in bar
    # gone from the table rows
    body = page[page.index("<tbody>"):page.index("</tbody>")]
    assert ">Edit<" not in body and ">Analytics<" not in body and "btn-row" not in page


def test_edit_button_one_link_opens_its_page_several_open_the_bulk_page(alice):
    make(alice, "one1")
    make(alice, "two2")
    r = alice.get("/dashboard/links/edit?ids=1")
    assert r.status_code == 303 and r.headers["location"] == "/dashboard/links/1/edit"
    r = alice.get("/dashboard/links/edit?ids=1&ids=2")
    assert r.status_code == 303 and r.headers["location"] == "/dashboard/bulk/edit?ids=1&ids=2"
    r = alice.get("/dashboard/links/edit")
    assert r.status_code == 303 and r.headers["location"] == "/dashboard"
    assert "Select at least one link first." in alice.get("/dashboard").text


def test_stats_button_one_link_opens_its_page_several_compare(alice):
    make(alice, "one1")
    make(alice, "two2")
    r = alice.get("/dashboard/links/compare?ids=1")
    assert r.status_code == 303 and r.headers["location"] == "/dashboard/links/1"
    page = alice.get("/dashboard/links/compare?ids=1&ids=2")
    assert page.status_code == 200
    assert "Compare links" in page.text and "one1" in page.text and "two2" in page.text
    assert page.text.count('<svg class="chart-svg chart-bar"') == 2  # today by hour, and day by day
    assert "Clicks today, hour by hour" in page.text and "Clicks per day" in page.text
    assert alice.get("/dashboard/links/compare").headers["location"] == "/dashboard"


def test_compare_counts_clicks_and_ignores_other_peoples_links(alice, make_client):
    make(alice, "one1")
    make(alice, "two2")
    alice.get("/alice/one1")
    alice.get("/alice/one1")
    alice.get("/alice/two2")
    page = alice.get("/dashboard/links/compare?ids=1&ids=2").text
    assert "one1: 2" in page and "two2: 1" in page  # both links in one tooltip per slot
    bob = make_client()
    bob.post("/register", data={"username": "bob", "email": "bob@example.com",
                                "password": "password123"})
    assert bob.get("/dashboard/links/compare?ids=1&ids=2").status_code == 404
    assert bob.get("/dashboard/links/edit?ids=1").status_code == 404


def test_compare_is_limited(alice):
    for i in range(9):
        make(alice, f"link{i}")
    ids = "&".join(f"ids={i}" for i in range(1, 10))
    r = alice.get("/dashboard/links/compare?" + ids)
    assert r.status_code == 303 and r.headers["location"] == "/dashboard"
    assert "up to 8 links" in alice.get("/dashboard").text


def test_dashboard_has_no_inline_settings_panel(alice):
    make(alice, "one1")
    page = alice.get("/dashboard").text
    assert "Schedule &amp; password" not in page and "settings-row" not in page
    assert alice.post("/dashboard/links/1/settings", data={}).status_code in (404, 405)


def test_dashboard_never_nests_forms(alice):
    from html.parser import HTMLParser

    class Depth(HTMLParser):
        depth = deepest = 0

        def handle_starttag(self, tag, attrs):
            if tag == "form":
                self.depth += 1
                self.deepest = max(self.deepest, self.depth)

        def handle_endtag(self, tag):
            if tag == "form":
                self.depth -= 1

    make(alice, "one1")
    make(alice, "two2")
    parser = Depth()
    parser.feed(alice.get("/dashboard").text)
    assert parser.deepest == 1 and parser.depth == 0


def test_row_checkboxes_belong_to_the_bulk_form(alice):
    make(alice, "one1")
    assert 'name="ids" value="1" form="bulk"' in alice.get("/dashboard").text


def test_edit_page_offers_set_or_no_password_when_none_is_set(alice):
    make(alice)
    page = alice.get("/dashboard/links/1/edit").text
    assert "No password" in page and "Set a password" in page
    assert "Change the password" not in page and "Remove the password" not in page


def test_edit_page_offers_change_or_remove_when_password_is_set(alice):
    make(alice, link_password="open-sesame")
    page = alice.get("/dashboard/links/1/edit").text
    assert "Keep the current password" in page
    assert "Change the password" in page and "Remove the password" in page
    assert "Set a password" not in page


# ---------- table layout: QR button and column order ----------

def test_table_columns_are_in_the_requested_order(alice):
    make(alice, "one1")
    page = alice.get("/dashboard").text
    head = page[page.index("<thead>"):page.index("</thead>")]
    order = ["Short link", "Destination", "Clicks", "Status", "QR"]
    positions = [head.index(f">{name}<") for name in order]
    assert positions == sorted(positions)
    row = page[page.index("<tbody>"):]
    assert row.index("tag ok") < row.index("qr-btn")


def test_qr_button_downloads_the_png(alice):
    make(alice, "one1")
    page = alice.get("/dashboard").text
    assert 'href="/dashboard/links/1/qr.png?download=1"' in page
    assert 'download="one1-qr.png"' in page
    r = alice.get("/dashboard/links/1/qr.png?download=1")
    assert r.content.startswith(b"\x89PNG")
    assert r.headers["content-disposition"] == 'attachment; filename="one1-qr.png"'
    # the plain URL (used as an image on the stats page) is not forced to download
    assert "content-disposition" not in alice.get("/dashboard/links/1/qr.png").headers


def test_qr_download_is_owner_only(alice, make_client):
    from tests.conftest import register

    bob = make_client()
    register(bob, "bob")
    make(bob, "bobs")
    assert alice.get("/dashboard/links/1/qr.png?download=1").status_code == 404


# ---------- the date and time picker markup ----------

def test_pages_use_the_picker_not_the_browser_date_box(alice):
    make(alice)
    for url in ("/dashboard", "/dashboard/links/1/edit"):
        page = alice.get(url).text
        assert page.count("data-dtp") == 2 and 'type="datetime-local"' not in page
        assert 'name="starts_at_utc"' in page and 'name="expires_at_utc"' in page
        assert "/static/datetime-picker.js?v=" in page
    dashboard = alice.get("/dashboard").text
    assert 'data-kind="start"' in dashboard and 'data-kind="end"' in dashboard


def test_picker_text_without_javascript_is_read_as_utc(alice, app):
    make(alice, starts_at="Monday, 12/10/2099, 06:00:00 PM", expires_at="Tuesday, 13/10/2099")
    row = link_row(app)
    assert (row.starts_at.hour, row.starts_at.day) == (18, 12)
    assert (row.expires_at.hour, row.expires_at.minute, row.expires_at.second) == (23, 59, 59)


def test_edit_keeps_dates_when_the_prefilled_text_is_resubmitted(alice, app):
    make(alice, starts_at_utc="2099-01-02T03:04:05Z", expires_at_utc="2099-02-03T04:05:06Z")
    page = alice.get("/dashboard/links/1/edit").text
    start_text, end_text = "Friday, 02/01/2099, 03:04:05 AM", "Tuesday, 03/02/2099, 04:05:06 AM"
    assert start_text in page and end_text in page
    edit(alice, starts_at=start_text, expires_at=end_text)
    row = link_row(app)
    assert (row.starts_at.hour, row.starts_at.second) == (3, 5)
    assert (row.expires_at.hour, row.expires_at.second) == (4, 6)


def test_bad_picker_text_is_rejected(alice):
    make(alice, "bad9", starts_at="31/02/2099")
    assert alice.get("/alice/bad9").status_code == 404


def test_create_form_fields_share_one_label_layout(alice):
    page = alice.get("/dashboard").text
    assert '<span class="lbl">Custom alias' in page and '<span class="lbl">Long URL' in page
    assert 'for="link_password"' in page and 'id="link_password"' in page
    assert 'name="link_password"' in page
    assert "Times use your local time" in page
    for hint in ("(optional, your local time)", "empty means no limit"):
        assert hint not in page  # long hints wrapped and pushed the inputs out of line
