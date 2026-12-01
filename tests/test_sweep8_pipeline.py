"""Regression tests for the eighth sweep of the data pipeline. Everything here is offline."""
from ace import score
from ace.config import Config, Site, norm_url
from ace.page import Page, parse

SITE = Site(domain="example.com", name="Example", tags=["ex-20"])


# ---------- a malformed href must not abort the audit ----------

def test_parse_survives_malformed_hrefs():
    html = ('<p>Buy it <a href="https://[affiliate link]">here</a> or '
            '<a href="http://example.com]/">there</a> or <a href="/go/widget/">cloaked</a>.</p>')
    page = parse("https://example.com/x/", html, programs=[])
    assert page.cloaked_links == 1  # only the well-formed /go/ link counts


# ---------- norm_url must be total on page-supplied URLs ----------

def test_norm_url_handles_malformed_urls():
    assert norm_url("https://[site-url]/post/") == "[site-url]/post"
    assert norm_url("https://WWW.[x]/a/b/?q=1#f") == "[x]/a/b"
    assert norm_url("http://example.com]/") == "example.com]"
    assert norm_url("https://www.Example.com/a/") == "example.com/a"  # well-formed path unchanged


def test_malformed_canonical_is_reported_not_raised():
    page = Page(url="https://example.com/p/", status=200, words=400, text_len=1000,
                affiliate_notice=True, meta_description="d", canonical="https://[site-url]/p/")
    cfg = Config("ex", "www.amazon.com", [SITE])
    issues, _ = score.page_issues(page, SITE, cfg)
    assert "canonical_elsewhere" in issues
