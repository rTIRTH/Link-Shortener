"""Search the Guide: type a question, get the best-matching Guide cards. No AI, no cost.

The cards are read from the Guide page itself (in the visitor's language), so the answers can never
drift away from what the Guide says. Each card also has a list of KEYWORDS: other ways people ask
for the same thing, in English, Hindi, Gujarati and Hindi/Gujarati typed in English letters
("password kaise lagaye"). The keywords of every language are always searched together, so a Hindi
question works even when the page is in English.

How a card is scored (the same words are never counted twice):
  * a word of the question that is in the card's title ........ 6 points
  * a word of the question that is a keyword of the card ...... 4 points
  * a word that is only somewhere in the card's text .......... 1 point
  * a whole keyword phrase or title found in the question ..... +6 points
Very common words ("link", "website") count a quarter. Cards below 60% of the best score, or
without at least one real keyword, are left out; at most three are shown.
"""
import html
import re
import unicodedata

from .i18n import ascii_digits

MAX_RESULTS = 3
MIN_SCORE = 4  # at least one keyword
KEEP = 0.6  # a card is shown if it scores at least this share of the best card
MAX_WORDS = 30  # a longer question is cut

# Other ways to ask for each Guide card (the ids are the ones in templates/guide.html).
KEYWORDS: dict[str, str] = {
    "create": (
        "shorten, short link, make a link, create, new link, long url, long address, "
        "alias, custom alias, paste, छोटा लिंक, लिंक बनाएं, लिंक बनाना, लंबा यूआरएल, "
        "नया लिंक, कस्टम नाम, एलियास, छोटा करें, ટૂંકી લિંક, લિંક બનાવો, લિંક બનાવવી, "
        "નવી લિંક, લાંબું યુઆરએલ, ટૂંકાવો, કસ્ટમ નામ, link banao, link kaise banaye, "
        "chhota link, short karo, link banana"
    ),
    "schedule": (
        "schedule, start time, end time, expire, expires, expiry, expiration, ends, "
        "starts, date, time, deadline, valid until, timer, next week, limited time, "
        "शेड्यूल, समय, तारीख, शुरू होने, समाप्ति, एक्सपायर, कब तक, अवधि, समाप्त होने, "
        "तारीख तय, શેડ્યૂલ, સમય, તારીખ, શરૂ થવા, સમાપ્તિ, એક્સપાયર, ક્યાં સુધી, સમાપ્ત "
        "થવા, expire kaise, tarikh, samay, kab tak, date lagao, band ho jaye, expiry, "
        "stop working, stops working, from date, until date, काम करना बंद, काम बंद, કામ "
        "કરવાનું બંધ, કામ બંધ, stop on date"
    ),
    "password": (
        "password, protect, protected, private, lock, locked, secret, secure, restrict, "
        "passcode, पासवर्ड, लॉक, गुप्त, निजी, ताला, पासवर्ड से, પાસવર્ડ, લૉક, ખાનગી, "
        "ગુપ્ત, password lagana, password kaise lagaye, password lagao, lock karo, "
        "password laga"
    ),
    "limit": (
        "click limit, limit, maximum clicks, max clicks, stop after, after clicks, "
        "visits, visitors, used up, first 100, क्लिक सीमा, सीमा, अधिकतम, कितने क्लिक, "
        "विज़िट, क्लिक के बाद, क्लिक पूरे, ક્લિક મર્યાદા, મર્યાદા, મહત્તમ, કેટલા ક્લિક, "
        "મુલાકાત, ક્લિક પછી, kitne click, limit lagao, click limit, kitni baar, visits "
        "ke baad"
    ),
    "alerts": (
        "alert, alerts, email alert, notify, notification, notified, tell me, email me, "
        "inform, milestone, limit reached, अलर्ट, ईमेल अलर्ट, सूचना, नोटिफिकेशन, ईमेल "
        "भेजें, ईमेल आए, અલર્ટ, ઇમેઇલ ચેતવણી, સૂચના, નોટિફિકેશન, ઇમેઇલ મોકલો, ઇમેઇલ "
        "આવે, alert kaise, email aaye, notification, bata do, reaches clicks, reached "
        "clicks, hits clicks, reaches 100"
    ),
    "tags": (
        "tag, tags, label, labels, group, groups, category, organise, organize, folder, "
        "filter, sort, टैग, लेबल, समूह, श्रेणी, फ़िल्टर, व्यवस्थित, ટૅગ, ટેગ, લેબલ, "
        "જૂથ, શ્રેણી, ફિલ્ટર, tag lagao, group karo, label lagao"
    ),
    "archive": (
        "archive, archived, hide, hidden, put away, restore, unarchive, not delete, "
        "without deleting, old links, declutter, remove from list, आर्काइव, छिपाएं, "
        "छुपाना, पुराने लिंक, बहाल, वापस लाएं, हटाए बिना, આર્કાઇવ, છુપાવો, જૂની લિંક, "
        "પાછી લાવો, કાઢ્યા વગર, archive karo, chhupao, delete kiye bina, delete, "
        "deleted, remove, trash, हटाएं, मिटाएं, डिलीट, कचरा, કાઢી નાખો, ડિલીટ, દૂર કરો, "
        "કચરો, delete karo, hatao"
    ),
    "edit": (
        "edit, change, update, modify, destination, where it goes, change address, "
        "wrong address, fix link, change url, history, switch off, turn off, "
        "deactivate, activate, on off, संपादित, बदलें, बदलाव, अपडेट, गंतव्य, पता बदलें, "
        "ठीक करें, चालू बंद, बंद करें, ફેરફાર, બદલો, અપડેટ, ગંતવ્ય, સરનામું બદલો, "
        "સુધારો, ચાલુ બંધ, બંધ કરો, edit kaise, badlo, url change, badalna, pause, "
        "resume, disable, enable, turn on, mistake, typo, wrong, correct, रोकें, फिर से "
        "चालू, गलती, गलत, सही करें, રોકો, ફરી ચાલુ, ભૂલ, ખોટું, સાચું કરો, galti, rok "
        "do"
    ),
    "duplicate": (
        "duplicate, copy, clone, same settings, make a copy, similar link, copy of a "
        "link, डुप्लिकेट, कॉपी, नकल, एक जैसा लिंक, प्रति, ડુપ્લિકેટ, કૉપિ, નકલ, એકસરખી "
        "લિંક, copy banao, duplicate kaise, nakal"
    ),
    "preview": (
        "preview, preview page, message before redirect, show a message, intro page, "
        "warning page, continue button, owner message, landing, प्रीव्यू, पूर्वावलोकन, "
        "संदेश, आगे बढ़ें, पहले दिखाएं, પ્રિવ્યૂ, પૂર્વદર્શન, સંદેશ, આગળ વધો, પહેલાં "
        "બતાવો, preview page, message dikhao"
    ),
    "utm": (
        "utm, campaign, campaigns, tracking, track source, facebook, instagram, ads, "
        "advertising, marketing, google analytics, source medium, newsletter, utm "
        "builder, यूटीएम, अभियान, कैंपेन, ट्रैकिंग, विज्ञापन, मार्केटिंग, स्रोत, "
        "યુટીએમ, અભિયાન, કેમ્પેઇન, ટ્રેકિંગ, જાહેરાત, માર્કેટિંગ, સ્ત્રોત, campaign "
        "track, ads track, utm kaise"
    ),
    "analytics": (
        "analytics, statistics, stats, graph, chart, report, how many clicks, who "
        "clicked, visitors, countries, country, city, device, devices, browser, "
        "heatmap, compare, unique visitors, activity log, referrer, traffic, insights, "
        "एनालिटिक्स, आंकड़े, ग्राफ, चार्ट, रिपोर्ट, कितने क्लिक, किसने क्लिक, देश, शहर, "
        "डिवाइस, तुलना, એનાલિટિક્સ, આંકડા, ગ્રાફ, ચાર્ટ, રિપોર્ટ, કેટલા ક્લિક, કોણે "
        "ક્લિક, દેશ, શહેર, ડિવાઇસ, સરખામણી, people, people clicked, लोगों, कितने लोग, "
        "લોકોએ, કેટલા લોકો, kitne log, click count, stats dekho, kisne click"
    ),
    "share": (
        "share, qr, qr code, qrcode, barcode, scan, download qr, whatsapp, telegram, "
        "facebook, send link, svg, png, logo, colours, colors, popup, शेयर, साझा, "
        "क्यूआर, क्यूआर कोड, स्कैन, व्हाट्सएप, भेजें, डाउनलोड, रंग, लोगो, શેર, ક્યુઆર, "
        "ક્યુઆર કોડ, સ્કેન, વોટ્સએપ, મોકલો, ડાઉનલોડ, રંગ, લોગો, qr code kaise, whatsapp "
        "pe bhejo, share karo, qr banao"
    ),
    "bulk": (
        "bulk, many links, multiple links, several links, all links, at once, together, "
        "same setting, batch, mass, select all, edit selected, bulk edit, change many, "
        "बल्क, कई लिंक, सभी लिंक, एक साथ, साथ में, एक जैसी सेटिंग, चुने हुए, બલ્ક, ઘણી "
        "લિંક, બધી લિંક, એકસાથે, સાથે, એકસરખી સેટિંગ, પસંદ કરેલી, bulk edit, ek saath, "
        "sab links, kai link"
    ),
    "unshorten": (
        "unshorten, unshort, expand, expand link, expand url, url expander, link expander, "
        "original link, real link, real address, where does it go, where does this link go, "
        "destination of a short link, reveal, redirect chain, see destination, "
        "अनशॉर्टन, असली लिंक, असली पता, लिंक कहाँ जाता है, मूल लिंक, लिंक खोलकर देखें, "
        "અનશોર્ટન, અસલી લિંક, અસલી સરનામું, લિંક ક્યાં જાય છે, મૂળ લિંક, "
        "asli link dekho, link kahan jata hai, asli address, link kya hai, link kyan jay che"
    ),
    "data": (
        "import, export, csv, spreadsheet, excel, file, upload, backup, many links from "
        "file, bring links, migrate, last import, आयात, निर्यात, सीएसवी, एक्सेल, फ़ाइल, "
        "फाइल, अपलोड, बैकअप, फ़ाइल से लिंक, फ़ाइल से कई लिंक, इंपोर्ट, एक्सपोर्ट, આયાત, "
        "નિકાસ, સીએસવી, એક્સેલ, ફાઇલ, અપલોડ, બેકઅપ, ફાઇલમાંથી લિંક, ફાઇલમાંથી ઘણી લિંક, "
        "ઇમ્પોર્ટ, એક્સપોર્ટ, csv se link, import kaise, excel file"
    ),
    "install": (
        "install, install app, app, phone app, mobile app, home screen, add to home screen, pwa, "
        "android, iphone, download the app, shortcut icon, full screen, "
        "ऐप, ऐप इंस्टॉल, फ़ोन में ऐप, होम स्क्रीन, मोबाइल ऐप, इंस्टॉल करें, "
        "એપ, એપ ઇન્સ્ટોલ, ફોનમાં એપ, હોમ સ્ક્રીન, મોબાઇલ એપ, ઇન્સ્ટોલ કરો, "
        "app kaise install kare, phone me app, home screen par lagao, app ketle install karvi"
    ),
    "safety": (
        "safety, safe, unsafe, blocked, blocklist, warning, dangerous, spam, scam, "
        "phishing, malware, trusted, security check, does not answer, सुरक्षा, "
        "सुरक्षित, असुरक्षित, ब्लॉक, चेतावनी, खतरनाक, स्पैम, फ़िशिंग, जाँच, સલામતી, "
        "અસુરક્ષિત, બ્લૉક, જોખમી, સ્પામ, ફિશિંગ, તપાસ, safe hai, spam link, સુરક્ષિત"
    ),
}

# Words that carry no meaning of their own in a question.
STOPWORDS = frozenset("""
a an the how do does did can could should would i me my we you your to of in on for at by and or
with what where when why which is are was be it its this that these those from as if so about
please want need like get make
कैसे का की के में है हैं को से और मैं मेरा मेरी मेरे कर करें करना सकता सकते क्या कौन यह वह पर
કેવી રીતે નો ની ના માં છે ને થી અને હું મારી મારું મારા કરવું કરો શું કયો આ તે પર
kaise ka ki ke mein hai ko se aur main mera meri kya kar karo karna
""".split())

# Words that are in nearly every card ("link") or ask for nothing in particular ("make", "add"):
# they help a little, but must not decide the answer. A card's own keywords still count in full.
WEAK = frozenset("""
link links url website site make add create new
लिंक यूआरएल बनाएं बनाना बनाओ जोड़ें जोड़ना
લિંક યુઆરએલ બનાવો ઉમેરો
banao banana
""".split())


def _clean(text: str) -> str:
    """Lowercase, native digits -> 0-9, punctuation -> spaces. Letters and the vowel signs of
    Hindi / Gujarati are kept together (a plain \\w would cut a word at every vowel sign)."""
    text = ascii_digits(unicodedata.normalize("NFC", text or "")).lower()
    text = text.replace("\u0901", "\u0902").replace("\u093c", "")  # ँ -> ं, and no dot under letters
    return "".join(" " if unicodedata.category(ch)[0] in "PSZC" else ch for ch in text)


def _stem(word: str) -> str:
    """A rough English stem so 'passwords' finds 'password'. Other scripts are left alone."""
    if not word.isascii() or len(word) <= 4:
        return word
    for ending, short in (("ies", "y"), ("ing", ""), ("es", ""), ("ed", ""), ("s", "")):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            if ending == "s" and word.endswith("ss"):
                continue
            return word[: -len(ending)] + short
    return word


def words(text: str) -> list[str]:
    return [_stem(w) for w in _clean(text).split() if w]


def _same(word: str, term: str) -> bool:
    """Equal, or one is the start of the other (suffixes: पासवर्ड / पासवर्ड्स, settings / setting)."""
    if word == term:
        return True
    shortest = min(len(word), len(term))
    if word.isascii() and term.isascii():
        return shortest >= 4 and (word.startswith(term) or term.startswith(word))
    return shortest >= 3 and (word.startswith(term) or term.startswith(word))


def _keyword_terms(card_id: str) -> tuple[list[str], list[str]]:
    """(single words, whole phrases) of a card's keywords, cleaned the same way as questions."""
    singles, phrases = [], []
    for item in KEYWORDS.get(card_id, "").split(","):
        parts = [w for w in words(item) if w not in STOPWORDS]
        if len(parts) == 1:
            if parts[0] in WEAK and len(words(item)) > 1:
                continue  # "make a link" is left with only "link": that alone says nothing
            singles.append(parts[0])
        elif parts:
            phrases.append(" ".join(parts))
    return singles, phrases


_TERMS = {card_id: _keyword_terms(card_id) for card_id in KEYWORDS}


def parse_cards(page: str) -> list[dict]:
    """The Guide cards of a rendered Guide page: id, title, intro and steps, as plain text."""
    def plain(fragment: str) -> str:
        return " ".join(html.unescape(re.sub(r"<[^>]+>", "", fragment)).split())

    cards = []
    for found in re.finditer(
        r'<section class="guide-card" id="(\w+)">\s*<h2>(.*?)</h2>\s*<p class="muted">(.*?)</p>'
        r'\s*<ol class="steps">(.*?)</ol>', page, re.S,
    ):
        cards.append({
            "id": found.group(1), "title": plain(found.group(2)), "intro": plain(found.group(3)),
            "steps": [plain(li) for li in re.findall(r"<li>(.*?)</li>", found.group(4), re.S)],
        })
    return cards


def rank(question: str, cards: list[dict]) -> list[dict]:
    """The best cards for a question (at most MAX_RESULTS), best first. May be empty."""
    asked = words(question)[:MAX_WORDS]
    asked = [w for w in dict.fromkeys(asked) if w not in STOPWORDS and not w.isdigit()]
    if not asked:
        return []
    whole = " ".join(asked)
    scored = []
    for card in cards:
        singles, phrases = _TERMS.get(card["id"], ([], []))
        title_words = words(card["title"])
        text_words = words(" ".join([card["intro"], *card["steps"]]))
        score, keyword_hit = 0.0, False
        for word in asked:
            weight = 0.25 if word in WEAK else 1.0
            points = 0.0
            if any(_same(word, t) for t in title_words):
                points = 6 * weight
                keyword_hit = keyword_hit or weight == 1.0
            if any(_same(word, t) for t in singles):
                points, keyword_hit = max(points, 4), True
            if points == 0 and any(_same(word, t) for t in text_words):
                points = 1 * weight
            score += points
        for phrase in phrases:
            if phrase in whole:
                score, keyword_hit = score + 6, True
        if " ".join(title_words) and " ".join(title_words) in whole:
            score, keyword_hit = score + 6, True
        if score >= MIN_SCORE and (keyword_hit or score >= 2 * MIN_SCORE):
            scored.append((score, card))
    if not scored:
        return []
    scored.sort(key=lambda pair: -pair[0])
    best = scored[0][0]
    return [card for score, card in scored if score >= best * KEEP][:MAX_RESULTS]
