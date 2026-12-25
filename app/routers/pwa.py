"""Install on a phone: the web app manifest, the small service worker and the offline page.

The service worker does one thing only: when the internet is off, a page load shows /offline.
Nothing else is cached, so nothing private is ever kept on the phone by it.
"""
import json

from fastapi import APIRouter, Request
from fastapi.responses import Response

from ..qr import svg_text
from ..resettoken import site_url
from ..templating import render, templates

router = APIRouter()

PAPER = "#eef0f8"  # the Default look's page colour: the splash screen while the app opens
CARD = "#f8f9fc"  # ...and its top bar: the phone's toolbar colour (the page then sets its own)

MANIFEST = {
    "id": "/",
    "name": "Link Shortener",
    "short_name": "Shortener",
    "start_url": "/dashboard",
    "scope": "/",
    "display": "standalone",
    "background_color": PAPER,
    "theme_color": CARD,
    "categories": ["productivity", "utilities"],
    "icons": [
        {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png",
         "purpose": "any"},
        {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png",
         "purpose": "any"},
        {"src": "/static/icons/icon-maskable-512.png", "sizes": "512x512", "type": "image/png",
         "purpose": "maskable"},
    ],
}

WORKER = """\
// Link Shortener service worker: only an offline page. Nothing private is ever cached.
const CACHE = "ls-offline-__CSS__";
const OFFLINE = "/offline";
const FILES = [OFFLINE, "/static/style.css?v=__CSS__", "/static/favicon.svg",
               "/static/brand/logo-mark.svg"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(FILES))
    .then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys().then((names) => Promise.all(
    names.filter((n) => n.startsWith("ls-offline-") && n !== CACHE).map((n) => caches.delete(n))
  )).then(() => self.clients.claim()));
});

self.addEventListener("fetch", (event) => {
  if (event.request.mode !== "navigate") return; // only page loads; everything else is untouched
  event.respondWith(fetch(event.request).catch(() => caches.match(OFFLINE)));
});
"""


def worker_text() -> str:
    """The worker file. It carries the stylesheet's version, so every deploy refreshes its cache."""
    return WORKER.replace("__CSS__", str(templates.env.globals["css_version"]))


@router.get("/manifest.webmanifest", include_in_schema=False)
def manifest():
    return Response(json.dumps(MANIFEST), media_type="application/manifest+json",
                    headers={"Cache-Control": "public, max-age=3600"})


@router.get("/sw.js", include_in_schema=False)
def service_worker():
    # It must come from the top of the site (not /static/) so it may look after every page.
    return Response(worker_text(), media_type="text/javascript",
                    headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})


@router.get("/app-qr.svg", include_in_schema=False)
def app_qr(request: Request):
    """A QR code for the start page. A computer shows it, and a phone scans it to open the site."""
    return Response(svg_text(site_url(request) + "/"), media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=86400"})


@router.get("/offline", include_in_schema=False)
def offline(request: Request):
    # Always shown as a visitor, so nothing about a logged-in person is kept in the phone's cache.
    return render(request, "offline.html", None)
