"""The login page (a card with real buttons) and the start page's QR card in the feature grid."""

import re

import pytest

from app.config import settings


@pytest.fixture()
def email_on(monkeypatch):
    monkeypatch.setattr(settings, "email_backend", "console")


@pytest.fixture()
def email_off(monkeypatch):
    monkeypatch.setattr(settings, "email_backend", "none")


def css_text():
    with open("app/static/style.css", encoding="utf-8") as handle:
        return handle.read()


def login(make_client, lang=None):
    visitor = make_client()
    if lang:
        visitor.cookies.set("lang", lang)
    return visitor.get("/login").text


# ---- the login page -------------------------------------------------------------------------


def test_the_login_form_is_in_a_card_and_is_unchanged(make_client, email_on):
    page = login(make_client)
    assert '<section class="narrow auth-card panel">' in page
    assert "<h1>Log in</h1>" in page
    assert 'name="identifier"' in page and 'type="password" name="password"' in page
    assert '<button class="btn" type="submit">Log in</button>' in page
    assert 'action="/login"' in page


def test_forgot_password_and_create_an_account_are_real_buttons(make_client, email_on):
    page = login(make_client)
    row = page.split('<div class="auth-alt">', 1)[1].split("</div>", 1)[0]
    forgot = '<a class="btn ghost" href="/forgot-password">Forgot password?</a>'
    create = '<a class="btn ghost" href="/register">Create an account</a>'
    assert forgot in row and create in row
    assert row.index(forgot) < row.index(create)  # one row, in this order
    assert page.index('type="submit">Log in</button>') < page.index('class="auth-alt"')
    assert "New here?" not in page and 'class="muted"><a href' not in page  # no plain links left


def test_without_email_only_the_create_button_shows_and_it_fills_the_row(make_client, email_off):
    page = login(make_client)
    row = page.split('<div class="auth-alt">', 1)[1].split("</div>", 1)[0]
    assert row.count("<a ") == 1 and 'href="/register">Create an account</a>' in row
    assert "/forgot-password" not in page


def test_a_wrong_password_keeps_the_card_and_both_buttons(make_client, email_on):
    visitor = make_client()
    answer = visitor.post("/login", data={"identifier": "nobody", "password": "wrong-password"})
    assert answer.status_code in (400, 429)
    assert 'class="narrow auth-card panel"' in answer.text and 'role="alert"' in answer.text
    assert answer.text.count('class="btn ghost" href="/forgot-password"') == 1
    assert 'value="nobody"' in answer.text


@pytest.mark.parametrize("lang, forgot, create", [
    ("hi", "पासवर्ड भूल गए?", "खाता बनाएँ"),
    ("gu", "પાસવર્ડ ભૂલી ગયા?", "એકાઉન્ટ બનાવો"),
])
def test_the_buttons_read_in_every_language(make_client, email_on, lang, forgot, create):
    page = login(make_client, lang)
    row = page.split('<div class="auth-alt">', 1)[1].split("</div>", 1)[0]
    assert forgot in row and create in row
    assert "Forgot password?" not in page and "Create an account" not in page


def test_the_login_card_styles_stack_on_narrow_phones_and_use_only_the_colour_variables():
    css = css_text()
    chunk = css[css.index("/* ---- the login page:"):css.index("/* ---- the offline page")]
    assert ".auth-alt { display: grid; grid-template-columns: 1fr 1fr;" in chunk
    assert ".auth-alt .btn:only-child { grid-column: 1 / -1; }" in chunk
    assert "@media (max-width: 400px) { .auth-alt { grid-template-columns: 1fr; } }" in chunk
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", chunk)


# ---- the start page ---------------------------------------------------------------------------


def test_the_qr_card_and_the_text_are_one_row_above_the_feature_cards(make_client):
    page = make_client().get("/").text
    row = page.split('<div class="hero-row">', 1)[1].split('<section class="facts">', 1)[0]
    assert row.index('<section class="hero">') < row.index('<aside class="hero-app">')
    assert row.rstrip().endswith("</div>")  # the row closes before the feature cards
    assert row.count("<aside") == 1 and row.count('<section class="hero">') == 1
    assert 'href="/register">Create a free account</a>' in row and 'href="/login">Log in</a>' in row


def test_the_qr_card_uses_the_feature_cards_three_columns():
    css = css_text()
    facts = re.search(r"\.facts \{[^}]*gap: (\d+)px (\d+)px", css)
    row = re.search(r"\.hero-row \{[^}]*grid-template-columns: repeat\(3, minmax\(0, 1fr\)\);"
                    r" column-gap: (\d+)px", css)
    assert facts and row and facts.group(2) == row.group(1)  # the same gap: the edges line up
    assert ".hero-row .hero { grid-column: 1 / span 2; }" in css
    assert "grid-column: 3; align-self: start; margin-top: 56px;" in css
    assert ".hero { padding: 56px 0 28px;" in css  # the card's top is the heading's top
    rule = css.split(".hero-app { display: grid;", 1)[1].split("}", 1)[0]
    assert not re.search(r"background|border:|padding|box-shadow", rule)  # no box: the theme shows


def test_the_qr_card_is_hidden_below_the_wide_layout():
    css = css_text()
    assert ".hero-app { display: none; }" in css
    after = css.split(".hero-app { display: none; }", 1)[1]
    assert after.lstrip().startswith("@media (min-width: 1180px) {")
