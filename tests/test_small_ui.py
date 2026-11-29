"""Small things: two links that are now buttons, and a tighter top bar on narrow phones."""
import re
from pathlib import Path

import tinycss2

CSS = Path("app/static/style.css").read_text(encoding="utf-8")


def make(client, slug="lnk"):
    return client.post("/dashboard/links", data={
        "original_url": "https://example.com/" + slug, "slug": slug})


def blocks(selector):
    """The declarations of every top-level rule that lists `selector`."""
    found = []
    for rule in tinycss2.parse_stylesheet(CSS, skip_whitespace=True, skip_comments=True):
        if rule.type == "qualified-rule":
            names = [s.strip() for s in tinycss2.serialize(rule.prelude).split(",")]
            if selector in names:
                found.append(tinycss2.serialize(rule.content))
    return found


def media(query, containing):
    """The body of the @media block with this query that mentions `containing`."""
    for rule in tinycss2.parse_stylesheet(CSS, skip_whitespace=True, skip_comments=True):
        if rule.type == "at-rule" and rule.lower_at_keyword == "media" \
                and query in tinycss2.serialize(rule.prelude):
            body = tinycss2.serialize(rule.content)
            if containing in body:
                return body
    raise AssertionError(f"no @media {query} with {containing}")


# ---------- "Download QR as SVG" in the share pop-up ----------

def test_the_svg_download_is_a_button_in_the_popup(alice):
    make(alice)
    html = alice.get("/dashboard").text
    box = html[html.index('class="sd-top"'):html.index('id="share-status"')]
    link = re.search(r'<a [^>]*id="share-qr-svg"[^>]*>.*?</a>', box, re.S).group(0)
    assert "btn ghost has-icon sd-wide" in link and "download" in link
    assert "<svg" in link and "Download QR as SVG" in link   # an icon, and the same words
    assert '<p class="sd-note"><a' not in html                # no longer a plain text link


def test_the_svg_button_sits_below_the_other_two_across_the_full_width():
    assert "grid-column: 1 / -1" in " ".join(blocks(".sd-top .sd-wide"))


def test_the_script_still_finds_the_svg_button():
    js = Path("app/static/share.js").read_text(encoding="utf-8")
    assert "share-qr-svg" in js


# ---------- the top bar on narrow phones ----------

def test_the_name_never_breaks_onto_two_lines():
    assert "white-space: nowrap" in " ".join(blocks(".brand"))


def test_the_narrow_rules_only_change_size_and_spacing():
    narrow = media("max-width: 480px", ".brand")
    assert ".topbar" in narrow and ".brand" in narrow and ".modebtn" in narrow
    props = set(re.findall(r"([a-z-]+)\s*:", narrow))
    allowed = {"padding", "gap", "font-size", "width", "height", "margin-right", "vertical-align",
               "flex-wrap", "min-width"}
    assert props <= allowed, props - allowed                         # no colours, no layout moves


def test_the_bar_still_wraps_instead_of_overflowing():
    assert "flex-wrap: wrap" in " ".join(blocks(".topbar"))
    assert "flex-wrap: wrap" in media("max-width: 480px", ".brand")  # the links, if they must


def test_the_one_link_buttons_wrap_instead_of_pushing_the_page_wide():
    rule = " ".join(blocks(".selection-actions"))
    assert "flex-wrap: wrap" in rule and "max-width: 100%" in rule
    assert "flex: 0 0 auto" in rule                                  # still never stretched


def test_the_wrapped_icon_row_stays_at_the_right_edge_where_its_menus_fit():
    """On a phone the mode / language / avatar group wraps under the name. Its menus open
    leftwards from their button, so left-aligned they ran off the screen."""
    assert "margin-left: auto" in " ".join(blocks(".topbar-right"))


# ---------- the refreshed look (palette, shapes, soft outlines) ----------

def decl(selector, prop, last=False):
    """The value of `prop` in the first (or last) top-level rule listing `selector`."""
    for body in (blocks(selector)[::-1] if last else blocks(selector)):
        found = re.search(rf"(?:^|[;\s]){re.escape(prop)}\s*:\s*([^;]+)", body)
        if found:
            return found.group(1).strip()
    raise AssertionError(f"{selector} does not set {prop}")


def test_the_default_palette_is_the_calm_indigo_one():
    root = blocks(":root")[0]
    for name, value in (("paper", "#eef0f8"), ("card", "#f8f9fc"), ("ink", "#1b1f3b"),
                        ("line", "#dde0ee"), ("accent", "#3340c4"), ("head", "#edeff8"),
                        ("danger", "#a4262c"), ("err-bg", "#fdecec"), ("ok-bg", "#ddf3e5")):
        assert re.search(rf"--{name}:\s*{value};", root), name


def test_buttons_fields_and_cards_have_the_new_shapes():
    assert decl(".btn", "border-radius") == "10px" and decl(".btn", "min-height") == "42px"
    assert decl(".btn.small", "min-height") == "36px"
    assert decl("input", "border-radius") == "10px"
    for selector in (".panel", ".tablewrap", ".create"):
        assert decl(selector, "border-radius") == "16px", selector
    assert decl(".viewtabs", "border-radius") == "12px"
    assert decl("th", "padding") == "12px 16px"


def test_buttons_get_a_flat_soft_outline_unless_the_scheme_wants_its_gradient():
    assert "background: var(--ring-fill, var(--edge))" in blocks(".btn::before")[0]
    root = " ".join(blocks(":root"))
    assert "--ring-fill: linear-gradient(color-mix(" in root and "--ring: 1px" in root
    assert "--danger-bg: var(--err-bg)" in root
    # Classic and Neon switch the variables off, so buttons fall back to the gradient edge
    scheme = " ".join(blocks(':root[data-scheme="classic"]') + blocks(':root[data-scheme="neon"]'))
    assert "--ring-fill: initial" in scheme and "--danger-bg: initial" in scheme
    assert "--ring: 1.5px" in scheme


def test_the_avatar_ring_and_the_bars_keep_their_gradient():
    assert decl(".avatar-btn::before", "background", last=True) == "var(--edge)"
    assert decl(".rk-bar i", "background") == "var(--edge)"


def test_delete_gets_a_soft_red_fill_in_the_default_look_and_stays_clear_in_the_schemes():
    danger = " ".join(blocks(".btn.danger"))
    assert "background: var(--danger-bg, var(--card))" in danger
    assert "--ring-fill: var(--danger-ring)" in danger
