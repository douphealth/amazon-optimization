"""Sites that track clicks with their own affiliate_click event are not read as "not measured"."""
from datetime import date

from ace import ga4, intelligence


class Resp:
    def __init__(self, rows):
        self.status_code, self._rows = 200, rows

    def raise_for_status(self):
        pass

    def json(self):
        return {"rows": self._rows, "rowCount": len(self._rows)}


class Session:
    """Answers each GA4 report by what it asks for; records the event filters it saw."""
    def __init__(self):
        self.asked = []

    def post(self, url, json, timeout):
        f = str(json.get("dimensionFilter"))
        self.asked.append(f)
        if "affiliate_click" in f:
            return Resp([{"metricValues": [{"value": "4"}]}])
        if not json.get("dimensions"):  # site totals
            return Resp([{"metricValues": [{"value": "1326"}, {"value": "368"}]}])
        return Resp([])


def test_the_pull_counts_affiliate_click_events():
    s = Session()
    out = ga4.pull_property(s, "1", "micegoneguide.com", date(2026, 11, 3), date(2026, 11, 30))
    assert out["totals"]["affiliate_click_events"] == 4
    assert any("affiliate_click" in f for f in s.asked)


def _site(meta):
    return {"domain": "micegoneguide.com", "has_ga": True, "ga": {"property": "546636374", **meta}}


def test_affiliate_events_without_amazon_events_are_measured_tracking_not_a_gap():
    out = intelligence.ga_status(_site({"sessions": 1326, "amazon_clicks": 0, "affiliate_click_events": 4}), [])
    assert out["status"] == "affiliate_events_only" and out["affiliate_events"] == 4 and out["rate"] is None
    assert "Amazon share is unknown" in out["reason"]


def test_no_events_at_all_is_still_not_measured_and_unknown_count_stays_none():
    out = intelligence.ga_status(_site({"sessions": 1326, "amazon_clicks": 0}), [])
    assert out["status"] == "events_not_measured" and out["affiliate_events"] is None


def test_amazon_events_still_win():
    out = intelligence.ga_status(_site({"sessions": 15028, "amazon_clicks": 104, "affiliate_click_events": 7}), [])
    assert out["status"] == "measured" and out["rate"] == round(104 / 15028, 5)
