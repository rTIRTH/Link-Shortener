"""The stats page's activity log (every change of a link, latest first behind a button) and the
day view."""

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.activity import EVENT_CAP, day_state, link_events
from app.models import Click, Link, LinkEdit, LinkToggle, utcnow

IST = ZoneInfo("Asia/Kolkata")


def make(client, slug="lnk"):
    return client.post(
        "/dashboard/links", data={"original_url": "https://example.com/page", "slug": slug}
    )


def tweak(app, slug="lnk", **fields):
    with app.state.session_factory() as db:
        link = db.query(Link).filter_by(slug=slug).one()
        for name, value in fields.items():
            setattr(link, name, value)
        db.commit()
        return link.id


def add_click(app, when, slug="lnk", device="desktop"):
    with app.state.session_factory() as db:
        link = db.query(Link).filter_by(slug=slug).one()
        db.add(Click(link_id=link.id, clicked_at=when, device=device))
        db.commit()


def link_id(app, slug="lnk"):
    with app.state.session_factory() as db:
        return db.query(Link).filter_by(slug=slug).one().id


def add_changes(app, slug="lnk", switches=0, edits=0):
    """Give a link some history: `switches` on/off changes and `edits` destination changes."""
    base = utcnow() - timedelta(hours=5)
    with app.state.session_factory() as db:
        link = db.query(Link).filter_by(slug=slug).one()
        link.created_at = base - timedelta(hours=1)  # the link is older than its changes
        for i in range(switches):
            db.add(LinkToggle(link_id=link.id, active=i % 2 == 1, at=base + timedelta(minutes=i)))
        for i in range(edits):
            db.add(LinkEdit(link_id=link.id, old_url=f"https://old.example.com/{i}",
                            new_url=f"https://new.example.com/{i}",
                            at=base + timedelta(minutes=i, seconds=30)))
        db.commit()


def activity_page(client, app, slug="lnk"):
    return client.get(f"/dashboard/links/{link_id(app, slug)}").text


def log_section(page):
    return page.split("<h2>Activity log", 1)[1].split("</section>", 1)[0]


def parts(page):
    """(rows inside the 'earlier changes' box, rows shown outside it) of the activity log."""
    section = log_section(page)
    if '<details class="more-changes">' not in section:
        return [], re.findall(r"<li>", section)
    inside = section.split('<details class="more-changes">', 1)[1].split("</details>", 1)
    return re.findall(r"<li>", inside[0]), re.findall(r"<li>", inside[1])


def at(day: datetime, hour: int, minute: int = 0) -> datetime:
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0)


# ---- the daily state of a link --------------------------------------------------------------

NOW = datetime(2026, 11, 9, 18, 0, tzinfo=timezone.utc)
TODAY = NOW.date()


def fake(created, starts=None, expires=None):
    return SimpleNamespace(created_at=created, starts_at=starts, expires_at=expires)


def test_unscheduled_link_is_active_every_day_including_the_day_it_was_made():
    link = fake(NOW - timedelta(days=3, hours=5))
    for back in range(0, 4):
        assert day_state(link, TODAY - timedelta(days=back), timezone.utc, NOW) == "active"


def test_a_link_made_a_second_ago_is_active():
    link = fake(NOW - timedelta(seconds=1))
    assert day_state(link, TODAY, timezone.utc, NOW) == "active"
    assert day_state(fake(NOW), TODAY, timezone.utc, NOW) == "active"


def test_scheduled_then_partly_active_then_active():
    link = fake(NOW - timedelta(days=5), starts=at(NOW, 12))
    assert day_state(link, TODAY - timedelta(days=1), timezone.utc, NOW) == "scheduled"
    assert day_state(link, TODAY, timezone.utc, NOW) == "partial"  # went live at 12:00 today


def test_active_then_partly_active_then_expired():
    link = fake(NOW - timedelta(days=5), expires=at(NOW - timedelta(days=1), 12))
    assert day_state(link, TODAY - timedelta(days=2), timezone.utc, NOW) == "active"
    assert day_state(link, TODAY - timedelta(days=1), timezone.utc, NOW) == "partial"
    assert day_state(link, TODAY, timezone.utc, NOW) == "expired"


def test_link_that_starts_later_today_is_scheduled_so_far_today():
    link = fake(NOW - timedelta(days=2), starts=at(NOW, 22))  # starts after "now"
    assert day_state(link, TODAY, timezone.utc, NOW) == "scheduled"


def test_day_state_uses_the_visitors_days():
    # live from 20:00 UTC on 8 Nov = 01:30 IST on 9 Nov: the whole IST day of 9 Nov is NOT live yet
    link = fake(NOW - timedelta(days=5), starts=datetime(2026, 11, 8, 20, 0, tzinfo=timezone.utc))
    assert day_state(link, date(2026, 11, 8), timezone.utc, NOW) == "partial"
    assert day_state(link, date(2026, 11, 8), IST, NOW) == "scheduled"
    assert day_state(link, date(2026, 11, 9), IST, NOW) == "partial"


def test_events_are_in_time_order_and_mark_the_future():
    link = fake(NOW - timedelta(days=2), starts=NOW + timedelta(days=1),
                expires=NOW + timedelta(days=3))
    events = link_events(link, NOW)
    assert [e["key"] for e in events] == ["created", "starts", "expires"]
    assert [e["future"] for e in events] == [False, True, True]


# ---- the stats page -------------------------------------------------------------------------


def test_stats_page_shows_created_time_and_the_changes_but_no_daily_table(alice, app):
    make(alice)
    tweak(app, created_at=utcnow() - timedelta(days=3))
    page = activity_page(alice, app)
    assert "Activity log" in page and "created <time" in page and "Created" in page
    assert "/day/" not in page and "Click a day to see" not in page
    assert "Showing the last" not in page and "<th>Date</th>" not in page
    assert "more-changes" not in page and "earlier change" not in page


def test_log_shows_goes_live_and_expired(alice, app):
    make(alice, "sched")
    tweak(app, "sched", created_at=utcnow() - timedelta(days=2),
          starts_at=utcnow() + timedelta(days=2))
    assert "Goes live" in activity_page(alice, app, "sched")

    make(alice, "gone")
    tweak(app, "gone", created_at=utcnow() - timedelta(days=5),
          expires_at=utcnow() - timedelta(days=2))
    assert "Expired" in activity_page(alice, app, "gone")


def test_every_kind_of_change_is_listed(alice, app):
    make(alice)
    add_changes(app, switches=2, edits=1)
    page = activity_page(alice, app)
    for words in ("Created", "Deactivated", "Activated", "Destination changed",
                  "https://old.example.com/0", "https://new.example.com/0"):
        assert words in page


def test_a_few_changes_have_no_button(alice, app):
    make(alice)
    add_changes(app, switches=9)  # 9 + created = 10: all of them fit
    page = activity_page(alice, app)
    assert "more-changes" not in page and parts(page) == ([], ["<li>"] * 10)


def test_many_changes_hide_the_older_ones_behind_a_button(alice, app):
    make(alice)
    add_changes(app, switches=12)  # 12 + created = 13: the 10 latest show, 3 wait
    page = activity_page(alice, app)
    inside, outside = parts(page)
    assert len(inside) == 3 and len(outside) == 10
    assert "Show 3 earlier changes" in page and "Hide earlier changes" in page
    assert '<summary class="btn small ghost">' in page
    box = log_section(page).split('<details class="more-changes">', 1)[1].split("</details>", 1)
    assert "Created" in box[0]  # the oldest are in the box, in time order
    assert "Created" not in box[1]


def test_one_older_change_says_change_not_changes(alice, app):
    make(alice)
    add_changes(app, switches=10)  # 10 + created = 11
    page = activity_page(alice, app)
    assert "Show 1 earlier change<" in page and "Show 1 earlier changes" not in page


def test_older_destination_changes_are_still_reachable(alice, app):
    make(alice)
    add_changes(app, edits=14)  # more than the old limit of 10
    page = activity_page(alice, app)
    box = log_section(page).split('<details class="more-changes">', 1)[1].split("</details>", 1)[0]
    assert "https://old.example.com/0" in box and "https://new.example.com/0" in box
    assert page.count("Destination changed") == 14
    assert "Show 5 earlier changes" in page


def test_the_log_lists_up_to_the_cap_of_each_kind_and_keeps_the_latest():
    link = fake(NOW - timedelta(days=2))
    toggles = [SimpleNamespace(at=NOW - timedelta(minutes=i), active=bool(i % 2))
               for i in range(EVENT_CAP + 50)]
    events = link_events(link, NOW, toggles)
    assert len(events) == 1 + EVENT_CAP
    assert events[-1]["at"] == NOW - timedelta(minutes=0)  # the newest is kept
    assert min(e["at"] for e in events[1:]) == NOW - timedelta(minutes=EVENT_CAP - 1)


def test_the_visitors_time_zone_is_still_named(alice, app):
    make(alice)
    alice.cookies.set("tz", "Asia/Kolkata")
    assert "(Asia/Kolkata)" in activity_page(alice, app)


def test_the_day_page_is_still_there_but_the_stats_page_no_longer_links_to_it(alice, app):
    make(alice)
    add_click(app, utcnow())
    lid = link_id(app)
    today = utcnow().date().isoformat()
    assert alice.get(f"/dashboard/links/{lid}/day/{today}").status_code == 200
    assert f"/day/{today}" not in alice.get(f"/dashboard/links/{lid}").text


@pytest.mark.parametrize("lang, plural, hide", [
    ("hi", "३ पिछले बदलाव दिखाएँ", "पिछले बदलाव छिपाएँ"),
    ("gu", "૩ અગાઉના ફેરફારો બતાવો", "અગાઉના ફેરફારો છુપાવો"),
])
def test_the_earlier_changes_button_is_translated(alice, app, lang, plural, hide):
    make(alice)
    add_changes(app, switches=12)
    alice.post("/language", data={"lang": lang, "next": "/"})
    page = activity_page(alice, app)
    assert plural in page and hide in page
    assert "earlier change" not in page and "Hide earlier" not in page


def test_the_button_style_needs_no_script_and_uses_only_the_colour_variables():
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    text = "\n".join(line for line in css.splitlines() if line.startswith(".more-changes"))
    for rule in (".more-changes > summary", ".more-changes[open] .when-closed",
                 ".more-changes[open] .when-open", "::-webkit-details-marker"):
        assert rule in text
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", text)


@pytest.mark.parametrize("bad", ["../../etc/passwd", "Nope/Zone", "x" * 80, "A/B/C/D", ""])
def test_a_bad_time_zone_cookie_falls_back_to_utc(alice, app, bad):
    make(alice)
    alice.cookies.set("tz", bad)
    page = alice.get(f"/dashboard/links/{link_id(app)}")
    assert page.status_code == 200 and "(UTC)" in page.text


# ---- the hourly day view --------------------------------------------------------------------


def test_day_page_shows_clicks_hour_by_hour(alice, app):
    make(alice)
    tweak(app, created_at=utcnow() - timedelta(days=4))
    day = utcnow() - timedelta(days=1)
    add_click(app, at(day, 20, 5), device="mobile")
    add_click(app, at(day, 20, 40))
    add_click(app, at(day, 3, 0))
    lid = link_id(app)

    page = alice.get(f"/dashboard/links/{lid}/day/{day.date().isoformat()}")
    assert page.status_code == 200
    assert "<title>20:00: 2</title>" in page.text and "<title>03:00: 1</title>" in page.text
    bar_chart = page.text[page.text.index("chart-bar"):page.text.index("chart-line")]
    assert bar_chart.count('class="c-bar"') == 2  # the two busy hours; quiet hours draw nothing
    assert bar_chart.count('class="c-hit"') == 24  # one hover area per hour
    assert "Busiest hour: 20:00–21:00" in page.text
    assert "3 clicks" in page.text and "<span>mobile</span>" in page.text


def test_day_page_uses_the_visitors_time_zone(alice, app):
    make(alice)
    tweak(app, created_at=utcnow() - timedelta(days=4))
    when = at(utcnow() - timedelta(days=1), 20, 10)  # 01:40 next day in India
    add_click(app, when)
    alice.cookies.set("tz", "Asia/Kolkata")
    local_day = when.astimezone(IST).date().isoformat()
    page = alice.get(f"/dashboard/links/{link_id(app)}/day/{local_day}")
    assert page.status_code == 200
    assert "<title>01:00: 1</title>" in page.text and "Busiest hour: 01:00–02:00" in page.text


def test_day_page_with_no_clicks_and_day_navigation(alice, app):
    make(alice)
    tweak(app, created_at=utcnow() - timedelta(days=3))
    lid = link_id(app)
    middle = (utcnow() - timedelta(days=1)).date()
    page = alice.get(f"/dashboard/links/{lid}/day/{middle.isoformat()}").text
    assert "No clicks on this day." in page
    assert f"/day/{(middle - timedelta(days=1)).isoformat()}" in page  # previous day
    assert f"/day/{utcnow().date().isoformat()}" in page  # next day
    today_page = alice.get(f"/dashboard/links/{lid}/day/{utcnow().date().isoformat()}").text
    assert "Next day" not in today_page


def test_day_page_rejects_bad_dates_and_other_peoples_links(alice, app, make_client):
    make(alice)
    tweak(app, created_at=utcnow() - timedelta(days=3))
    lid = link_id(app)
    for bad in ("not-a-date", "2026-13-40", (utcnow() + timedelta(days=2)).date().isoformat(),
                (utcnow() - timedelta(days=30)).date().isoformat()):
        assert alice.get(f"/dashboard/links/{lid}/day/{bad}").status_code == 404
    bob = make_client()
    bob.post("/register", data={"username": "bob", "email": "bob@example.com",
                                "password": "password123"})
    assert bob.get(f"/dashboard/links/{lid}/day/{utcnow().date().isoformat()}").status_code == 404


@pytest.mark.parametrize("lang", ["hi", "gu"])
def test_activity_pages_are_translated(alice, app, lang):
    make(alice)
    tweak(app, created_at=utcnow() - timedelta(days=2))
    lid = link_id(app)
    alice.post("/language", data={"lang": lang, "next": "/"})
    today = utcnow().date().isoformat()
    for url in (f"/dashboard/links/{lid}", f"/dashboard/links/{lid}/day/{today}"):
        page = alice.get(url).text
        assert "Activity log" not in page and "Clicks per hour" not in page
        assert "Busiest hour" not in page
