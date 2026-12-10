"""The fixer never saves an edit that loses or re-tags the article's Amazon links as a side effect:
fixer.link_losses compares the Amazon-link inventory (links, ASINs, tracking IDs) before and after."""
from collections import Counter

from ace import fixer
from ace.config import Config, Site
from ace.page import Page
from ace.score import Row

DOMAIN = "example.com"
SITE = Site(domain=DOMAIN, name="Ex", tags=["papalex-20"])
OK = {"papalex-20"}


def a(asin, tag="papalex-20", text="this"):
    q = f"?tag={tag}" if tag is not None else ""
    return f'<a href="https://www.amazon.com/dp/{asin}{q}">{text}</a>'


BEFORE = f"<p>{a('B0AAAAAAA1')} and {a('B0BBBBBBB2')}.</p>"


def test_inventory_counts_links_asins_and_tags():
    n, asins, tags = fixer.amazon_inventory(BEFORE + '<a href="https://amzn.to/3xyz">s</a><a href="/x">no</a>')
    assert n == 3 and set(asins) == {"B0AAAAAAA1", "B0BBBBBBB2"} and tags == {"papalex-20": 2}  # short link: no tag


def test_a_lost_link_or_asin_is_reported():
    gone = f"<p>{a('B0AAAAAAA1')} and this.</p>"
    lost = fixer.link_losses(BEFORE, gone, ["rel"], OK)
    assert lost == ["remove 1 of 2 Amazon link(s)", "drop ASIN(s) B0BBBBBBB2"]
    swapped = f"<p>{a('B0AAAAAAA1')} and {a('B0CCCCCCC3')}.</p>"  # same count, a different product
    assert fixer.link_losses(BEFORE, swapped, ["rel"], OK) == ["drop ASIN(s) B0BBBBBBB2"]


def test_a_foreign_or_missing_tag_is_reported():
    foreign = f"<p>{a('B0AAAAAAA1', 'someone-else-20')} and {a('B0BBBBBBB2')}.</p>"
    assert fixer.link_losses(BEFORE, foreign, ["tags"], OK) == ["introduce tracking ID(s) 'someone-else-20'"]
    untagged = f"<p>{a('B0AAAAAAA1', None)} and {a('B0BBBBBBB2')}.</p>"
    assert fixer.link_losses(BEFORE, untagged, ["rel"], OK) == ["introduce tracking ID(s) ''"]


def test_explained_changes_pass():
    # re-tag to the site's own ID (another locale's legitimate tag stays where it was)
    old = f"<p>{a('B0AAAAAAA1', 'papalex-ph-20')} {a('B0BBBBBBB2', 'papalex-ff-20')}</p>"
    new = f"<p>{a('B0AAAAAAA1')} {a('B0BBBBBBB2', 'papalex-ff-20')}</p>"
    assert fixer.link_losses(old, new, ["tags"], OK) == []
    # a pre-existing untagged link is not the edit's doing
    assert fixer.link_losses(f"<p>{a('B0AAAAAAA1', None)}</p>", f'<p>{a("B0AAAAAAA1", None)}</p>', ["rel"], OK) == []
    # a short link expanded to its full, tagged form
    assert fixer.link_losses('<a href="https://amzn.to/3xyz">s</a>', f"<p>{a('B0AAAAAAA1')}</p>", ["affiliate_links"], OK) == []
    # links added; rel attributes changed
    assert fixer.link_losses(BEFORE, BEFORE.replace('">this', '" rel="sponsored nofollow">this') + a("B0DDDDDDD4"), ["rel"], OK) == []
    # a blocked product's link turned into a search: the ASIN may go, only with the "blocked" fix
    search = '<a href="https://www.amazon.com/s?k=shoes&tag=papalex-20">this</a>'
    new = f"<p>{a('B0AAAAAAA1')} and {search}.</p>"
    assert fixer.link_losses(BEFORE, new, ["blocked"], OK, {"b0bbbbbbb2": "recalled"}) == []
    assert fixer.link_losses(BEFORE, new, ["rel"], OK, {"b0bbbbbbb2": "recalled"}) == ["drop ASIN(s) B0BBBBBBB2"]
    assert fixer.link_losses(BEFORE, new, ["blocked"], OK, {}) == ["drop ASIN(s) B0BBBBBBB2"]


class WP:
    body = BEFORE + "<p>" + "w " * 400 + "</p>"  # long enough that the shrink guard does not fire first

    def __init__(self, *_):
        self.saved = []

    def find(self, url, title=""):
        return {"kind": "posts", "id": 7, "link": url, "modified": "", "raw": self.body}

    def save(self, kind, post_id, content):
        self.saved.append(content)
        return content


def _run(tmp_path, monkeypatch, rewrite, apply=True):
    """Run the fixer on one page with transform_post replaced by `rewrite(raw)`."""
    monkeypatch.setattr(fixer, "transform_post", lambda cfg, action, raw, picker: (rewrite(raw), Counter(rel_added=1)))
    cfg = Config("papalex", "www.amazon.com", [SITE], auto_fix=["rel"], default_tag="papalex-20")
    row = Row(site=SITE, page=Page(url=f"https://{DOMAIN}/p/", status=200, h1="T"), gsc=None, issues=["missing_rel_sponsored"])
    made, logged = [], []
    [act] = fixer.run(cfg, [row], tmp_path / "r", apply=apply, programs=[], leases={}, locker=None,
                      wp_factory=lambda *x: made.append(WP()) or made[-1], verify=lambda u, s: Page(url=u, status=200),
                      log=logged.append, backups=tmp_path / "bk")
    return act, made[0], logged


def test_run_refuses_to_save_an_edit_that_loses_a_link(tmp_path, monkeypatch):
    act, wp, logged = _run(tmp_path, monkeypatch, lambda raw: raw.replace(a("B0BBBBBBB2"), "this"))
    assert act.status == fixer.LINKS_AT_RISK and wp.saved == []
    assert "remove 1 of 2 Amazon link(s)" in act.detail and any("not saved" in m for m in logged)
    dry, _, _ = _run(tmp_path, monkeypatch, lambda raw: raw.replace("papalex-20", "other-20", 1), apply=False)
    assert dry.status == fixer.LINKS_AT_RISK and "'other-20'" in dry.detail  # the dry run shows it too


def test_run_saves_an_edit_that_keeps_every_link(tmp_path, monkeypatch):
    act, wp, _ = _run(tmp_path, monkeypatch, lambda raw: raw.replace('">this', '" rel="sponsored nofollow">this'))
    assert act.status != fixer.LINKS_AT_RISK and len(wp.saved) == 1


def test_cli_treats_a_link_loss_as_blocking():
    from ace import cli
    assert fixer.LINKS_AT_RISK in cli.BLOCKING
