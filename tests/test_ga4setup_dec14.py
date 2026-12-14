"""ace ga4-setup: register the affiliate_click parameters as GA4 dimensions; the staged click snippet."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from ace import ga4audit, ga4setup

ROOT = Path(__file__).resolve().parents[1]


class Resp:
    def __init__(self, status=200, body=None, text=""):
        self.status_code, self._body, self.text = status, body or {}, text
        self.ok = 200 <= status < 300

    def json(self):
        return self._body

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(self.status_code)


class Session:
    def __init__(self, dims, post_status=200):
        self.dims, self.post_status, self.posts = dims, post_status, []

    def get(self, url, params=None, timeout=None):
        pid = url.split("/properties/")[1].split("/")[0]
        if pid not in self.dims:
            return Resp(403)
        return Resp(200, {"customDimensions": [{"parameterName": n, "scope": "EVENT"} for n in self.dims[pid]]})

    def post(self, url, json=None, timeout=None):
        self.posts.append((url, json))
        return Resp(self.post_status, text="")


def _audit(**sites):
    return {"sites": {d: {"page": {"affiliate_events": ev, "affiliate_params": params}, "property": {"id": pid}}
                      for d, (ev, params, pid) in sites.items()}}


def test_plan_lists_only_what_each_site_sends_and_is_not_yet_registered():
    audit = _audit(**{"a.com": (["affiliate_click"], ["affiliate_host", "affiliate_url", "event_label"], "1"),
                      "b.com": (["affiliate_click"], ["affiliate_host"], "2"),
                      "c.com": (["ff_affiliate_click"], ["link_domain"], "3"),
                      "d.com": ([], [], "4"),
                      "e.com": (["affiliate_click"], ["affiliate_host"], "5")})
    rows = {r["site"]: r for r in ga4setup.plan(Session({"1": [], "2": ["affiliate_host"], "3": []}), audit)}
    assert rows["a.com"]["missing"] == ["affiliate_host", "affiliate_url"] and rows["a.com"]["state"] == "missing"
    assert rows["b.com"]["state"] == "ok" and rows["b.com"]["missing"] == []
    assert rows["c.com"]["state"] == "ok" and "built-in" in rows["c.com"]["note"]
    assert "d.com" not in rows                                         # no affiliate event: nothing to register
    assert rows["e.com"]["state"] == "unreadable"


def test_a_property_at_the_limit_is_reported_not_changed():
    audit = _audit(**{"a.com": (["affiliate_click"], ["affiliate_host", "affiliate_url"], "1")})
    [row] = ga4setup.plan(Session({"1": [f"p{i}" for i in range(49)]}), audit)
    assert row["state"] == "at_limit"
    s = Session({})
    assert ga4setup.apply(s, [row], log=lambda *_: None) == [] and s.posts == []


def test_apply_only_creates_event_dimensions_and_stops_on_denial():
    rows = [{"site": "a.com", "property": "1", "state": "missing", "missing": ["affiliate_host", "affiliate_url"]}]
    s = Session({})
    done = ga4setup.apply(s, rows, log=lambda *_: None)
    assert [d["result"] for d in done] == ["created", "created"]
    assert all(u.endswith("/properties/1/customDimensions") and b["scope"] == "EVENT" for u, b in s.posts)
    denied = Session({}, post_status=403)
    assert [d["result"] for d in ga4setup.apply(denied, rows, log=lambda *_: None)] == ["denied"]


def test_the_php_snippet_prints_the_staged_script_exactly_and_the_audit_sees_it():
    js = (ROOT / "infra/snippets/ace-affiliate-click.js").read_text()
    php = (ROOT / "infra/snippets/ace-affiliate-click.php").read_text()
    body = js[js.index("(function () {"):].strip()
    assert body in php
    assert {e for e in ga4audit.EVENT_NAME.findall(php) if "affiliate" in e} == {"affiliate_click"}
    assert {p for p in ga4audit.LINK_PARAMS if re.search(rf"\b{p}\b", js)} >= {"affiliate_host", "affiliate_url", "merchant", "placement"}


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_the_click_listener_sends_one_event_per_amazon_click_and_nothing_else():
    script = (ROOT / "infra/snippets/ace-affiliate-click.js").read_text()
    harness = r"""
const sent = []; let handler;
global.window = { gtag: (...a) => sent.push(a) };
global.location = { href: "https://s.com/page/" };
global.document = { addEventListener: (t, f) => { handler = f; } };
function link(href, inBox) { return { href, closest: s => s === "a[href]" ? link(href, inBox) : (inBox ? {} : null) }; }
const click = (href, box) => handler({ target: { closest: s => s === "a[href]" ? link(href, box) : null } });
""" + script + r"""
click("https://www.amazon.com/dp/B0ABCDEFGH?tag=papalex-20&x=1", true);
click("https://amzn.to/3xyz", false);
click("https://example.com/dp/B0ABCDEFGH", false);
window.gtag = undefined; click("https://www.amazon.com/dp/B0ZZZZZZZZ", false);
console.log(JSON.stringify(sent));
"""
    out = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    sent = json.loads(out.stdout)
    assert len(sent) == 2
    ev, name, p = sent[0]
    assert (ev, name) == ("event", "affiliate_click")
    assert p == {"affiliate_host": "amazon.com", "affiliate_url": "https://www.amazon.com/dp/B0ABCDEFGH", "merchant": "amazon",
                 "placement": "ace_box", "asin": "B0ABCDEFGH", "tag": "papalex-20", "transport_type": "beacon"}
    assert sent[1][2]["affiliate_host"] == "amzn.to" and sent[1][2]["placement"] == "inline" and sent[1][2]["asin"] == ""
