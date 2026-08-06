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


@respx.mock
def test_discover_prefers_diverse_categories_over_document_order():
    # A nav dominated by near-duplicate "services" links used to fill the whole
    # discovery budget before "about" was ever picked (confirmed live on
    # stripe.com and mailchimp.com).
    sitemap_xml = """<?xml version="1.0"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://acme.example.com/solutions/professional-services</loc></url>
      <url><loc>https://acme.example.com/services/onboarding</loc></url>
      <url><loc>https://acme.example.com/services/support</loc></url>
      <url><loc>https://acme.example.com/about-us</loc></url>
    </urlset>
    """
    respx.get("https://acme.example.com/sitemap.xml").mock(
        return_value=httpx.Response(200, content=sitemap_xml)
    )

    pages = discover_extra_pages("https://acme.example.com/", NAV_HTML)

    assert "https://acme.example.com/about-us" in pages


@respx.mock
def test_discover_expands_sitemap_index_and_ignores_xml_children():
    # Shopify's default sitemap.xml is a <sitemapindex>; its own <sitemap><loc>
    # entries (e.g. "sitemap_products_1.xml") must never be treated as page
    # candidates just because "product" is a substring of the filename
    # (confirmed live on allbirds.com).
    index_xml = """<?xml version="1.0"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://acme.example.com/sitemap_products_1.xml</loc></sitemap>
      <sitemap><loc>https://acme.example.com/sitemap_pages_1.xml</loc></sitemap>
    </sitemapindex>
    """
    products_xml = """<?xml version="1.0"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://acme.example.com/products/widget</loc></url>
    </urlset>
    """
    pages_xml = """<?xml version="1.0"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://acme.example.com/about-us</loc></url>
    </urlset>
    """
    respx.get("https://acme.example.com/sitemap.xml").mock(
        return_value=httpx.Response(200, content=index_xml)
    )
    respx.get("https://acme.example.com/sitemap_products_1.xml").mock(
        return_value=httpx.Response(200, content=products_xml)
    )
    respx.get("https://acme.example.com/sitemap_pages_1.xml").mock(
        return_value=httpx.Response(200, content=pages_xml)
    )

    pages = discover_extra_pages("https://acme.example.com/", NAV_HTML)

    assert "https://acme.example.com/products/widget" in pages
    assert "https://acme.example.com/about-us" in pages
    assert not any(p.endswith(".xml") for p in pages)
