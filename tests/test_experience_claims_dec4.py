"""2026-12-04: GearUpToFit carried hundreds of invented first-person testing claims. The audit now
counts them on every page (outside links and quotations) so new ones are flagged each week."""
from pathlib import Path

from ace import page, report, score, site
from ace.changes import TRACKED


def test_counts_the_sites_own_testing_claims():
    html = ("<html><body><article><p>We tested 12 shoes over 300 miles.</p><p>Our testers logged every run.</p>"
            "<h2>How We Tested</h2><p>I&#8217;ve tested dozens of watches.</p></article></body></html>")
    assert page.experience_claims(html) == 4


def test_ignores_linked_titles_quotes_reader_questions_and_honest_disclaimers():
    html = ('<p><a href="https://www.zdnet.com/x"><span>I tested the best smartwatches in 2026</span></a></p>'
            "<blockquote><p>We tested it for a month.</p><cite>— A named reviewer</cite></blockquote>"
            "<p>Can I run a marathon in it? We recommend the lighter model. This is a spec-based analysis; "
            "the products are third-party tested for purity. After months of use, springs lose tension. "
            "This is a decision framework, not a claim that we tested a specific product. "
            "We have not tested these products in person.</p><script>var x = 'we tested';</script>")
    assert page.experience_claims(html) == 0


def test_parse_sets_the_count_and_scoring_raises_the_issue():
    words = " ".join(["word"] * 120)
    p = page.parse("https://example.com/a/", f"<html><body><article><p>We tested these. {words}</p></article></body></html>")
    assert p.experience_claims == 1
    clean = page.parse("https://example.com/b/", f"<html><body><article><p>We compared these. {words}</p></article></body></html>")
    assert clean.experience_claims == 0


def test_the_check_is_described_everywhere_a_check_must_be():
    assert "experience_claim" in report.ISSUE_TEXT and "experience_claim" in TRACKED
    assert site.SEVERITY["experience_claim"] == "warning"
    assert "experience_claim" in site.ACTION and "experience_claim" in site.SHORT
    src = Path(score.__file__).read_text()
    assert 'issues.append("experience_claim")' in src


def test_old_audits_without_the_field_still_load():
    assert page.Page(url="https://example.com/").experience_claims == 0
