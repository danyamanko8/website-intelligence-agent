"""Finds the few pages that say most about a company: about, contact, products, services."""

import logging
import re
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree.ElementTree import Element, ParseError

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring
from selectolax.lexbor import LexborHTMLParser

from app import http_client
from app.config import get_settings
from app.pipeline.ratelimit import throttle
from app.pipeline.robots import is_allowed

logger = logging.getLogger(__name__)

# In the order the page budget is spent. A phrase is matched word by word, and
# "*" at the end of a word stands for any ending.
KEYWORDS: dict[str, list[str]] = {
    "about": [
        "about", "aboutus", "company", "über uns", "uber uns", "ueber uns", "a propos", "apropos", "acerca",
        "sobre", "chi siamo", "о нас", "про нас", "pro nas", "o nas", "o kompanii", "про компанію", "о компании",
    ],
    "contact": ["contact*", "kontakt*", "contatt*", "контакт*", "зв'язок", "зв'язку", "zvyazku"],
    "products": ["product", "products", "productos", "produkt*", "prodott*", "catalog*", "продукц*", "каталог*"],
    "services": ["service", "services", "dienstleistung*", "servicios", "servizi", "послуг*", "услуг*"],
}  # fmt: skip

# Words that make a page something else even if a keyword is there too: the terms
# of service, a blog post about customer service.
_OTHER_PAGES = {
    "terms", "privacy", "policy", "legal", "cookie", "cookies", "blog", "news", "press", "article", "articles",
    "careers", "jobs", "help", "docs", "login", "signin", "signup",
}  # fmt: skip

_MAX_CHILD_SITEMAPS = 3


def discover_extra_pages(base_url: str, homepage_html: str) -> list[str]:
    candidates = _from_sitemap(base_url) or _from_links(base_url, homepage_html)

    unique: dict[str, tuple[str, str]] = {}
    for url, category in candidates:
        key = _page_key(url)
        if key != _page_key(base_url):
            unique.setdefault(key, (url, category))
    return _pick(list(unique.values()), get_settings().max_discovered_pages)


def _from_sitemap(base_url: str) -> list[tuple[str, str]]:
    root = _fetch_sitemap(urljoin(base_url, "/sitemap.xml"))
    if root is None:
        return []

    if root.tag.rsplit("}", 1)[-1] == "sitemapindex":
        children = [url for url in _locations(root) if _same_site(url, base_url)][:_MAX_CHILD_SITEMAPS]
        roots = [child for url in children if (child := _fetch_sitemap(url)) is not None]
    else:
        roots = [root]

    urls = [url for tree in roots for url in _locations(tree) if _same_site(url, base_url)]
    return [(url, category) for url in urls if (category := categorize(url))]


def _fetch_sitemap(url: str) -> Element | None:
    if not is_allowed(url):
        return None
    throttle(url)
    try:
        response = http_client.get(url)
        return fromstring(response.content) if response.is_success else None
    except (*http_client.REQUEST_ERRORS, ParseError, DefusedXmlException) as exc:
        logger.info("no usable sitemap at %s: %s", url, exc)
        return None


def _locations(root: Element) -> list[str]:
    return [node.text.strip() for node in root.iter() if node.tag.rsplit("}", 1)[-1] == "loc" and node.text]


def _from_links(base_url: str, html: str) -> list[tuple[str, str]]:
    candidates = []
    for anchor in LexborHTMLParser(html).css("nav a, footer a, header a"):
        url = urljoin(base_url, anchor.attributes.get("href") or "")
        category = categorize(url, anchor.text(strip=True))
        if category and _same_site(url, base_url):
            candidates.append((url, category))
    return candidates


def categorize(url: str, link_text: str = "") -> str | None:
    """Looks at the path and the link text, never at the domain: every page of
    productschool.com would be a product otherwise."""
    path_words = _words(unquote(urlsplit(url).path))
    if _OTHER_PAGES.intersection(path_words):
        return None
    for words in (path_words, _words(link_text)):
        for category, phrases in KEYWORDS.items():
            if any(_has_phrase(words, phrase.split()) for phrase in phrases):
                return category
    return None


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+(?:'[^\W_]+)?", text.casefold().replace("’", "'"))


def _has_phrase(words: list[str], phrase: list[str]) -> bool:
    return any(
        all(_matches(word, part) for word, part in zip(words[start:], phrase, strict=False))
        for start in range(len(words) - len(phrase) + 1)
    )


def _matches(word: str, pattern: str) -> bool:
    return word.startswith(pattern[:-1]) if pattern.endswith("*") else word == pattern


def _site(url: str) -> str:
    return urlsplit(url).netloc.lower().removeprefix("www.")


def _same_site(url: str, base_url: str) -> bool:
    return urlsplit(url).scheme in ("http", "https") and _site(url) == _site(base_url)


def _page_key(url: str) -> str:
    parts = urlsplit(url)
    return f"{_site(url)}{parts.path.rstrip('/')}?{parts.query}"


def _pick(candidates: list[tuple[str, str]], limit: int) -> list[str]:
    """Takes one page per category in turn, the shortest path first, so ten links
    to single services do not push out the about page."""
    by_category = {
        category: sorted((url for url, found in candidates if found == category), key=_depth) for category in KEYWORDS
    }
    picked = []
    for turn in range(limit):
        picked.extend(urls[turn] for urls in by_category.values() if turn < len(urls))
    return picked[:limit]


def _depth(url: str) -> int:
    return len([segment for segment in urlsplit(url).path.split("/") if segment])
