"""Item 10: OneLink detection tells apart an ad-instance script, legacy widgets (Native Shopping Ads,
link enhancement), half-set-up scripts and nothing, and reports each with the owner's action.
Detection only: offline HTML fixtures, no website is changed."""
import csv

import pytest

from ace import actionpack, dashdata, onelink, report, score, site
from ace.config import Config, Site
from ace.page import parse

SITE = Site(domain="gearuptofit.com", name="GearUpToFit", tags=["papalex-gutf-20"])
CFG = Config(account_tag_prefix="papalex", marketplace="www.amazon.com", sites=[SITE], default_tag="papalex-20")
FILLER = "<p>" + "word " * 120 + "</p>"
ARTICLE = (f'<article><h1>Best watches</h1>{FILLER}<a href="https://www.amazon.com/dp/B000000001?tag=papalex-gutf-20" '
           f'rel="sponsored">a watch</a>{FILLER}</article>')
AD = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
# What gearuptofit.com's footer loads site-wide (seen live on 2026-12-09).
LINK_ENHANCER = """<script type="text/javascript">
amzn_assoc_ad_type = "link_enhancement_widget";
amzn_assoc_tracking_id = "papalex-gutf-20";
amzn_assoc_linkid = "{{link_id}}";
amzn_assoc_placement = "";
amzn_assoc_marketplace = "amazon";
amzn_assoc_region = "US";
</script>
<script src="//z-na.amazon-adsystem.com/widgets/q?ServiceVersion=20070822&Operation=GetScript&ID=OneJS&WS=1&MarketPlace=US"></script>"""
AD_SCRIPT = f'<div id="amzn-assoc-ad-{AD}"></div><script async src="//z-na.amazon-adsystem.com/widgets/onejs?MarketPlace=US&amp;adInstanceId={AD}"></script>'


def _page(body, url="https://gearuptofit.com/best-watches/"):
    page = parse(url, f"<html><head><title>Best watches</title></head><body>{body}<footer>{''}</footer></body></html>")
    page.status = 200
    return page


def test_the_gearuptofit_link_enhancer_is_legacy_and_half_set_up():
    page = _page(ARTICLE + LINK_ENHANCER)
    assert page.native_ads and not page.onelink and page.native_ads_tags == ["papalex-gutf-20"]
    assert page.legacy_widgets == ["link_enhancement_widget", "getscript_loader"]
    assert page.script_problems == ["placeholder:amzn_assoc_linkid"]
    assert onelink.page_state(page) == "broken"
    assert onelink.page_issues(page, SITE, CFG) == ["amazon_script_unfilled", "amazon_widget_legacy"]  # its tag is the site's own
    assert onelink.site_state(SITE, [page]) == "broken"


def test_the_getscript_loader_alone_is_a_legacy_widget():
    page = _page(ARTICLE + LINK_ENHANCER.split("</script>\n", 1)[1])
    assert page.native_ads and page.legacy_widgets == ["getscript_loader"] and page.script_problems == []
    assert onelink.page_state(page) == "legacy" and onelink.page_issues(page, SITE, CFG) == ["amazon_widget_legacy"]


@pytest.mark.parametrize("value", ["{{link_id}}", "{link_id}", "%LINK_ID%", "[LINK ID]", "<link id>", "YOUR_LINK_ID", "xxxxxxxx"])
def test_template_placeholders_are_unfilled(value):
    page = _page(ARTICLE + LINK_ENHANCER.replace("{{link_id}}", value))
    assert page.script_problems == ["placeholder:amzn_assoc_linkid"]


def test_real_values_are_not_placeholders():
    page = _page(ARTICLE + LINK_ENHANCER.replace("{{link_id}}", "8c0b1d6e2f3a4b5c"))
    assert page.script_problems == [] and onelink.page_state(page) == "legacy"


def test_a_widget_with_no_tracking_id_is_half_set_up():
    page = _page(ARTICLE + LINK_ENHANCER.replace('amzn_assoc_tracking_id = "papalex-gutf-20";\n', ""))
    assert "no_tracking_id" in page.script_problems
    assert "a widget with no amzn_assoc_tracking_id" in onelink.problem_words("no_tracking_id")


def test_a_placeholder_ad_instance_is_half_set_up():
    page = _page(ARTICLE + '<script async src="//z-na.amazon-adsystem.com/widgets/onejs?MarketPlace=US&adInstanceId={{ad_instance_id}}"></script>')
    assert page.script_problems == ["placeholder:adInstanceId"] and not page.onelink_ids


def test_the_ad_instance_script_is_onelink_only_once_recorded():
    page = _page(ARTICLE + AD_SCRIPT)
    assert onelink.page_state(page) == "ad_instance" and not page.native_ads and page.script_problems == []
    assert onelink.site_state(SITE, [page]) == "script_unrecorded"
    recorded = Site(domain=SITE.domain, name=SITE.name, tags=SITE.tags, onelink={"ad_instance_id": AD, "verified": "2026-12-09"})
    assert onelink.site_state(recorded, [page]) == "onelink"


def test_onelink_set_up_in_associates_central_needs_no_script():
    page = _page(ARTICLE)
    assert onelink.page_state(page) == "none" and onelink.site_state(SITE, [page]) == "none"
    found = onelink.site_findings(CFG, {SITE.domain: [page]})
    assert [f["code"] for f in found] == ["onelink_not_set_up"] and found[0]["short"] == "OneLink not confirmed"
    assert "needs no change on the site" in found[0]["body"] and "Associates Central > Tools > OneLink" in found[0]["body"]
    for conf in ({"global_earning": True, "verified": "2026-12-09"}, {"regional_tags": {"GB": "papalex-21"}, "verified": "2026-12-09"}):
        done = Site(domain=SITE.domain, name=SITE.name, tags=SITE.tags, onelink=conf)
        assert onelink.validate_config(done) == [] and onelink.site_state(done, [page]) == "onelink"
        assert onelink.site_findings(Config("papalex", "www.amazon.com", [done]), {SITE.domain: [page]}) == []


def test_an_entry_that_says_nothing_about_the_setup_is_invalid():
    empty = Site(domain="a.com", name="A", onelink={"verified": "2026-12-09"})
    assert any("say how OneLink is set up" in p for p in onelink.validate_config(empty))
    bad = Site(domain="a.com", name="A", onelink={"global_earning": "yes", "verified": "2026-12-09"})
    assert any("`global_earning` must be true or false" in p for p in onelink.validate_config(bad))


def test_site_findings_name_each_state_with_the_owner_action():
    pages = [_page(ARTICLE + LINK_ENHANCER), _page(ARTICLE, url="https://gearuptofit.com/b/")]
    found = {f["code"]: f for f in onelink.site_findings(CFG, {SITE.domain: pages})}
    assert set(found) == {"amazon_script_unfilled", "amazon_widget_legacy", "onelink_not_set_up"}
    assert found["amazon_script_unfilled"]["severity"] == "warning"
    assert "amzn_assoc_linkid is an unfilled placeholder" in found["amazon_script_unfilled"]["body"]
    assert "Remove it from the render-time snippet" in found["amazon_script_unfilled"]["body"]
    assert "link_enhancement_widget" in found["amazon_widget_legacy"]["body"] and "not OneLink" in found["amazon_widget_legacy"]["body"]
    assert found["amazon_widget_legacy"]["urls"] == ["https://gearuptofit.com/best-watches/"]
    for state in onelink.STATES:
        assert onelink.STATE_ACTION[state]


def test_every_new_code_is_registered_everywhere():
    for code in ("amazon_script_unfilled", "amazon_widget_legacy"):
        assert site.SEVERITY[code] == "warning" and code in site.ACTION and code in site.SHORT and code in site.MONEY
        assert code in report.ISSUE_TEXT and "never edits" in site.ACTION[code]


def test_states_reach_the_dashboard_and_the_action_pack(tmp_path):
    pages = [_page(ARTICLE + LINK_ENHANCER), _page(ARTICLE + AD_SCRIPT, url="https://gearuptofit.com/b/")]
    rows = score.build_rows(CFG, {SITE.domain: pages}, {}, {})
    report.write_csvs(tmp_path, rows)
    with (tmp_path / "pages.csv").open(newline="") as f:
        csv_rows = list(csv.DictReader(f))
    assert csv_rows[0]["legacy_widgets"] == "link_enhancement_widget getscript_loader"
    assert csv_rows[0]["script_problems"] == "placeholder:amzn_assoc_linkid"
    status = dashdata.onelink_status(csv_rows, None)
    assert (status["state"], status["broken"], status["native_ads"], status["pages"]) == ("broken", 1, 1, 1)
    assert status["legacy_widgets"] == ["getscript_loader", "link_enhancement_widget"]
    clean = [r for r in csv_rows if not r["script_problems"] and r["native_ads"] != "1"]
    assert dashdata.onelink_status(clean, {"global_earning": True})["state"] == "onelink"
    assert dashdata.onelink_status(clean, None)["state"] == "script_unrecorded"
    text = "\n".join(actionpack.page_fixes(rows[0], CFG, {}))
    assert "amzn_assoc_linkid is an unfilled placeholder" in text and "Remove the legacy Amazon widget" in text


def test_detection_never_counts_code_samples():
    sample = '<pre><code>amzn_assoc_linkid = "{{link_id}}";\n&lt;script src="//z-na.amazon-adsystem.com/widgets/q?Operation=GetScript&amp;ID=OneJS"&gt;</code></pre>'
    page = _page(ARTICLE + sample)
    assert not page.native_ads and page.legacy_widgets == [] and page.script_problems == []
    assert onelink.page_state(page) == "none"
