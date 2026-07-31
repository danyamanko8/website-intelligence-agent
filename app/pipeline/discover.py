import logging
from urllib.parse import urljoin, urlparse
from xml.etree import ElementTree

import httpx
from selectolax.parser import HTMLParser

from app.config import get_settings
from app.pipeline.ratelimit import throttle

logger = logging.getLogger(__name__)

# Ordered by how informative the page tends to be for business-intelligence extraction.
# Multilingual substrings matched against both href path and link text (lowercased).
KEYWORDS_BY_CATEGORY: dict[str, list[str]] = {
    "about": [
        "about", "about-us", "aboutus", "über", "uber", "a-propos", "apropos",
        "acerca", "sobre", "chi-siamo", "про-нас", "pro-nas", "про нас",
        "o-nas", "o nas", "o-kompanii", "компані", "компания",
    ],
    "services": [
        "services", "service", "dienstleistungen", "servicios", "servizi",
        "послуги", "услуги",
    ],
    "products": [
        "products", "product", "produkte", "productos", "prodotti",
        "продукц", "каталог", "catalog", "catalogue",
    ],
    "contact": [
        "contact", "contacts", "kontakt", "contacto", "contatti",
        "контакт", "зв'язку", "zvyazku", "kontaktai",
    ],
}

_ALL_KEYWORDS = [kw for kws in KEYWORDS_BY_CATEGORY.values() for kw in kws]


def _same_domain(url: str, base_netloc: str) -> bool:
    return urlparse(url).netloc == base_netloc


def _matches_keyword(href: str, text: str) -> bool:
    haystack = f"{href.lower()} {text.lower()}"
    return any(kw in haystack for kw in _ALL_KEYWORDS)


def _from_sitemap(base_url: str) -> list[str]:
    settings = get_settings()
    sitemap_url = urljoin(base_url, "/sitemap.xml")
    throttle(sitemap_url)
    try:
        resp = httpx.get(
            sitemap_url,
            headers={"User-Agent": settings.user_agent},
            timeout=settings.request_timeout_seconds,
            follow_redirects=True,
        )
        if resp.status_code >= 400:
            return []
        root = ElementTree.fromstring(resp.content)
    except (httpx.HTTPError, ElementTree.ParseError) as exc:
        logger.info("no usable sitemap at %s: %s", sitemap_url, exc)
        return []

    base_netloc = urlparse(base_url).netloc
    locs = [el.text.strip() for el in root.iter() if el.tag.endswith("loc") and el.text]
    matches = [
        loc for loc in locs
        if _same_domain(loc, base_netloc) and _matches_keyword(loc, "")
    ]
    return matches


def _from_nav_footer(base_url: str, html: str) -> list[str]:
    tree = HTMLParser(html)
    base_netloc = urlparse(base_url).netloc
    candidates: list[str] = []
    seen: set[str] = set()

    containers = tree.css("nav a, footer a, header a")
    for a in containers:
        href = a.attributes.get("href")
        if not href or href.startswith("#") or href.startswith("mailto:") or href.startswith("tel:"):
            continue
        text = a.text(strip=True) or ""
        if not _matches_keyword(href, text):
            continue
        absolute = urljoin(base_url, href)
        if not _same_domain(absolute, base_netloc):
            continue
        if absolute not in seen:
            seen.add(absolute)
            candidates.append(absolute)
    return candidates


def discover_extra_pages(base_url: str, homepage_html: str) -> list[str]:
    settings = get_settings()
    pages = _from_sitemap(base_url)
    if not pages:
        pages = _from_nav_footer(base_url, homepage_html)

    homepage_normalized = base_url.rstrip("/")
    deduped = []
    seen: set[str] = set()
    for url in pages:
        normalized = url.rstrip("/")
        if normalized == homepage_normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(url)

    return deduped[: settings.max_discovered_pages]
