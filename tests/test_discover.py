import httpx
import pytest
import respx

from app.pipeline.discover import categorize, discover_extra_pages

HOME = "https://acme.example.com/"
NAV = """
<nav><a href="/about">About Us</a><a href="/contact">Contact</a><a href="/random">Random</a>
<a href="mailto:sales@acme.example.com">Contact sales</a><a href="https://other.example.com/about">Partner</a></nav>
"""


def sitemap(*urls, root="urlset", item="url"):
    entries = "".join(f"<{item}><loc>{url}</loc></{item}>" for url in urls)
    return f'<{root} xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</{root}>'


@pytest.fixture(autouse=True)
def web():
    with respx.mock(assert_all_called=False) as router:
        router.get(path="/robots.txt").mock(return_value=httpx.Response(404))
        yield router


def serve_sitemap(web, content, url=f"{HOME}sitemap.xml"):
    return web.get(url).mock(return_value=httpx.Response(200, content=content))


def test_links_are_used_without_a_sitemap(web):
    web.get(f"{HOME}sitemap.xml").mock(return_value=httpx.Response(404))

    assert discover_extra_pages(HOME, NAV) == [f"{HOME}about", f"{HOME}contact"]


def test_sitemap_comes_first(web):
    serve_sitemap(web, sitemap(HOME, f"{HOME}services", f"{HOME}about-us", f"{HOME}pricing"))

    assert discover_extra_pages(HOME, NAV) == [f"{HOME}about-us", f"{HOME}services"]


def test_categories_share_the_budget(web):
    serve_sitemap(
        web,
        sitemap(
            f"{HOME}services/onboarding", f"{HOME}services/support", f"{HOME}services", f"{HOME}products/a",
            f"{HOME}contact", f"{HOME}about",
        ),
    )  # fmt: skip

    assert discover_extra_pages(HOME, "") == [f"{HOME}about", f"{HOME}contact", f"{HOME}products/a"]


def test_section_page_goes_before_its_children(web):
    serve_sitemap(web, sitemap(f"{HOME}services/onboarding", f"{HOME}services"))

    assert discover_extra_pages(HOME, "")[0] == f"{HOME}services"


def test_sitemap_without_www_belongs_to_the_site_with_www(web):
    serve_sitemap(web, sitemap("https://acme.example.com/about"), "https://www.acme.example.com/sitemap.xml")

    assert discover_extra_pages("https://www.acme.example.com/", "") == ["https://acme.example.com/about"]


def test_sitemap_index_is_expanded(web):
    pages, products = f"{HOME}sitemap_pages.xml", f"{HOME}sitemap_products.xml"
    serve_sitemap(web, sitemap(products, pages, root="sitemapindex", item="sitemap"))
    serve_sitemap(web, sitemap(f"{HOME}products/widget"), products)
    serve_sitemap(web, sitemap(f"{HOME}about-us"), pages)

    assert discover_extra_pages(HOME, "") == [f"{HOME}about-us", f"{HOME}products/widget"]


def test_sitemaps_on_other_hosts_are_not_requested(web):
    internal = web.get("http://169.254.169.254/latest/").mock(return_value=httpx.Response(200))
    serve_sitemap(web, sitemap("http://169.254.169.254/latest/", root="sitemapindex", item="sitemap"))

    assert discover_extra_pages(HOME, "") == []
    assert not internal.called


@pytest.mark.parametrize(
    "content",
    [
        "<html>not a sitemap",
        '<!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]><urlset><url><loc>&b;</loc></url></urlset>',
    ],
)
def test_broken_or_hostile_sitemap_is_ignored(web, content):
    serve_sitemap(web, content)

    assert discover_extra_pages(HOME, NAV) == [f"{HOME}about", f"{HOME}contact"]


@pytest.mark.parametrize(
    ("path", "category"),
    [
        ("about-us", "about"),
        ("en/company", "about"),
        ("über-uns", "about"),
        ("%D0%BF%D1%80%D0%BE-%D0%BD%D0%B0%D1%81", "about"),
        ("kontakty", "contact"),
        ("professional-services", "services"),
        ("produkte", "products"),
        ("terms-of-service", None),
        ("blog/customer-service-tips", None),
        ("roundabout-news", None),
        ("productivity", None),
        ("", None),
    ],
)
def test_categorize_by_path(path, category):
    assert categorize(HOME + path) == category


def test_domain_does_not_decide_the_category():
    assert categorize("https://productschool.com/team") is None


def test_link_text_decides_when_the_path_says_nothing():
    assert categorize(f"{HOME}page-17", "Про нас") == "about"
