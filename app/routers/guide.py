from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from .. import guide_search
from ..database import get_db
from ..deps import get_current_user
from ..i18n import get_lang
from ..models import User
from ..templating import render

router = APIRouter()

# The Guide cards in each language, read once from the page itself (they never change while the
# server runs). A search then needs no database, no AI and no network.
_CARDS: dict[str, list[dict]] = {}


def guide_cards(request: Request, user: User | None) -> list[dict]:
    lang = get_lang(request)
    if lang not in _CARDS:
        waiting = list(request.session.get("_flashes", []))  # drawing the page uses them up
        page = render(request, "guide.html", user, q="", results=None).body.decode()
        if waiting:
            request.session["_flashes"] = waiting
        _CARDS[lang] = guide_search.parse_cards(page)
    return _CARDS[lang]


@router.get("/guide")
def guide(
    request: Request,
    q: str = Query(""),
    user: User | None = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """The Features / Guide page: what each feature does, with simple steps. Open to everyone.

    With ?q=... it also shows the best-matching cards for that question, above the Guide."""
    q = " ".join(q.split())[:200]
    if not q:
        return render(request, "guide.html", user, q="", results=None)
    results = guide_search.rank(q, guide_cards(request, user))
    return render(request, "guide.html", user, q=q, results=results)
