"""Regression tests for the dashboard / OneLink / Action Pack / README fixes. All offline."""
from ace import onelink, shortlinks, site
from ace.config import Config, Site
from ace.page import Link, Page

AD_A = "aaaaaaaa-0000-1111-2222-333333333333"
AD_B = "bbbbbbbb-0000-1111-2222-333333333333"
SITE = Site(domain="example.com", name="Example", tags=["papalex-ex-20"], onelink={"ad_instance_id": AD_A})
CFG = Config(account_tag_prefix="papalex", marketplace="www.amazon.com", sites=[SITE], default_tag="papalex-20")


# ---------- every page-level code has a severity on the dashboard ----------

def _emitted_codes() -> set[str]:
    page = Page(url="https://example.com/a/", status=200, native_ads=True, native_ads_tags=["someoneelse-20"],
                onelink=True, onelink_id=AD_B)
    codes = set(onelink.page_issues(page, SITE, CFG))
    cache = {"https://amzn.to/u": {"status": "resolved", "tag": ""},
             "https://amzn.to/f": {"status": "resolved", "tag": "someoneelse-20"}}
    links = [Link(href="https://amzn.to/u", kind="short"), Link(href="https://amzn.to/f", kind="short")]
    codes |= set(shortlinks.tag_issues(links, SITE.tags, CFG.account_tag_prefix, cache))
    return codes


def test_every_onelink_and_shortlink_code_has_a_severity():
    codes = _emitted_codes()
    assert codes == {"native_ads_foreign_tag", "onelink_config_mismatch", "short_link_untagged", "short_link_foreign_tag"}
    for code in codes:
        assert code in site.SEVERITY and code in site.MONEY and code in site.ACTION and code in site.SHORT, code


def test_native_ads_foreign_tag_is_critical_and_counts_as_to_fix():
    assert site.SEVERITY["native_ads_foreign_tag"] == site.SEVERITY["foreign_tag"] == "critical"
    assert site.SEVERITY["onelink_config_mismatch"] == "warning"
    assert {"native_ads_foreign_tag", "onelink_config_mismatch"} <= site.TO_FIX
    assert site.site_stats([{"issues": "native_ads_foreign_tag"}])["to_fix"] == 1
