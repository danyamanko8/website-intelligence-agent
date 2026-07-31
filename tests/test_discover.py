import httpx
import respx

from app.pipeline.discover import discover_extra_pages

NAV_HTML = """
<html><body>
<nav><a href="/about">About Us</a><a href="/contact">Contact</a><a href="/random">Random</a></nav>
</body></html>
"""


@respx.mock
def test_discover_falls_back_to_nav_when_no_sitemap():
    respx.get("https://acme.example.com/sitemap.xml").mock(return_value=httpx.Response(404))

    pages = discover_extra_pages("https://acme.example.com/", NAV_HTML)

    assert pages == [
        "https://acme.example.com/about",
        "https://acme.example.com/contact",
    ]


@respx.mock
def test_discover_prefers_sitemap_matches():
    sitemap_xml = """<?xml version="1.0"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://acme.example.com/</loc></url>
      <url><loc>https://acme.example.com/about-us</loc></url>
      <url><loc>https://acme.example.com/services</loc></url>
      <url><loc>https://acme.example.com/blog/unrelated-post</loc></url>
    </urlset>
    """
    respx.get("https://acme.example.com/sitemap.xml").mock(
        return_value=httpx.Response(200, content=sitemap_xml)
    )

    pages = discover_extra_pages("https://acme.example.com/", NAV_HTML)

    assert pages == [
        "https://acme.example.com/about-us",
        "https://acme.example.com/services",
    ]


@respx.mock
def test_discover_caps_at_max_pages():
    sitemap_xml = """<?xml version="1.0"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://acme.example.com/about</loc></url>
      <url><loc>https://acme.example.com/services</loc></url>
      <url><loc>https://acme.example.com/products</loc></url>
      <url><loc>https://acme.example.com/contact</loc></url>
    </urlset>
    """
    respx.get("https://acme.example.com/sitemap.xml").mock(
        return_value=httpx.Response(200, content=sitemap_xml)
    )

    pages = discover_extra_pages("https://acme.example.com/", NAV_HTML)

    assert len(pages) == 3
