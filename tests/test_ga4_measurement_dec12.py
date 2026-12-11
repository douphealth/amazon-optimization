"""GA4 click measurement (Dec 12 audit): each test pins one defect the live Playwright probe found."""
import base64
import json

from ace import ga4, ga4audit


class _Resp:
    def __init__(self, text, status=200):
        self.text, self.status_code = text, status


def _scan(html):
    return ga4audit.page_scan("example.com", get=lambda url, **kw: _Resp(html if url.startswith("https://example.com") else ""))


def _site(page):
    return {"domain": "example.com", "page": page, "property": {"id": "1"}, "streams": [], "window": "2026-11-13..2026-12-10"}


def test_a_www_subdomain_matches_like_ga4s_full_regexp():
    # GA4 matches FULL_REGEXP against the whole value: "(^|\.)" never matched www.amazon.com there
    for host in ("www.amazon.com", "amazon.com", "smile.amazon.co.uk", "amzn.to", "AMAZON.COM"):
        assert ga4.amazon_host(host), host
    for host in ("notamazon.com", "amazon.com.evil.io", "chewy.com", ""):
        assert not ga4.amazon_host(host), host


def test_a_site_specific_affiliate_event_counts_once(monkeypatch):
    asked = []

    def report(session, pid, body):
        flt = json.dumps(body["dimensionFilter"])
        asked.append(flt)
        if '"ff_affiliate_click"' in flt:
            assert '"linkDomain"' in flt  # frenchyfab sends link_domain, not affiliate_host
            return [["/a/", "5"], ["/b/", "1"]]
        return [["/a/", "2"]]

    monkeypatch.setattr(ga4, "_report", report)
    rows = ga4._affiliate_amazon(None, "1", {}, [{"name": "pagePath"}], [])
    assert sorted(rows) == [["/a/", "5"], ["/b/", "1"]]  # the larger per page, never 5 + 2
    assert len(asked) == len(ga4.AFFILIATE_EVENTS)


def test_a_timer_fallback_is_a_delay_not_interaction_only():
    loader = ("function loadGtag(){var s=document.createElement('script');s.src='https://www.googletagmanager.com/gtag/js?id=G-00DTGKCX5E';"
              "document.head.appendChild(s)}['touchstart','keydown'].forEach(e=>addEventListener(e,loadGtag));setTimeout(loadGtag,6000);")
    blob = base64.b64encode(loader.encode()).decode()
    page = _scan(f'<html><script src="data:text/javascript;base64,{blob}"></script></html>')
    assert page["tag_loading"]["delay_ms"] == 6000
    assert page["loads_on_interaction_only"] is False
    codes = [f["code"] for f in ga4audit.findings(_site(page))]
    assert "tag_delayed" in codes and "tag_on_interaction" not in codes


def test_an_inline_delayed_loader_is_seen_without_a_data_uri():
    html = ("<script>setTimeout(function(){var s=document.createElement('script');"
            "s.src='https://www.googletagmanager.com/gtag/js?id=G-EFBF2HX7F7';document.head.appendChild(s)},3000);</script>")
    assert _scan(html)["tag_loading"]["delay_ms"] == 3000


def test_a_consent_gated_tag_is_reported_as_consent_not_another_property():
    html = ('<script src="https://cdn-cookieyes.com/client_data/x/script.js"></script>'
            '<script type="text/plain" data-cookieyes="cookieyes-analytics" '
            'src="https://www.googletagmanager.com/gtag/js?id=G-CNC2E0141J"></script>')
    page = _scan(html)
    assert page["tag_loading"]["consent_gated"] == ["G-CNC2E0141J"]
    assert page["cmp"] == ["CookieYes"] and page["consent_mode"] is False
    assert "tag_consent_gated" in [f["code"] for f in ga4audit.findings(_site(page))]


def test_a_loader_built_at_run_time_is_still_a_loader():
    html = "<script>var id='G-NP9KW420V3';var s=document.createElement('script');s.src='https://www.googletagmanager.com/gtag/js?id='+id;gtag('config', id);</script>"
    page = _scan(html)
    assert page["gtag_loaders"] == ["G-NP9KW420V3"] and page["gtag_config"] == ["G-NP9KW420V3"]
