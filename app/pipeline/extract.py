import json
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import trafilatura
from selectolax.lexbor import LexborHTMLParser

# Only the header and nav: elsewhere on the page a "logo" is usually a customer's
# or a partner's.
LOGO_CONTAINER_SELECTORS = ("header", "nav")
HERO_CONTAINER_SELECTORS = ("header", ".hero", "#hero", ".banner", ".jumbotron")
MIN_HERO_DIMENSION_PX = 96
_ICON_HINTS = ("icon", "sprite", "favicon", "badge")
_JSON_LD_TYPES = {"Organization", "Corporation", "LocalBusiness", "Product", "Service", "WebSite"}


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


def _meta_content(tree: LexborHTMLParser, **attrs) -> str | None:
    for key, value in attrs.items():
        selector = f"meta[{key.replace('_', '-')}='{value}']"
        node = tree.css_first(selector)
        if node:
            content = node.attributes.get("content")
            if content:
                return content.strip()
    return None


def _extract_json_ld(tree: LexborHTMLParser) -> list[dict]:
    results = []
    for node in tree.css("script[type='application/ld+json']"):
        try:
            data = json.loads(node.text(strip=True))
        except (json.JSONDecodeError, RecursionError):
            continue
        results.extend(item for item in _json_ld_items(data) if _json_ld_types(item) & _JSON_LD_TYPES)
    return results


def _json_ld_items(data: object) -> list[dict]:
    """JSON-LD is one object, a list of them, or an object with an @graph list."""
    items = data if isinstance(data, list) else [data]
    flat: list[dict] = []
    for item in items:
        if isinstance(item, dict):
            graph = item.get("@graph")
            flat.extend([node for node in graph if isinstance(node, dict)] if isinstance(graph, list) else [item])
    return flat


def _json_ld_types(item: dict) -> set[str]:
    types = item.get("@type")
    return {name for name in (types if isinstance(types, list) else [types]) if isinstance(name, str)}


def _image_haystack(img) -> str:
    return " ".join(
        [
            img.attributes.get("class") or "",
            img.attributes.get("id") or "",
            img.attributes.get("alt") or "",
            img.attributes.get("src") or "",
        ]
    ).lower()


def _looks_like_icon(img) -> bool:
    for attr in ("width", "height"):
        value = img.attributes.get(attr)
        if value and value.isdigit() and int(value) < MIN_HERO_DIMENSION_PX:
            return True
    return any(hint in _image_haystack(img) for hint in _ICON_HINTS)


def _is_homepage_link(href: str | None, base_url: str) -> bool:
    if not href:
        return False
    target = urlsplit(urljoin(base_url, href))
    return target.netloc == urlsplit(base_url).netloc and target.path in ("", "/")


def _extract_logo(tree: LexborHTMLParser, base_url: str) -> str | None:
    containers = [node for selector in LOGO_CONTAINER_SELECTORS for node in tree.css(selector)]

    # The image that links to the homepage is nearly always the site's own logo.
    for container in containers:
        for anchor in container.css("a"):
            if _is_homepage_link(anchor.attributes.get("href"), base_url):
                image = anchor.css_first("img")
                if image and image.attributes.get("src"):
                    return urljoin(base_url, image.attributes["src"])

    # class and id are chosen by the site's developers. alt and the file name are
    # not checked: partner images often have "logo" there.
    for container in containers:
        for image in container.css("img"):
            names = f"{image.attributes.get('class') or ''} {image.attributes.get('id') or ''}".lower()
            if "logo" in names and image.attributes.get("src"):
                return urljoin(base_url, image.attributes["src"])

    icon = tree.css_first("link[rel='icon'], link[rel='shortcut icon']")
    if icon and icon.attributes.get("href"):
        return urljoin(base_url, icon.attributes["href"])
    return None


def _extract_hero_images(tree: LexborHTMLParser, base_url: str, limit: int = 5) -> list[str]:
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
    tree = LexborHTMLParser(html)

    title_node = tree.css_first("title")
    title = title_node.text(strip=True) if title_node else None

    meta_description = _meta_content(tree, name="description")
    og_title = _meta_content(tree, property="og:title")
    og_description = _meta_content(tree, property="og:description")
    og_image = _meta_content(tree, property="og:image")
    if og_image:
        og_image = urljoin(url, og_image)

    json_ld = _extract_json_ld(tree)

    logo_url = _extract_logo(tree, url)
    hero_images = [img for img in _extract_hero_images(tree, url) if img != logo_url]
    if not hero_images and og_image:
        hero_images = [og_image]

    main_text = trafilatura.extract(html, url=url, favor_recall=True) or ""
    if not main_text.strip():
        # trafilatura finds nothing on some very short pages
        for tag in tree.css("script, style, noscript"):
            tag.decompose()
        main_text = tree.body.text(separator=" ", strip=True) if tree.body else ""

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
