import json
import logging
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import trafilatura
from selectolax.parser import HTMLParser

logger = logging.getLogger(__name__)

LOGO_HINTS = ("logo",)
# Where to look for the site's own brand mark. Deliberately NOT "any <img> on
# the page" -- confirmed live that scanning the whole page picks up unrelated
# logos mentioned elsewhere (a customer-logo carousel, a partner-integration
# icon grid), e.g. stripe.com's "logo" match was a Hertz case-study image and
# mailchimp.com's was a WooCommerce integration icon.
LOGO_CONTAINER_SELECTORS = ("header", "nav")
HERO_CONTAINER_SELECTORS = ("header", ".hero", "#hero", ".banner", ".jumbotron")
# Below this declared size (px) an <img> is almost certainly a UI icon, not
# hero photography -- confirmed live on airbnb.com/mailchimp.com, where small
# nav/search-bar/integration icons filled every hero_images slot.
MIN_HERO_DIMENSION_PX = 96
_ICON_HINTS = ("icon", "sprite", "favicon", "badge")


@dataclass
class PageExtract:
    url: str
    title: str | None = None
    meta_description: str | None = None
    og_title: str | None = None
    og_description: str | None = None
    og_image: str | None = None
    json_ld: list[dict] = field(default_factory=list)
    main_text: str = ""
    logo_url: str | None = None
    hero_images: list[str] = field(default_factory=list)


def _meta_content(tree: HTMLParser, **attrs) -> str | None:
    for key, value in attrs.items():
        selector = f"meta[{key.replace('_', '-')}='{value}']"
        node = tree.css_first(selector)
        if node:
            content = node.attributes.get("content")
            if content:
                return content.strip()
    return None


def _extract_json_ld(tree: HTMLParser) -> list[dict]:
    results = []
    interesting_types = {"Organization", "LocalBusiness", "Product", "WebSite"}
    for node in tree.css("script[type='application/ld+json']"):
        raw = node.text(strip=True)
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            item_types = item.get("@type")
            if isinstance(item_types, str):
                item_types = [item_types]
            if item_types is None or interesting_types.intersection(item_types):
                results.append(item)
    return results


def _image_haystack(img) -> str:
    return " ".join([
        img.attributes.get("class") or "",
        img.attributes.get("id") or "",
        img.attributes.get("alt") or "",
        img.attributes.get("src") or "",
    ]).lower()


def _looks_like_icon(img) -> bool:
    for attr in ("width", "height"):
        value = img.attributes.get(attr)
        if value and value.isdigit() and int(value) < MIN_HERO_DIMENSION_PX:
            return True
    return any(hint in _image_haystack(img) for hint in _ICON_HINTS)


def _is_homepage_link(href: str | None, base_url: str) -> bool:
    if not href:
        return False
    absolute = urljoin(base_url, href)
    return urlparse(absolute).netloc == urlparse(base_url).netloc and urlparse(absolute).path in ("", "/")


def _extract_logo(tree: HTMLParser, base_url: str) -> str | None:
    # Pass 1: an <img> inside a link back to the homepage -- the near-universal
    # convention for a site's own logo, and immune to the filename/alt-text
    # false positives pass 2 is prone to (confirmed live: a Mailchimp
    # partner-integration image living in the same header, whose *filename*
    # happened to be "Logo_Woo_color.png", beat a plain "logo" substring check).
    for selector in LOGO_CONTAINER_SELECTORS:
        for container in tree.css(selector):
            for link in container.css("a"):
                if _is_homepage_link(link.attributes.get("href"), base_url):
                    img = link.css_first("img")
                    if img and img.attributes.get("src"):
                        return urljoin(base_url, img.attributes["src"])

    # Pass 2: fall back to a "logo" hint, but only in class/id -- a deliberate
    # developer choice (class="logo", id="site-logo") -- not alt text or the
    # src filename, which is just whatever asset name a CMS happened to assign
    # and matches unrelated images too often (see above).
    for selector in LOGO_CONTAINER_SELECTORS:
        for container in tree.css(selector):
            for img in container.css("img"):
                hint_haystack = " ".join([
                    img.attributes.get("class") or "",
                    img.attributes.get("id") or "",
                ]).lower()
                if any(hint in hint_haystack for hint in LOGO_HINTS):
                    src = img.attributes.get("src")
                    if src:
                        return urljoin(base_url, src)

    icon = tree.css_first("link[rel='icon'], link[rel='shortcut icon']")
    if icon and icon.attributes.get("href"):
        return urljoin(base_url, icon.attributes["href"])
    return None


def _extract_hero_images(tree: HTMLParser, base_url: str, limit: int = 5) -> list[str]:
    images: list[str] = []
    seen: set[str] = set()
    for selector in HERO_CONTAINER_SELECTORS:
        for container in tree.css(selector):
            for img in container.css("img"):
                if _looks_like_icon(img):
                    continue
                src = img.attributes.get("src") or img.attributes.get("data-src")
                if not src:
                    continue
                absolute = urljoin(base_url, src)
                if absolute not in seen:
                    seen.add(absolute)
                    images.append(absolute)
                if len(images) >= limit:
                    return images
    return images


def extract_page(url: str, html: str) -> PageExtract:
    tree = HTMLParser(html)

    title_node = tree.css_first("title")
    title = title_node.text(strip=True) if title_node else None

    meta_description = _meta_content(tree, name="description")
    og_title = _meta_content(tree, property="og:title")
    og_description = _meta_content(tree, property="og:description")
    og_image = _meta_content(tree, property="og:image")
    if og_image:
        og_image = urljoin(url, og_image)

    json_ld = _extract_json_ld(tree)

    main_text = trafilatura.extract(html, url=url, favor_recall=True) or ""
    if not main_text.strip():
        # Graceful degradation: trafilatura sometimes yields nothing on thin/atypical
        # pages -- fall back to raw visible body text rather than losing the page.
        body = tree.body
        main_text = body.text(separator=" ", strip=True) if body else ""

    logo_url = _extract_logo(tree, url)
    hero_images = [img for img in _extract_hero_images(tree, url) if img != logo_url]
    if not hero_images and og_image:
        hero_images = [og_image]

    return PageExtract(
        url=url,
        title=title,
        meta_description=meta_description,
        og_title=og_title,
        og_description=og_description,
        og_image=og_image,
        json_ld=json_ld,
        main_text=main_text,
        logo_url=logo_url,
        hero_images=hero_images,
    )
