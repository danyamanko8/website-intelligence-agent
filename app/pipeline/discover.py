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

# Fill order when the discovery budget (max_discovered_pages) is smaller than
# the number of matched candidates. "about"/"contact" are the single most
# informative pages for business identity; "services" tends to produce the
# most near-duplicate nav entries (e.g. several "industries/x-services" links
# for the same offering), so it's only filled once the others are exhausted --
# confirmed live: stripe.com and mailchimp.com nav menus matched "services" 2-3x
# and left zero budget for an "about" page.
CATEGORY_PRIORITY = ["about", "contact", "products", "services"]

# A sitemap this large isn't worth pulling fully into memory just to grep a few
# keyword matches out of it.
_MAX_SITEMAP_BYTES = 5_000_000
# Sitemap indexes (the norm for larger sites, e.g. Shopify's default
# products/collections/pages split) can point at many child sitemaps -- cap how
# many we follow so one large site can't turn discovery into a slow crawl.
_MAX_CHILD_SITEMAPS = 3


def _same_domain(url: str, base_netloc: str) -> bool:
    return urlparse(url).netloc == base_netloc


def _categorize(href: str, text: str = "") -> str | None:
    haystack = f"{href.lower()} {text.lower()}"
    for category, keywords in KEYWORDS_BY_CATEGORY.items():
        if any(kw in haystack for kw in keywords):
            return category
    return None


def _fetch_sitemap_xml(url: str) -> ElementTree.Element | None:
    settings = get_settings()
    throttle(url)
    try:
        resp = httpx.get(
            url,
            headers={"User-Agent": settings.user_agent},
            timeout=settings.request_timeout_seconds,
            follow_redirects=True,
        )
        if resp.status_code >= 400:
            return None
        if len(resp.content) > _MAX_SITEMAP_BYTES:
            logger.info("skipping oversized sitemap %s (%d bytes)", url, len(resp.content))
            return None
        return ElementTree.fromstring(resp.content)
    except (httpx.HTTPError, ElementTree.ParseError) as exc:
        logger.info("no usable sitemap at %s: %s", url, exc)
        return None


def _locs(root: ElementTree.Element) -> list[str]:
    return [el.text.strip() for el in root.iter() if el.tag.endswith("loc") and el.text]


def _from_sitemap(base_url: str) -> list[tuple[str, str]]:
    """Returns (url, category) pairs discovered via sitemap.xml. Handles both a
    plain <urlset> and a <sitemapindex> pointing at child sitemaps -- previously
    a sitemap index's own <sitemap><loc> entries (e.g. Shopify's
    `sitemap_products_1.xml`) were treated the same as real page URLs. Since
    that filename contains "product", it passed the keyword filter and got
    fetched and fed to the LLM as if it were a page (confirmed live on
    allbirds.com)."""
    sitemap_url = urljoin(base_url, "/sitemap.xml")
    root = _fetch_sitemap_xml(sitemap_url)
    if root is None:
        return []

    base_netloc = urlparse(base_url).netloc
    root_tag = root.tag.rsplit("}", 1)[-1]  # strip the XML namespace

    if root_tag == "sitemapindex":
        child_sitemap_urls = _locs(root)[:_MAX_CHILD_SITEMAPS]
        page_locs: list[str] = []
        for child_url in child_sitemap_urls:
            child_root = _fetch_sitemap_xml(child_url)
            if child_root is not None:
                page_locs.extend(_locs(child_root))
    else:
        page_locs = _locs(root)

    matches: list[tuple[str, str]] = []
    for loc in page_locs:
        if loc.endswith(".xml") or not _same_domain(loc, base_netloc):
            continue
        category = _categorize(loc)
        if category:
            matches.append((loc, category))
    return matches


def _from_nav_footer(base_url: str, html: str) -> list[tuple[str, str]]:
    tree = HTMLParser(html)
    base_netloc = urlparse(base_url).netloc
    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()

    containers = tree.css("nav a, footer a, header a")
    for a in containers:
        href = a.attributes.get("href")
        if not href or href.startswith("#") or href.startswith("mailto:") or href.startswith("tel:"):
            continue
        text = a.text(strip=True) or ""
        category = _categorize(href, text)
        if not category:
            continue
        absolute = urljoin(base_url, href)
        if not _same_domain(absolute, base_netloc):
            continue
        if absolute not in seen:
            seen.add(absolute)
            candidates.append((absolute, category))
    return candidates


def _select_diverse(candidates: list[tuple[str, str]], limit: int) -> list[str]:
    """Round-robins across CATEGORY_PRIORITY instead of taking the first `limit`
    matches in document order, so one over-represented category can't consume
    the whole discovery budget with near-duplicates before a more informative
    category is ever picked."""
    buckets: dict[str, list[str]] = {category: [] for category in CATEGORY_PRIORITY}
    for url, category in candidates:
        if category in buckets:
            buckets[category].append(url)

    selected: list[str] = []
    round_idx = 0
    while len(selected) < limit:
        added_this_round = False
        for category in CATEGORY_PRIORITY:
            bucket = buckets[category]
            if round_idx < len(bucket):
                selected.append(bucket[round_idx])
                added_this_round = True
                if len(selected) >= limit:
                    break
        if not added_this_round:
            break
        round_idx += 1
    return selected


def discover_extra_pages(base_url: str, homepage_html: str) -> list[str]:
    settings = get_settings()
    candidates = _from_sitemap(base_url)
    if not candidates:
        candidates = _from_nav_footer(base_url, homepage_html)

    homepage_normalized = base_url.rstrip("/")
    deduped: list[tuple[str, str]] = []
    seen: set[str] = set()
    for url, category in candidates:
        normalized = url.rstrip("/")
        if normalized == homepage_normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append((url, category))

    return _select_diverse(deduped, settings.max_discovered_pages)
