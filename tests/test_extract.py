from app.pipeline.extract import extract_page

SAMPLE_HTML = """
<html><head><title>Acme Corp</title>
<meta name="description" content="We build widgets">
<meta property="og:title" content="Acme Corp - Widgets">
<meta property="og:image" content="/images/og.png">
<script type="application/ld+json">{"@type": "Organization", "name": "Acme Corp"}</script>
</head>
<body>
<header><img class="logo" src="/logo.png"><img src="/hero1.jpg"></header>
<nav><a href="/about">About Us</a><a href="/contact">Contact</a></nav>
<main><p>Acme Corp builds high quality widgets for industrial customers.</p></main>
</body></html>
"""


def test_extract_meta_and_og_tags():
    result = extract_page("https://acme.example.com/", SAMPLE_HTML)

    assert result.title == "Acme Corp"
    assert result.meta_description == "We build widgets"
    assert result.og_title == "Acme Corp - Widgets"
    assert result.og_image == "https://acme.example.com/images/og.png"


def test_extract_json_ld():
    result = extract_page("https://acme.example.com/", SAMPLE_HTML)

    assert result.json_ld == [{"@type": "Organization", "name": "Acme Corp"}]


def test_extract_logo_excluded_from_hero_images():
    result = extract_page("https://acme.example.com/", SAMPLE_HTML)

    assert result.logo_url == "https://acme.example.com/logo.png"
    assert result.logo_url not in result.hero_images
    assert "https://acme.example.com/hero1.jpg" in result.hero_images


def test_extract_main_text_via_trafilatura():
    result = extract_page("https://acme.example.com/", SAMPLE_HTML)

    assert "widgets" in result.main_text.lower()


def test_extract_falls_back_when_no_json_ld():
    html = "<html><head><title>Empty</title></head><body><main><p>Just text here.</p></main></body></html>"
    result = extract_page("https://empty.example.com/", html)

    assert result.json_ld == []
    assert result.logo_url is None
