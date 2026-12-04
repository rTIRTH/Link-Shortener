"""Ask a question on the Guide page: free keyword search over the Guide cards (no AI)."""
import re
from pathlib import Path
from urllib.parse import quote

import pytest

from app import guide_search
from app.routers import guide as guide_router
from tests.test_guide import SECTIONS


def results(page: str) -> list[str]:
    """The ids of the cards the search suggested, best first."""
    block = page[page.index('id="answers"'):] if 'id="answers"' in page else ""
    block = block[:block.index("</section>")] if block else ""
    return re.findall(r'<a class="btn small ghost" href="#(\w+)">', block)


def ask(client, question: str, lang: str | None = None) -> str:
    if lang:
        client.cookies.set("lang", lang)
    return client.get(f"/guide?q={quote(question)}").text


# the card that should come FIRST for a question (typed the way people really ask)
QUESTIONS = [
    # English
    ("en", "how do I add a password to my link", "password"),
    ("en", "make my link private", "password"),
    ("en", "stop the link after 100 visits", "limit"),
    ("en", "I want my link to expire next week", "schedule"),
    ("en", "get an email when my link is clicked", "alerts"),
    ("en", "notify me when it reaches 500 clicks", "alerts"),
    ("en", "group my links with labels", "tags"),
    ("en", "hide a link without deleting it", "archive"),
    ("en", "change where my link goes", "edit"),
    ("en", "fix a wrong address", "edit"),
    ("en", "I made a mistake in the url", "edit"),
    ("en", "pause a link", "edit"),
    ("en", "delete a link", "archive"),
    ("en", "my link should stop working on 1 January", "schedule"),
    ("hi", "लिंक डिलीट कैसे करें", "archive"),
    ("gu", "લિંક ડિલીટ કેવી રીતે કરવી", "archive"),
    ("en", "make a copy of a link", "duplicate"),
    ("en", "show a message before people go to the site", "preview"),
    ("en", "track my facebook ads", "utm"),
    ("en", "how many people clicked my link", "analytics"),
    ("en", "which countries are my visitors from", "analytics"),
    ("en", "download a QR code", "share"),
    ("en", "send my link on whatsapp", "share"),
    ("en", "change many links together", "bulk"),
    ("en", "select all links and edit them", "bulk"),
    ("en", "upload a csv file", "data"),
    ("en", "export my links to excel", "data"),
    ("en", "how do I add many links from a file", "data"),
    ("en", "is this website safe", "safety"),
    ("en", "shorten a long url", "create"),
    ("en", "custom alias", "create"),
    # Hindi
    ("hi", "पासवर्ड कैसे लगाएँ", "password"),
    ("hi", "लिंक पर पासवर्ड लगाना है", "password"),
    ("hi", "100 क्लिक के बाद लिंक बंद करना है", "limit"),
    ("hi", "लिंक की समाप्ति तारीख कैसे तय करें", "schedule"),
    ("hi", "ईमेल अलर्ट कैसे पाएँ", "alerts"),
    ("hi", "टैग कैसे लगाएँ", "tags"),
    ("hi", "पुराने लिंक छिपाएँ", "archive"),
    ("hi", "लिंक का पता कैसे बदलें", "edit"),
    ("hi", "लिंक की कॉपी बनाएँ", "duplicate"),
    ("hi", "यूटीएम अभियान ट्रैकिंग", "utm"),
    ("hi", "कितने लोगों ने क्लिक किया", "analytics"),
    ("hi", "क्यूआर कोड डाउनलोड करें", "share"),
    ("hi", "व्हाट्सएप पर लिंक भेजें", "share"),
    ("hi", "कई लिंक एक साथ बदलें", "bulk"),
    ("hi", "सीएसवी फ़ाइल से लिंक जोड़ें", "data"),
    ("hi", "यह लिंक सुरक्षित है या नहीं", "safety"),
    # Gujarati
    ("gu", "પાસવર્ડ કેવી રીતે લગાવવો", "password"),
    ("gu", "૧૦૦ ક્લિક પછી લિંક બંધ કરવી", "limit"),
    ("gu", "ઇમેઇલ ચેતવણી કેવી રીતે મેળવવી", "alerts"),
    ("gu", "ટૅગ કેવી રીતે લગાવવો", "tags"),
    ("gu", "ક્યુઆર કોડ ડાઉનલોડ કરો", "share"),
    ("gu", "ઘણી લિંક એકસાથે બદલો", "bulk"),
    ("gu", "ફાઇલમાંથી લિંક ઉમેરો", "data"),
    ("gu", "લિંકનું સરનામું બદલો", "edit"),
    # Hindi / Gujarati typed in English letters
    ("en", "password kaise lagaye", "password"),
    ("en", "qr code kaise banaye", "share"),
    ("en", "click limit lagao", "limit"),
    ("en", "csv se link kaise daale", "data"),
    ("en", "link ko expire kaise kare", "schedule"),
]


@pytest.mark.parametrize("lang,question,expected", QUESTIONS)
def test_the_right_card_comes_first(client, lang, question, expected):
    found = results(ask(client, question, lang))
    assert found and found[0] == expected, (question, found)


# ---------- the Ask box ----------

def test_the_ask_box_is_on_the_guide_for_everyone(client, make_client):
    for visitor in (client, make_client()):
        page = visitor.get("/guide").text
        assert re.search(r'<form class="guide-ask" method="get" action="/guide#answers"', page)
        assert 'name="q"' in page and "Search the guide" in page and "Try asking:" in page
        assert 'id="answers"' not in page                          # no results before a question


def test_nothing_that_was_there_moved(client):
    page = client.get("/guide").text
    assert page.count('class="guide-card"') == len(SECTIONS)
    assert page.index("guide-ask") < page.index('class="guide-card"')   # the box is above them
    for name in SECTIONS:
        assert f'id="{name}"' in page


def test_the_example_questions_are_links_that_work(client):
    page = client.get("/guide").text
    examples = re.findall(r'<a class="chip" href="/guide\?q=([^"#]+)#answers">', page)
    assert len(examples) == 5
    wanted = ["password", "limit", "data", "bulk", "share"]
    for query, card in zip(examples, wanted, strict=True):
        assert results(client.get(f"/guide?q={query}").text)[0] == card, query


@pytest.mark.parametrize("lang", ["hi", "gu"])
def test_the_example_questions_work_in_every_language(client, lang):
    client.cookies.set("lang", lang)
    page = client.get("/guide").text
    examples = re.findall(r'<a class="chip" href="/guide\?q=([^"#]+)#answers">', page)
    assert len(examples) == 5
    for query, card in zip(examples, ["password", "limit", "data", "bulk", "share"], strict=True):
        assert results(client.get(f"/guide?q={query}").text)[0] == card, query


# ---------- the results ----------

def test_results_show_the_card_in_the_visitors_language_with_a_way_to_the_original(client):
    page = ask(client, "password kaise lagaye", "hi")
    block = page[page.index('id="answers"'):page.index("</section>", page.index('id="answers"'))]
    assert "पासवर्ड" in block and "<ol" in block and "Open in the guide" not in block
    assert "गाइड में खोलें" in block and 'href="#password"' in block
    assert 'id="password"' in page                                   # the original card is below


def test_at_most_three_cards_are_suggested_and_the_best_is_first(client):
    for _lang, question, _expected in QUESTIONS:
        assert len(results(ask(client, question, "en" if _lang == "en" else _lang))) <= 3


def test_a_question_nobody_can_answer_says_so_and_still_shows_the_guide(client):
    page = ask(client, "zzzz qqqq")
    assert "We could not find an answer for that." in page
    assert results(page) == [] and page.count('class="guide-card"') == len(SECTIONS)
    assert 'href="/guide">Clear search</a>' in page


@pytest.mark.parametrize("question", ["", "   ", "?!?", "the", "how do i", "१२३"])
def test_empty_or_meaningless_questions_are_harmless(client, question):
    page = client.get("/guide", params={"q": question}).text
    assert page.count('class="guide-card"') == len(SECTIONS)
    assert results(page) == []


def test_what_was_typed_is_shown_back_safely(client):
    page = ask(client, '<script>alert(1)</script> password"')
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;" in page and results(page)[0] == "password"
    assert '<input id="guide-q" name="q" type="search" value="&lt;script&gt;' in page


def test_a_very_long_question_is_cut_not_refused(client):
    page = ask(client, "password " * 500)
    assert results(page)[0] == "password"
    box = re.search(r'id="guide-q"[^>]*value="([^"]*)"', page).group(1)
    assert len(box) <= 200


def test_extra_spaces_and_capitals_do_not_matter(client):
    spaced = results(ask(client, "   PASSWORD     PROTECT   "))
    assert spaced == results(ask(client, "password protect")) and spaced


def test_a_search_does_not_use_up_the_messages_waiting_for_the_visitor(alice, monkeypatch):
    """The cards are read from a first drawing of the page; that must not eat a flash message."""
    guide_router._CARDS.clear()
    alice.post("/dashboard/links", data={"original_url": "https://example.com/a", "slug": "flash1"})
    page = alice.get("/guide?q=password").text
    assert "Created http" in page and results(page)[0] == "password"


def test_the_cards_are_read_once_per_language(client, monkeypatch):
    guide_router._CARDS.clear()
    ask(client, "password", "en")
    ask(client, "limit", "en")
    ask(client, "password", "hi")
    assert sorted(guide_router._CARDS) == ["en", "hi"]
    drawn = []
    real = guide_router.render
    monkeypatch.setattr(guide_router, "render",
                        lambda *a, **k: drawn.append(1) or real(*a, **k))
    ask(client, "tags", "en")
    assert len(drawn) == 1                                      # only the page that is shown


def test_a_search_works_for_a_logged_in_person_too(alice):
    assert results(alice.get("/guide?q=csv").text)[0] == "data"


# ---------- the engine ----------

def test_every_card_is_read_from_the_page_in_every_language(client):
    for lang in ("en", "hi", "gu"):
        client.cookies.set("lang", lang)
        cards = guide_search.parse_cards(client.get("/guide").text)
        assert [c["id"] for c in cards] == SECTIONS
        for card in cards:
            assert card["title"] and card["intro"] and 3 <= len(card["steps"]) <= 5, (lang, card)


def test_every_card_has_keywords_in_english_hindi_gujarati_and_typed_in_english_letters():
    assert set(guide_search.KEYWORDS) == set(SECTIONS)
    for card, text in guide_search.KEYWORDS.items():
        assert re.search(r"[A-Za-z]{3}", text) and re.search("[\u0900-\u097F]{3}", text), card
        assert re.search("[\u0A80-\u0AFF]{3}", text), card
        assert len([w for w in text.split(",") if w.strip()]) >= 15, card


def test_native_digits_and_punctuation_are_understood():
    assert guide_search.words("१००, क्लिक!") == ["100", "क्लिक"]
    assert guide_search.words("Passwords?") == ["password"]
    assert guide_search.words("पासवर्ड्स") == ["पासवर्ड्स"]          # vowel signs are not cut


def test_a_word_in_a_card_title_beats_a_word_only_in_its_text():
    cards = [
        {"id": "password", "title": "Password links", "intro": "Protect", "steps": ["one"]},
        {"id": "create", "title": "Create a link", "intro": "x", "steps": ["a password box"]},
    ]
    assert [c["id"] for c in guide_search.rank("password", cards)][0] == "password"


def test_very_common_words_alone_never_decide(client):
    page = client.get("/guide?q=link+website+url").text
    assert results(page) == []


def test_the_search_costs_nothing_and_needs_no_outside_service():
    source = Path("app/guide_search.py").read_text(encoding="utf-8")
    assert "httpx" not in source and "anthropic" not in source.lower() and "requests" not in source


def test_the_style_uses_only_the_colour_variables():
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    block = css[css.index("/* ---- Guide: ask a question"):]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgb\(|hsl\(", block)
