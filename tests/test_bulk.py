"""Bulk: pick links, then edit them together (the same for all at the top, single links below)."""
import importlib.util
import re
from datetime import timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app import alerts, features
from app.config import settings
from app.models import Link, LinkToggle, User, utcnow
from app.routers.bulk import MAX_BULK
from tests.conftest import register

PAID = "This feature is part of a paid plan."
URL = "https://example.com/"
PAGE = "/dashboard/bulk/edit"


@pytest.fixture()
def mail(alice, monkeypatch):
    """Email on AFTER alice exists, so alerts can be switched on; nothing really sent."""
    monkeypatch.setattr(settings, "email_backend", "console")
    monkeypatch.setattr(alerts, "send_email", lambda *a: True)


@pytest.fixture()
def four(alice, app):
    for slug in ("one", "two", "three", "four"):
        make(alice, slug)
    alice.get("/dashboard")                      # the "Created ..." messages are used up here
    return alice


def make(client, slug, **extra):
    return client.post("/dashboard/links", data={"original_url": URL + slug, "slug": slug, **extra})


def row(app, slug):
    with app.state.session_factory() as db:
        link = db.query(Link).filter_by(slug=slug).one()
        list(link.tags)
        db.expunge(link)
        return link


def lid(app, slug):
    return row(app, slug).id


def iso(delta):
    return (utcnow() + delta).isoformat()


def form(pairs):
    data = {}
    for name, value in pairs:
        data.setdefault(name, []).append(value)
    return data


def apply(client, app, slugs, **fields):
    """Post the top settings (and nothing from the cards) for these links; return the page that
    comes back after the redirects, which is where the messages are shown."""
    pairs = [("ids", lid(app, s)) for s in slugs] + list(fields.items())
    r = client.post(PAGE, data=form(pairs))
    while r.status_code == 303:
        r = client.get(r.headers["location"])
    return r


def toggles(app):
    with app.state.session_factory() as db:
        return db.query(LinkToggle).count()


def pick(client):
    return client.get("/dashboard/bulk").text


# ================= the Bulk page (pick the links) =================

def test_the_page_needs_an_account(make_client):
    assert make_client().get("/dashboard/bulk").status_code in (303, 401)


def test_the_page_lists_my_active_links_and_nobody_elses(four, app, make_client):
    bob = make_client()
    register(bob, "bobby")
    make(bob, "bobs")
    four.post("/dashboard/links/archive", data={"ids": [lid(app, "four")], "action": "archive"})
    four.get("/dashboard")
    page = pick(four)
    for slug in ("one", "two", "three"):
        assert f"/alice/{slug}<" in page
    assert "/alice/four<" not in page and "bobs" not in page and page.count('name="ids"') == 3


def test_the_tag_bar_narrows_the_list(four, app):
    make(four, "work1", tags="work")
    make(four, "work2", tags="work")
    four.get("/dashboard")
    page = four.get("/dashboard/bulk?tag=work").text
    assert "/alice/work1<" in page and "/alice/work2<" in page and "/alice/one<" not in page
    assert 'href="/dashboard/bulk?tag=work#pick"' in page


def test_an_empty_account_sees_the_empty_note_and_a_button_that_cannot_be_pressed(alice):
    page = pick(alice)
    assert "No links yet" in page and 'name="ids"' not in page
    assert re.search(r'id="pick-go"[^>]*disabled', page)


def test_the_picker_sends_the_ticked_links_to_the_editing_page(four):
    page = pick(four)
    form_tag = re.search(r'<form[^>]*id="pick-form"[^>]*>', page, re.S).group(0)
    assert 'method="get"' in form_tag and 'action="/dashboard/bulk/edit"' in form_tag
    assert f'data-max="{MAX_BULK}"' in form_tag
    assert "{n} link selected." in form_tag and "{n} links selected." in form_tag
    assert "Edit selected" in page and 'id="bulk-all"' in page and "/static/bulk.js?v=" in page


def test_the_import_button_has_an_import_icon_and_lives_here_not_on_the_dashboard(four):
    link = re.search(r'<a class="btn small ghost has-icon" href="/dashboard/links/import">'
                     r'(.*?)</a>', pick(four), re.S)
    assert link and "<svg" in link.group(1)
    assert "Import many links from a CSV file</span>" in link.group(1)
    assert 'd="M12 14V4"' in link.group(1) and 'd="m8 8 4-4 4 4"' in link.group(1)   # arrow up
    assert 'd="m8 10 4 4 4-4"' not in link.group(1)                                   # not down
    assert "/dashboard/links/import" not in four.get("/dashboard").text


def test_a_locked_import_shows_why_and_no_button(four, monkeypatch):
    monkeypatch.setattr(features, "PAID", frozenset({"csv_import"}))
    page = pick(four)
    assert 'href="/dashboard/links/import"' not in page and PAID in page


def test_a_locked_bulk_page_cannot_be_used(four, monkeypatch):
    monkeypatch.setattr(features, "PAID", frozenset({"bulk_edit"}))
    page = pick(four)
    assert PAID in page and re.search(r'name="ids"[^>]*disabled', page)
    assert re.search(r'id="pick-go"[^>]*disabled', page) and 'data-locked="1"' in page


# ================= the top bar =================

def test_bulk_sits_between_dashboard_and_guide(four, make_client):
    bar = four.get("/dashboard").text
    order = [bar.index(x) for x in ('href="/dashboard">Dashboard', 'href="/dashboard/bulk">Bulk',
                                    'href="/guide">Guide')]
    assert order == sorted(order)
    assert "/dashboard/bulk" not in make_client().get("/").text          # not for visitors


def test_on_the_narrowest_phones_it_moves_into_the_avatar_menu(four):
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    page = four.get("/dashboard").text
    assert re.search(r'<a class="menu-item menu-bulk" href="/dashboard/bulk">Bulk</a>', page)
    assert re.search(r"\.menu-bulk \{ display: none; \}", css)
    small = css[css.index("@media (max-width: 370px)"):]
    small = small[:small.index("}\n}") + 3]
    assert ".nav-bulk { display: none; }" in small and ".menu-bulk { display: block; }" in small


# ================= "Last import" =================

CSV_A = (b"original_url,slug,tags\nhttps://example.com/a1,imp-a,news\n"
         b"https://example.com/a2,imp-b,\n")
CSV_B = b"original_url,slug\nhttps://example.com/b1,imp-c\nhttps://example.com/b2,imp-d\n"


def import_file(client, data=CSV_A):
    return client.post("/dashboard/links/import", files={"file": ("links.csv", data, "text/csv")})


def test_there_is_no_last_import_chip_before_any_import(four):
    assert "Last import" not in pick(four)


def test_last_import_shows_only_the_links_of_that_import(four, app):
    import_file(four)
    four.get("/dashboard")
    page = pick(four)
    assert re.search(
        r'<a class="chip all" href="/dashboard/bulk\?last=1#pick">Last import <b>2</b>', page)
    assert page.count('name="ids"') == 6                                  # all, until it is chosen
    last = four.get("/dashboard/bulk?last=1").text
    assert last.count('name="ids"') == 2 and "/alice/imp-a<" in last and "/alice/imp-b<" in last
    assert "/alice/one<" not in last
    assert re.search(r'class="chip all on" href="/dashboard/bulk\?last=1#pick"', last)


def test_a_newer_import_takes_over(four, app):
    import_file(four)
    import_file(four, CSV_B)
    four.get("/dashboard")
    last = four.get("/dashboard/bulk?last=1").text
    assert "/alice/imp-c<" in last and "/alice/imp-d<" in last and "/alice/imp-a<" not in last


def test_imported_links_share_one_moment_and_hand_made_links_have_none(four, app):
    import_file(four)
    a, b = row(app, "imp-a"), row(app, "imp-b")
    assert a.imported_at is not None and a.imported_at == b.imported_at
    assert row(app, "one").imported_at is None
    import_file(four, CSV_B)
    assert row(app, "imp-c").imported_at >= a.imported_at


def test_an_archived_imported_link_is_not_listed_or_counted(four, app):
    import_file(four)
    four.post("/dashboard/links/archive", data={"ids": [lid(app, "imp-b")], "action": "archive"})
    four.get("/dashboard")
    last = four.get("/dashboard/bulk?last=1").text
    assert "/alice/imp-a<" in last and "/alice/imp-b<" not in last and "<b>1</b>" in last


def test_other_peoples_imports_are_not_mine(four, app, make_client):
    bob = make_client()
    register(bob, "bobby")
    import_file(bob, CSV_B)
    assert "Last import" not in pick(four)


def test_the_migration_adds_the_column_and_takes_it_away_again():
    spec = importlib.util.spec_from_file_location(
        "m0015", Path("alembic/versions/0015_imported_at.py"))
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration.revision == "0015" and migration.down_revision == "0014"
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE links (id INTEGER PRIMARY KEY, slug VARCHAR(32))"))
        conn.execute(sa.text("INSERT INTO links (slug) VALUES ('old')"))
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
        assert conn.execute(sa.text("SELECT imported_at FROM links")).scalar() is None
        with Operations.context(MigrationContext.configure(conn)):
            migration.downgrade()
        assert {c["name"] for c in sa.inspect(conn).get_columns("links")} == {"id", "slug"}
    assert hasattr(Link, "imported_at")


# ================= the dashboard's Edit button =================

def test_the_edit_button_works_for_one_or_more_links(four):
    html = four.get("/dashboard").text
    button = re.search(r'<button[^>]*id="edit-selected"[^>]*>', html).group(0)
    assert "disabled" in button and f'data-max="{MAX_BULK}"' in button
    assert "Select one or more links to edit them." in button
    assert "edit.disabled = n < 1 || n > editMax" in html


def test_edit_with_one_link_opens_its_own_edit_page(four, app):
    r = four.get(f"/dashboard/links/edit?ids={lid(app, 'one')}")
    assert r.status_code == 303
    assert r.headers["location"] == f"/dashboard/links/{lid(app, 'one')}/edit"


def test_edit_with_several_links_opens_the_bulk_page(four, app):
    one, two = lid(app, "one"), lid(app, "two")
    r = four.get(f"/dashboard/links/edit?ids={one}&ids={two}&ids={one}")
    assert r.status_code == 303 and r.headers["location"] == f"{PAGE}?ids={one}&ids={two}"
    page = four.get(r.headers["location"]).text
    assert page.count('name="ids"') == 2


def test_edit_with_nothing_ticked_explains(four):
    r = four.get("/dashboard/links/edit")
    assert r.status_code == 303 and r.headers["location"] == "/dashboard"
    assert "Select at least one link first." in four.get("/dashboard").text


def test_edit_with_somebody_elses_single_link_is_not_found(four, app, make_client):
    bob = make_client()
    register(bob, "bobby")
    make(bob, "bobs")
    assert four.get(f"/dashboard/links/edit?ids={lid(app, 'bobs')}").status_code == 404


def test_edit_never_sends_more_than_the_most_one_press_may_save(alice, app):
    with app.state.session_factory() as db:
        owner = db.query(User).one().id
        db.add_all(Link(user_id=owner, slug=f"s{n:04d}", original_url=URL + "x")
                   for n in range(MAX_BULK + 5))
        db.commit()
        ids = [i for (i,) in db.query(Link.id)]
    r = alice.get("/dashboard/links/edit?" + "&".join(f"ids={i}" for i in ids))
    assert r.headers["location"].count("ids=") == MAX_BULK


# ================= the editing page =================

def test_the_page_has_the_top_settings_and_no_tabs(four, app):
    page = four.get(f"{PAGE}?ids={lid(app, 'one')}&ids={lid(app, 'two')}").text
    assert '<details class="bulk-top" open>' in page and "Same for all selected links" in page
    for name in ("password", "start", "end", "limit", "status", "preview", "alerts", "qr"):
        box = re.search(rf'<input type="checkbox" name="change_{name}" value="1"[^>]*>', page)
        assert box and "checked" not in box.group(0), name
    assert "Same for all links" not in page and "One by one" not in page
    assert 'class="viewtabs"' not in page
    assert re.search(r'<a class="btn small ghost" href="/dashboard">← All links</a>', page)


def test_one_save_button_for_the_whole_page(four, app):
    page = four.get(f"{PAGE}?ids={lid(app, 'one')}&ids={lid(app, 'two')}").text
    inside = page[page.index('id="edit-form"'):page.index("</form>", page.index('id="edit-form"'))]
    assert inside.count('type="submit"') == 1 and "Save all links" in inside


def test_a_locked_account_sees_the_whole_page_switched_off(four, app, monkeypatch):
    monkeypatch.setattr(features, "PAID", frozenset({"bulk_edit"}))
    page = four.get(f"{PAGE}?ids={lid(app, 'one')}&ids={lid(app, 'two')}").text
    assert PAID in page and re.search(r'name="change_status"[^>]*disabled', page)
    assert re.search(r'id="edit-save"[^>]*disabled', page) and 'data-locked="1"' in page


# ================= the same for all: each setting =================

def test_a_password_goes_on_every_chosen_link(four, app, make_client):
    r = apply(four, app, ["one", "two"], change_password="1", password_action="set",
              new_password="open-sesame")
    assert "Saved 2 link(s)." in r.text
    assert row(app, "one").password_hash and row(app, "two").password_hash
    assert row(app, "three").password_hash is None
    visitor = make_client()
    assert visitor.get("/alice/one").status_code == 200                    # asks for the password
    assert visitor.post("/alice/two", data={"password": "open-sesame"}).status_code == 302
    assert visitor.get("/alice/three").status_code == 302                  # untouched


def test_the_password_can_be_taken_off_many_links(four, app):
    apply(four, app, ["one", "two"], change_password="1", password_action="set",
          new_password="secret-1")
    r = apply(four, app, ["one", "two", "three"], change_password="1", password_action="remove")
    assert "Saved 2 link(s)." in r.text                                    # "three" had none
    assert row(app, "one").password_hash is None and row(app, "two").password_hash is None


def test_a_bad_top_password_saves_nothing_and_says_so_at_the_top(four, app):
    r = apply(four, app, ["one", "two"], change_password="1", password_action="set",
              new_password="ab")
    assert r.status_code == 400 and 'role="alert"' in r.text
    assert "4-72 characters" in r.text and row(app, "one").password_hash is None


def test_start_and_end_times_for_all(four, app):
    r = apply(four, app, ["one", "two"], change_start="1", starts_at_utc=iso(timedelta(days=1)),
              change_end="1", expires_at_utc=iso(timedelta(days=9)))
    assert "Saved 2 link(s)." in r.text
    for slug in ("one", "two"):
        link = row(app, slug)
        assert link.starts_at is not None and link.expires_at is not None
    assert row(app, "three").starts_at is None


def test_an_empty_box_clears_a_time_when_its_box_is_ticked(four, app):
    apply(four, app, ["one", "two"], change_end="1", expires_at_utc=iso(timedelta(days=9)))
    assert row(app, "one").expires_at is not None
    apply(four, app, ["one", "two"], change_end="1", expires_at_utc="")
    assert row(app, "one").expires_at is None and row(app, "two").expires_at is None


def test_a_top_start_after_the_top_end_saves_nothing(four, app):
    r = apply(four, app, ["one", "two"], change_start="1", starts_at_utc=iso(timedelta(days=9)),
              change_end="1", expires_at_utc=iso(timedelta(days=1)))
    assert r.status_code == 400 and "The end time must be after the start time." in r.text
    assert row(app, "one").starts_at is None and row(app, "two").expires_at is None


def test_a_link_whose_own_time_clashes_shows_the_reason_on_its_card_and_the_rest_save(four, app):
    apply(four, app, ["one", "two"], change_end="1", expires_at_utc=iso(timedelta(days=2)))
    apply(four, app, ["two"], change_end="1", expires_at_utc=iso(timedelta(days=20)))
    # a start in 5 days is fine for "two" but would come after the end of "one"
    r = apply(four, app, ["one", "two"], change_start="1", starts_at_utc=iso(timedelta(days=5)))
    assert r.status_code == 400 and "Saved 1 link(s)." in r.text
    assert "1 link(s) were not saved." in r.text and 'class="each bad"' in r.text
    assert "The end time must be after the start time." in r.text
    assert row(app, "one").starts_at is None and row(app, "two").starts_at is not None


def test_a_click_limit_on_and_off(four, app, make_client):
    apply(four, app, ["one", "two"], change_limit="1", click_limit="2")
    assert row(app, "one").click_limit == 2 == row(app, "two").click_limit
    assert row(app, "three").click_limit is None
    visitor = make_client()
    assert [visitor.get("/alice/one").status_code for _ in range(3)] == [302, 302, 410]
    apply(four, app, ["one", "two"], change_limit="1", click_limit="")
    link = row(app, "one")
    assert link.click_limit is None and link.limit_reached_at is None
    assert visitor.get("/alice/one").status_code == 302


def test_a_limit_below_the_clicks_so_far_marks_it_reached(four, app, make_client):
    visitor = make_client()
    visitor.get("/alice/one")
    visitor.get("/alice/one")
    apply(four, app, ["one", "two"], change_limit="1", click_limit="1")
    assert row(app, "one").limit_reached_at is not None and row(app, "two").limit_reached_at is None
    assert visitor.get("/alice/one").status_code == 410


def test_a_bad_top_limit_changes_nothing_not_even_the_other_settings(four, app):
    r = apply(four, app, ["one", "two"], change_limit="1", click_limit="abc",
              change_status="1", status="off")
    assert r.status_code == 400 and 'value="abc"' in r.text                 # what was typed is kept
    assert row(app, "one").click_limit is None and row(app, "one").is_active
    assert re.search(r'name="change_limit" value="1" class="bs-toggle"\s+checked', r.text)


def test_switching_many_links_off_and_on(four, app, make_client):
    visitor = make_client()
    apply(four, app, ["one", "two"], change_status="1", status="off")
    assert not row(app, "one").is_active and not row(app, "two").is_active
    assert row(app, "three").is_active and visitor.get("/alice/one").status_code == 403
    assert toggles(app) == 2
    apply(four, app, ["one", "two", "three"], change_status="1", status="on")
    assert visitor.get("/alice/one").status_code == 302
    assert toggles(app) == 4                       # "three" was already on: no history for it


def test_visitors_see_the_change_at_once_even_when_the_link_is_cached(four, app, make_client,
                                                                      redis_fake):
    redis_fake.flushall()
    visitor = make_client()
    assert visitor.get("/alice/one").status_code == 302                      # now in the cache
    apply(four, app, ["one", "two"], change_status="1", status="off")
    assert visitor.get("/alice/one").status_code == 403
    apply(four, app, ["one", "two"], change_status="1", status="on")
    apply(four, app, ["one", "two"], change_password="1", password_action="set",
          new_password="secret-1")
    assert visitor.get("/alice/one").status_code == 200                      # now asks for it


def test_the_preview_page_on_and_off(four, app, make_client):
    apply(four, app, ["one", "two"], change_preview="1", preview="1", preview_message="Hello!")
    link = row(app, "one")
    assert link.preview is True and link.preview_message == "Hello!"
    assert row(app, "three").preview is False
    page = make_client().get("/alice/one")
    assert page.status_code == 200 and "Hello!" in page.text
    apply(four, app, ["one", "two"], change_preview="1", preview="0", preview_message="ignored")
    link = row(app, "one")
    assert link.preview is False and link.preview_message is None


def test_email_alerts_for_links_that_can_use_them_and_a_reason_on_the_others(four, app, mail):
    apply(four, app, ["one", "two"], change_limit="1", click_limit="5")
    r = apply(four, app, ["one", "two", "three"], change_alerts="1", alert_limit="1",
              alert_clicks="3")
    assert r.status_code == 400 and "Saved 2 link(s)." in r.text
    assert row(app, "one").alert_limit and row(app, "one").alert_clicks == 3
    assert row(app, "three").alert_limit is False                            # no limit: refused
    assert "Set a click limit first, then you can be told when it is reached." in r.text


def test_alerts_that_fit_no_link_say_so_on_every_card(four, app, mail):
    r = apply(four, app, ["one", "two"], change_alerts="1", alert_expiry="1")
    assert "Nothing was changed." in r.text and "2 link(s) were not saved." in r.text
    assert r.text.count("Set an end time first, then you can be told before it ends.") == 2
    assert row(app, "one").alert_expiry is False


def test_a_top_limit_and_a_top_alert_work_together(four, app, mail):
    """The alert is checked against the limit the link will have after this save."""
    r = apply(four, app, ["one", "two"], change_limit="1", click_limit="9", change_alerts="1",
              alert_limit="1")
    assert "Saved 2 link(s)." in r.text and row(app, "one").alert_limit is True


def test_a_new_limit_arms_the_limit_alert_again(four, app, mail):
    apply(four, app, ["one", "two"], change_limit="1", click_limit="5", change_alerts="1",
          alert_limit="1")
    with app.state.session_factory() as db:
        db.query(Link).filter_by(slug="one").one().alert_limit_sent_at = utcnow()
        db.commit()
    apply(four, app, ["one", "two"], change_limit="1", click_limit="9")
    assert row(app, "one").alert_limit_sent_at is None


def test_qr_colours_and_back_to_plain(four, app):
    apply(four, app, ["one", "two"], change_qr="1", qr_action="set", qr_fg="#112233",
          qr_bg="#f4f4f8")
    link = row(app, "one")
    assert (link.qr_fg, link.qr_bg) == ("#112233", "#f4f4f8") and row(app, "three").qr_fg is None
    apply(four, app, ["one", "two"], change_qr="1", qr_action="reset")
    assert row(app, "one").qr_fg is None and row(app, "two").qr_bg is None


def test_unreadable_qr_colours_are_refused_at_the_top(four, app):
    r = apply(four, app, ["one", "two"], change_qr="1", qr_action="set", qr_fg="#f4f4f8",
              qr_bg="#f4f4f6")
    assert r.status_code == 400 and row(app, "one").qr_fg is None and "Saved" not in r.text


def test_a_reset_keeps_nothing_of_the_logo(four, app):
    with app.state.session_factory() as db:
        db.query(Link).filter_by(slug="one").one().qr_logo = b"\x89PNG-not-really"
        db.commit()
    apply(four, app, ["one", "two"], change_qr="1", qr_action="reset")
    with app.state.session_factory() as db:
        assert db.query(Link).filter_by(slug="one").one().qr_logo is None


def test_settings_that_are_not_ticked_are_ignored_even_if_values_arrive(four, app):
    apply(four, app, ["one", "two"], change_status="1", status="off", click_limit="3",
          starts_at_utc=iso(timedelta(days=1)), new_password="secret-1", preview="1",
          alert_limit="1", qr_fg="#112233")
    link = row(app, "one")
    assert not link.is_active
    assert (link.click_limit, link.starts_at, link.password_hash, link.preview, link.qr_fg) \
        == (None, None, None, False, None)


def test_several_settings_change_in_one_go(four, app):
    apply(four, app, ["one", "two"], change_limit="1", click_limit="7", change_status="1",
          status="off", change_password="1", password_action="set", new_password="secret-1",
          change_end="1", expires_at_utc=iso(timedelta(days=3)))
    for slug in ("one", "two"):
        link = row(app, slug)
        assert (link.click_limit, link.is_active) == (7, False)
        assert link.password_hash and link.expires_at


def test_the_destination_and_the_short_name_never_change_from_the_top(four, app):
    before = row(app, "one")
    apply(four, app, ["one", "two"], change_status="1", status="off", change_limit="1",
          click_limit="3")
    after = row(app, "one")
    assert (after.slug, after.original_url) == (before.slug, before.original_url)


def test_ticking_nothing_changes_nothing(four, app):
    r = apply(four, app, ["one", "two"])
    assert "Nothing was changed." in r.text and row(app, "one").is_active


# ================= what is typed on a card wins over the top =================

def test_the_top_reaches_every_link_that_was_not_touched(four, app):
    one, two = lid(app, "one"), lid(app, "two")
    data = form([("ids", one), ("ids", two), (f"touched_{one}", ""), (f"touched_{two}", ""),
                 ("change_limit", "1"), ("click_limit", "50")])
    four.post(PAGE, data=data)
    assert row(app, "one").click_limit == 50 == row(app, "two").click_limit


def test_a_limit_typed_on_a_card_wins_over_the_top(four, app):
    one, two = lid(app, "one"), lid(app, "two")
    data = form([("ids", one), ("ids", two), ("change_limit", "1"), ("click_limit", "50"),
                 (f"limit_{two}", "10"), (f"touched_{two}", "limit")])
    four.post(PAGE, data=data)
    assert row(app, "one").click_limit == 50 and row(app, "two").click_limit == 10


def test_the_boxes_the_page_filled_in_from_the_top_are_just_the_top_value(four, app):
    """The page copies the top into every card as you type. Those are not 'hand' changes."""
    one, two = lid(app, "one"), lid(app, "two")
    data = form([("ids", one), ("ids", two), ("change_limit", "1"), ("click_limit", "50"),
                 (f"limit_{one}", "50"), (f"limit_{two}", "50"),
                 (f"touched_{one}", ""), (f"touched_{two}", "")])
    four.post(PAGE, data=data)
    assert row(app, "one").click_limit == 50 and row(app, "two").click_limit == 50


def test_a_hand_made_choice_equal_to_what_the_link_has_still_wins(four, app):
    """Someone puts a card back to 'on' on purpose while the top says 'off': the card wins."""
    one, two = lid(app, "one"), lid(app, "two")
    data = form([("ids", one), ("ids", two), ("change_status", "1"), ("status", "off"),
                 (f"active_{one}", "1"), (f"touched_{one}", "active"),
                 (f"active_{two}", "0")])
    four.post(PAGE, data=data)
    assert row(app, "one").is_active is True and row(app, "two").is_active is False


def test_a_password_typed_on_a_card_wins_over_the_top_password(four, app, make_client):
    one, two = lid(app, "one"), lid(app, "two")
    data = form([("ids", one), ("ids", two), ("change_password", "1"), ("password_action", "set"),
                 ("new_password", "top-secret-1"), (f"password_{two}", "card-secret-2"),
                 (f"touched_{two}", "password")])
    four.post(PAGE, data=data)
    visitor = make_client()
    assert visitor.post("/alice/one", data={"password": "top-secret-1"}).status_code == 302
    assert visitor.post("/alice/two", data={"password": "top-secret-1"}).status_code != 302
    assert visitor.post("/alice/two", data={"password": "card-secret-2"}).status_code == 302


def test_the_top_and_a_card_can_change_different_things_on_the_same_link(four, app):
    one, two = lid(app, "one"), lid(app, "two")
    data = form([("ids", one), ("ids", two), ("change_limit", "1"), ("click_limit", "50"),
                 (f"url_{one}", "https://example.org/moved"), (f"tags_{one}", "alpha"),
                 (f"active_{one}", "0"), (f"touched_{one}", "active")])
    four.post(PAGE, data=data)
    link = row(app, "one")
    assert (link.click_limit, link.original_url, link.is_active) \
        == (50, "https://example.org/moved", False)
    assert [t.name for t in link.tags] == ["alpha"] and row(app, "two").click_limit == 50


def test_a_card_that_fails_still_lets_the_top_reach_the_others(four, app):
    one, two = lid(app, "one"), lid(app, "two")
    data = form([("ids", one), ("ids", two), ("change_limit", "1"), ("click_limit", "50"),
                 (f"url_{one}", "not a web address")])
    r = four.post(PAGE, data=data)
    assert r.status_code == 400 and 'class="each bad"' in r.text
    assert row(app, "one").click_limit is None and row(app, "two").click_limit == 50


# ================= mistakes, other people, limits =================

def test_nothing_chosen_goes_back_to_bulk(four):
    r = four.post(PAGE, data={"change_status": "1", "status": "off"})
    assert r.status_code == 303 and r.headers["location"] == "/dashboard/bulk"
    assert "Select at least one link first." in pick(four)


def test_too_many_links_are_cut_to_the_most_one_press_may_save(alice, app):
    with app.state.session_factory() as db:
        owner = db.query(User).one().id
        db.add_all(Link(user_id=owner, slug=f"s{n:04d}", original_url=URL + "x")
                   for n in range(MAX_BULK + 5))
        db.commit()
        ids = [i for (i,) in db.query(Link.id)]
    r = alice.post(PAGE, data={"ids": ids, "change_status": "1", "status": "off"})
    assert r.status_code == 303
    assert f"Saved {MAX_BULK} link(s)." in alice.get(r.headers["location"]).text
    with app.state.session_factory() as db:
        assert db.query(Link).filter_by(is_active=False).count() == MAX_BULK


def test_the_same_link_ticked_twice_counts_once(four, app):
    one, two = lid(app, "one"), lid(app, "two")
    r = four.post(PAGE, data={"ids": [one, one, two], "change_status": "1", "status": "off"})
    assert "Saved 2 link(s)." in four.get(r.headers["location"]).text


def test_somebody_elses_links_are_never_touched(four, app, make_client):
    bob = make_client()
    register(bob, "bobby")
    make(bob, "bobs")
    his, mine, two = lid(app, "bobs"), lid(app, "one"), lid(app, "two")
    r = four.post(PAGE, data={"ids": [his, mine, two], "change_status": "1", "status": "off"})
    assert row(app, "bobs").is_active and not row(app, "one").is_active
    assert "Saved 2 link(s)." in four.get(r.headers["location"]).text


def test_a_logged_out_visitor_cannot_use_it(four, app, make_client):
    r = make_client().post(PAGE, data={"ids": [lid(app, "one"), lid(app, "two")],
                                       "change_status": "1", "status": "off"})
    assert r.status_code in (303, 401) and row(app, "one").is_active


def test_pressing_it_over_and_over_is_slowed_down(four, app, redis_fake):
    redis_fake.flushall()
    ids = [lid(app, "one"), lid(app, "two")]
    for _ in range(10):
        four.post(PAGE, data={"ids": ids, "change_status": "1", "status": "on"})
    four.post(PAGE, data={"ids": ids, "change_status": "1", "status": "off"})
    back = four.get(f"{PAGE}?ids={ids[0]}&ids={ids[1]}").text
    assert "Too many attempts. Try again later." in back
    assert row(app, "one").is_active


# ================= the paid-plan gate =================

def test_a_locked_account_cannot_post_by_hand(four, app, monkeypatch):
    monkeypatch.setattr(features, "PAID", frozenset({"bulk_edit"}))
    r = four.post(PAGE, data={"ids": [lid(app, "one"), lid(app, "two")],
                              "change_status": "1", "status": "off"})
    assert r.status_code == 303 and r.headers["location"] == "/dashboard/bulk"
    assert row(app, "one").is_active and PAID in pick(four)


@pytest.mark.parametrize("feature,fields", [
    ("click_limit", {"change_limit": "1", "click_limit": "5"}),
    ("preview", {"change_preview": "1", "preview": "1"}),
    ("qr_style", {"change_qr": "1", "qr_action": "set", "qr_fg": "#112233", "qr_bg": "#f4f4f8"}),
])
def test_a_locked_feature_cannot_be_switched_on_through_the_top(four, app, monkeypatch,
                                                                 feature, fields):
    monkeypatch.setattr(features, "PAID", frozenset({feature}))
    r = apply(four, app, ["one", "two"], change_status="1", status="off", **fields)
    assert r.status_code == 400 and PAID in r.text
    link = row(app, "one")
    assert link.is_active and link.click_limit is None and not link.preview and not link.qr_fg


def test_locked_alerts_cannot_be_switched_on_through_the_top(four, app, mail, monkeypatch):
    apply(four, app, ["one", "two"], change_limit="1", click_limit="5")
    monkeypatch.setattr(features, "PAID", frozenset({"alerts"}))
    r = apply(four, app, ["one", "two"], change_alerts="1", alert_limit="1")
    assert r.status_code == 400 and PAID in r.text and row(app, "one").alert_limit is False


def test_going_back_to_basics_is_always_allowed(four, app, monkeypatch):
    apply(four, app, ["one", "two"], change_limit="1", click_limit="5", change_qr="1",
          qr_action="set", qr_fg="#112233", qr_bg="#f4f4f8", change_preview="1", preview="1")
    monkeypatch.setattr(features, "PAID", frozenset({"click_limit", "preview", "qr_style"}))
    apply(four, app, ["one", "two"], change_limit="1", click_limit="", change_preview="1",
          preview="0", change_qr="1", qr_action="reset")
    link = row(app, "one")
    assert link.click_limit is None and not link.preview and link.qr_fg is None


def test_a_locked_feature_card_is_shown_switched_off_with_a_note(four, app, monkeypatch):
    monkeypatch.setattr(features, "PAID", frozenset({"click_limit"}))
    page = four.get(f"{PAGE}?ids={lid(app, 'one')}&ids={lid(app, 'two')}").text
    card = page[page.index('name="change_limit"'):page.index('name="change_status"')]
    assert "disabled" in card.split("</legend>")[0] and PAID in card


def test_without_email_the_alerts_card_says_so(four, app):
    page = four.get(f"{PAGE}?ids={lid(app, 'one')}&ids={lid(app, 'two')}").text
    card = page[page.index('name="change_alerts"'):page.index('name="change_qr"')]
    assert "which is not set up on this server yet" in card
    assert re.search(r'name="change_alerts"[^>]*disabled', page)


# ================= after an import =================

def test_after_an_import_one_button_opens_just_those_links(four, app):
    r = import_file(four)
    link = re.search(
        r'<a [^>]*href="(/dashboard/bulk/edit\?[^"]+)"[^>]*>Edit these links</a>', r.text)
    assert link, r.text
    href = link.group(1).replace("&amp;", "&")
    assert href == f"{PAGE}?ids={lid(app, 'imp-a')}&ids={lid(app, 'imp-b')}"
    page = four.get(href).text
    assert page.count('name="ids"') == 2 and "/alice/imp-a<" in page and "/alice/one<" not in page


def test_a_failed_import_offers_nothing(four):
    r = four.post("/dashboard/links/import",
                  files={"file": ("links.csv", b"original_url\nnot a url\n", "text/csv")})
    assert "Edit these links" not in r.text


def test_the_import_button_is_not_offered_when_bulk_is_locked(four, monkeypatch):
    monkeypatch.setattr(features, "PAID", frozenset({"bulk_edit"}))
    assert "Edit these links" not in import_file(four).text


# ================= languages, script, style =================

def test_the_pages_and_messages_are_translated(four, app):
    four.cookies.set("lang", "hi")
    page = pick(four)
    assert "कई लिंक बदलें" in page and "चुने हुए संपादित करें" in page
    assert "Edit many links" not in page
    r = apply(four, app, ["one", "two"], change_status="1", status="off")
    assert "२ लिंक सहेजे गए" in r.text                     # the number in Hindi digits
    four.cookies.set("lang", "gu")
    assert "ઘણી લિંક બદલો" in pick(four)


def test_the_top_bar_link_is_translated(four):
    four.cookies.set("lang", "gu")
    assert 'href="/dashboard/bulk">બલ્ક</a>' in four.get("/dashboard").text


def test_the_script_does_what_the_pages_promise():
    js = Path("app/static/bulk.js").read_text(encoding="utf-8")
    for needle in ("pick-form", "edit-form", "bulk-all", "indeterminate", "window.confirm",
                   "data-confirm", "data-locked", "classList.add('ready')", "i18n-data",
                   "touched_", "isTrusted", "refill"):
        assert needle in js, needle


def test_the_page_styles_use_only_the_colour_variables():
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    block = css[css.index("/* ---- Bulk page ---- */"):]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgb\(|hsl\(", block)
    assert ".ready .bs:not(.on) .bs-body" in block and ".bulk-top[open]" in block
