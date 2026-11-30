"""Planner and critic for pages the reviewed plan does not cover: offline, no Amazon calls."""
import csv
import json
from pathlib import Path

import pytest

from ace import amazon, cli, planner, products
from ace.amazon import Item
from ace.config import Config, Site
from ace.page import Link, Page

LEXICON_YAML = """
niches:
  common:
    sites: all
    nouns:
      journal: {index: OfficeProducts, must: journal}
  fitness:
    sites: [example.com]
    nouns:
      treadmill: {index: SportsAndOutdoors, must: treadmill, avoid: [lubricant]}
      running shoes: {index: Shoes, must: shoe, avoid: [kids, insole]}
      dumbbells: {index: SportsAndOutdoors, must: dumbbell}
      jump rope: {index: SportsAndOutdoors, must: rope}
  dogs:
    sites: [dogs.example]
    nouns:
      dog harness: {index: PetSupplies, must: harness}
"""


@pytest.fixture
def lexicon(tmp_path):
    path = tmp_path / "lexicon.yaml"
    path.write_text(LEXICON_YAML)
    return planner.load_lexicon("example.com", path)


SITE = Site(domain="example.com", name="Example", tags=["ex-20"])


def search(k):
    return Link(href=f"https://www.amazon.com/s?k={k.replace(' ', '+')}&tag=ex-20", kind="search", tag="ex-20")


def product(asin, text="", heading=""):
    return Link(href=f"https://www.amazon.com/dp/{asin}?tag=ex-20", kind="product", tag="ex-20", asin=asin, text=text, heading=heading)


def picks(entry):
    return [(p["keywords"], tuple(p["must"]), p["index"]) for p in entry["picks"]]


# ---------- has_term and stems ----------

@pytest.mark.parametrize("title,term,want", [
    ("Garmin Enduro 2", "3", False),
    ("Garmin Enduro 3", "3", True),
    ("Garmin Enduro 3 GPS Watch", "enduro 3", True),
    ("Garmin Enduro 30", "enduro 3", False),
    ("30mm Strap", "3", False),
    ("Watch Strap 3.5 inch", "3", False),
    ("Version 2.3 Edition", "3", False),
    ("HOKA Skyward X 2 Running Shoe", "skyward x 2", True),
    ("HOKA Skyward X 20", "skyward x 2", False),
    ("Compression Boots", "boot", True),  # words still match as stems
])
def test_numeric_required_terms_match_whole_numbers_only(title, term, want):
    assert products.has_term(title, term) is want


def test_adidas_is_not_stemmed_but_plurals_are():
    assert products.stem("adidas") == "adidas" and products.stem("Adidas") == "adidas"
    assert products.stem("shoes") == "shoe" and products.stem("boxes") == "box"


# ---------- titles: model numbers, vs pages, product pages ----------

@pytest.mark.parametrize("title,keywords,must", [
    ("HOKA Skyward X 2 Review: Max-Cushion Carbon Trainer", ["HOKA Skyward X 2"], [("hoka", "skyward x 2")]),
    ("Garmin Enduro 3 Review", ["Garmin Enduro 3"], [("garmin", "enduro 3")]),
    ("Apple Watch Series 10 Review 2026", ["Apple Watch Series 10"], [("apple", "watch", "series 10")]),
    ("Adidas Adizero Boston 13 Review", ["Adidas Adizero Boston 13"], [("adidas", "adizero", "boston 13")]),
    ("Brooks Cascadia 20 (2026)", ["Brooks Cascadia 20"], [("brooks", "cascadia 20")]),
    ("Brooks Cascadia 20 (2026) | GearUpToFit", ["Brooks Cascadia 20"], [("brooks", "cascadia 20")]),
    ("Garmin Lily 2 Active vs Garmin Vivoactive 6: Which Should You Buy?", ["Garmin Lily 2 Active", "Garmin Vivoactive 6"],
     [("garmin", "lily 2", "active"), ("garmin", "vivoactive 6")]),
    ("Coros Nomad vs Coros Pace Pro", ["Coros Nomad", "Coros Pace Pro"], [("coros", "nomad"), ("coros", "pace", "pro")]),
    ("polar ignite 3 vs samsung galaxy watch 8", ["polar ignite 3", "samsung galaxy watch 8"],
     [("polar", "ignite 3"), ("samsung", "galaxy", "watch 8")]),
    ("Theragun Prime Review", ["Theragun Prime"], [("theragun", "prime")]),  # no model number: every word, as before
])
def test_titles_naming_models_keep_their_numbers_and_letters(title, keywords, must):
    e = products.auto_entry("https://example.com/x/", title)
    assert [p.keywords for p in e.picks] == keywords and [p.must for p in e.picks] == must
    assert all("compatible" in p.avoid for p in e.picks if any(c.isdigit() for c in " ".join(p.must)))


@pytest.mark.parametrize("title", [
    "Cardio vs Strength Training", "Pre-Workout vs Post-Workout", "Running vs Walking for Weight Loss",
    "How to Choose a Treadmill (2026)", "What Is Zone 2 Training (2026)", "Best Time to Run",
])
def test_titles_that_name_no_product_get_no_plan(title):
    assert products.auto_entry("https://example.com/x/", title) is None


def test_model_must_drops_specs_and_style_codes():
    assert products.model_must(products.name_words("HOKA Skyward X 2 1171925")) == ("hoka", "skyward x 2")
    assert products.model_must(products.name_words("CAP Barbell 15 LB Coated Hex Dumbbell")) == ()
    assert products.model_must(products.name_words("Goplus 2.25HP Folding Treadmill")) == ()
    assert products.model_must(products.name_words("On Cloudsurfer 2 Men")) == ("cloudsurfer 2",)  # "On" is too short to require


# ---------- the planner ----------

def test_planner_builds_picks_from_the_pages_own_search_phrases(lexicon):
    page = Page(url="https://example.com/review/home-treadmill-guide/", status=200, title="Home Treadmill Guide",
                links=[search("ProForm Pro 9000 Treadmill"), search("ProForm Pro 9000 Treadmill"),
                       search("Goplus Folding Treadmill"), search("Nike Vaporfly 4 running shoes"), search("jump rope")])
    e = planner.plan_page(page, SITE, lexicon)
    assert e["box"] and e["source"] == "auto" and e["critic"] == {"passed": True, "reasons": []}
    # Most-linked first; a plain "treadmill" type adds nothing once a treadmill model is in (the picker
    # would skip it as already covered), so the third slot goes to the next product type.
    assert picks(e) == [("ProForm Pro 9000 Treadmill", ("proform", "pro 9000"), "SportsAndOutdoors"),
                        ("Nike Vaporfly 4 running shoes", ("nike", "vaporfly 4"), "Shoes"),
                        ("jump rope", ("rope",), "SportsAndOutdoors")]
    assert "lubricant" in e["picks"][0]["avoid"] and "compatible" in e["picks"][0]["avoid"]
    assert "page's Amazon searches" in e["why"]


def test_best_x_page_with_only_search_links_leads_with_its_own_models(lexicon):
    page = Page(url="https://example.com/review/best-treadmills-for-home/", status=200, h1="Best Treadmills for Home of 2026",
                links=[search("ProForm Pro 9000 Treadmill"), search("Sole F80 Treadmill")])
    e = planner.plan_page(page, SITE, lexicon)
    assert [p[1] for p in picks(e)] == [("proform", "pro 9000"), ("sole f80",), ("treadmill",)]
    assert e["topic"] == "treadmills for home" and e["picks"][2]["index"] == "SportsAndOutdoors"
    # The same page linking its own products keeps the title's type first, so its own treadmills fill the box.
    page.links.append(product("B0TREAD001"))
    assert planner.plan_page(page, SITE, lexicon)["picks"][0]["must"] == ["treadmill"]


def test_link_text_gives_only_the_generic_noun_never_a_marketplace_title(lexicon):
    page = Page(url="https://example.com/fitness/crossfit-workouts/", status=200, title="CrossFit Workouts at Home",
                links=[product("B0ROPE0001", "multifun Jump Rope Tangle-Free 10ft"),
                       product("B0DUMB0001", "CAP Barbell 15 LB Coated Hex Dumbbell Weight"),
                       product("B0DUMB0002", "Check Price on Amazon")])
    e = planner.plan_page(page, SITE, lexicon)
    assert picks(e) == [("jump rope", ("rope",), "SportsAndOutdoors"), ("dumbbells", ("dumbbell",), "SportsAndOutdoors")]
    text = json.dumps(e)
    assert "multifun" not in text and "CAP Barbell" not in text and "Price" not in text


def test_search_queries_count_only_when_they_repeat(lexicon):
    page = Page(url="https://example.com/fitness/home-cardio/", status=200, title="Home Cardio Ideas")
    one = planner.plan_page(page, SITE, lexicon, [("folding treadmill for small spaces", 40.0)])
    assert not one["box"]  # one query alone is not enough
    two = planner.plan_page(page, SITE, lexicon, [("folding treadmill for small spaces", 40.0), ("best treadmill for walking", 12.0)])
    assert picks(two) == [("folding treadmill", ("treadmill",), "SportsAndOutdoors")] and "search queries" in two["why"]


def test_headings_near_links_name_models(lexicon):
    page = Page(url="https://example.com/running/race-day-shoes/", status=200, title="Race Day Shoes",
                links=[product("B0SHOE0001", "", heading="Nike Vaporfly 4"), product("B0SHOE0002", "", heading="Nike Vaporfly 4")])
    assert picks(planner.plan_page(page, SITE, lexicon)) == [("Nike Vaporfly 4", ("nike", "vaporfly 4"), "All")]


def test_pages_the_engine_must_not_box_get_box_false(lexicon):
    app = Site(domain="example.com", name="Example", skip_fix="^/watch-match/")
    e = planner.plan_page(Page(url="https://example.com/watch-match/compare/a-2-vs-b-3/", status=200), app, lexicon)
    assert e["box"] is False and e["why"].startswith("not WordPress") and e["critic"]["passed"]
    for url, why in [("https://example.com/privacy-policy/", "legal page"), ("https://example.com/contact/", "about or contact page"),
                     ("https://example.com/category/best-shoes/", "category, tag or author archive"),
                     ("https://example.com/running-hub/", "hub page"), ("https://example.com/running/pace-calculator/", "calculator page"),
                     ("https://example.com/news/best-treadmill-deals/", "news page")]:
        e = planner.plan_page(Page(url=url, status=200, title="Best Treadmills", links=[search("Sole F80 Treadmill")]), SITE, lexicon)
        assert (e["box"], e["why"]) == (False, f"auto: {why}")


def test_slug_stands_in_for_a_missing_title(lexicon):
    assert planner.slug_title("https://example.com/review/hoka-skyward-x-2/") == "hoka skyward x 2 review"
    e = planner.plan_page(Page(url="https://example.com/review/hoka-skyward-x-2/", status=200), SITE, lexicon)
    assert picks(e) == [("hoka skyward x 2", ("hoka", "skyward x 2"), "All")]
    vs = planner.plan_page(Page(url="https://example.com/compare/adidas-boston-13-vs-adidas-adios-pro-4/", status=200), SITE, lexicon)
    assert [p[1] for p in picks(vs)] == [("adidas", "boston 13"), ("adidas", "adios", "pro 4")]


def write_report(folder: Path):
    folder.mkdir(parents=True)
    with (folder / "pages.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["site", "url", "status", "issues"])
        w.writerow(["example.com", "https://example.com/review/garmin-enduro-3/", "200", "noindex"])
        w.writerow(["example.com", "https://example.com/reviewed-page/", "200", ""])
        w.writerow(["example.com", "https://example.com/gone/", "404", ""])
        w.writerow(["example.com", "https://example.com/home-gym/", "200", ""])
    with (folder / "links.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["site", "page", "href", "kind", "tag", "asin", "rel_ok", "in_site_chrome", "name"])
        w.writerow(["example.com", "https://example.com/home-gym/", "https://www.amazon.com/s?k=Sole+F80+Treadmill&tag=ex-20",
                    "search", "ex-20", "", "1", "0", ""])
        w.writerow(["example.com", "https://example.com/home-gym/", "https://www.amazon.com/s?k=site+nav&tag=ex-20",
                    "search", "ex-20", "", "1", "1", ""])  # site chrome: not the article's


def test_plan_new_covers_only_unreviewed_live_pages_and_keeps_other_sites(tmp_path):
    folder = tmp_path / "reports" / "2026-11-28"
    write_report(folder)
    (tmp_path / "reports" / "refresh-2026-11-29").mkdir()
    assert planner.latest_report(tmp_path / "reports", out=tmp_path / "reports" / "2026-11-30") == folder
    pages = planner.load_pages(folder)
    lex = tmp_path / "lexicon.yaml"
    lex.write_text(LEXICON_YAML)
    cfg = Config(account_tag_prefix="ex", marketplace="www.amazon.com", sites=[SITE, Site(domain="other.example", name="Other")])
    previous = {"other.example/kept": {"url": "https://other.example/kept/", "box": False, "picks": []},
                "example.com/old": {"url": "https://example.com/old/", "box": False, "picks": []}}
    reviewed = {"example.com/reviewed-page": {"box": False}}
    out = planner.plan_new(cfg, pages, reviewed, previous, sites=["example.com"], lexicon_path=lex, query_roots=())
    assert list(out) == ["example.com/home-gym", "example.com/review/garmin-enduro-3", "other.example/kept"]
    assert out["example.com/review/garmin-enduro-3"]["picks"][0]["must"] == ["garmin", "enduro 3"]
    assert out["example.com/home-gym"]["picks"][0]["keywords"] == "Sole F80 Treadmill"


def test_queries_are_read_from_search_console_and_bing(tmp_path):
    for root, name in (("gsc", "queries.csv"), ("bing", "page_queries.csv")):
        (tmp_path / root / "example.com").mkdir(parents=True)
        with (tmp_path / root / "example.com" / name).open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["page", "query", "clicks", "impressions", "position"])
            w.writerow(["https://example.com/a/", "folding treadmill", "1", "30", "4"])
            w.writerow(["https://www.example.com/a", f"{root} only", "0", "5", "9"])
    got = planner.load_queries("example.com", (tmp_path / "gsc", tmp_path / "bing"))
    assert got["example.com/a"] == [("folding treadmill", 60.0), ("bing only", 5.0), ("gsc only", 5.0)]


# ---------- the critic ----------

def entry(**kw):
    pick = {"keywords": "folding treadmill", "index": "SportsAndOutdoors", "must": ["treadmill"], "avoid": [], "role": ""}
    pick.update(kw.pop("pick", {}))
    return {"url": "https://example.com/home-gym/", "box": True, "topic": "home treadmills", "picks": [pick], **kw}


@pytest.mark.parametrize("bad,reason", [
    (entry(topic="treadmills for anxiety"), "medical wording in topic: 'anxiety'"),
    (entry(pick={"role": "Helps heal sore knees"}), "medical wording in role: 'heal'"),
    (entry(pick={"keywords": "kidney cleanse tea"}), "medical wording in keywords: 'kidney'"),
    (entry(pick={"keywords": "weight loss pills"}), "medical wording in keywords: 'weight loss pills'"),
    (entry(topic="supplements that cure diabetes"), "medical wording in topic: 'cure'"),
    (entry(url="https://example.com/vitamins-that-help-with-depression/"), "medical wording in page URL: 'depression'"),
    (entry(topic="best home treadmills"), "superlative in topic: 'best'"),
    (entry(pick={"role": "The #1 treadmill"}), "superlative in role: '#1'"),
    (entry(pick={"role": "Guaranteed results"}), "superlative in role: 'guaranteed'"),
    (entry(pick={"keywords": "top treadmill"}), "superlative in keywords: 'top'"),
    (entry(pick={"role": "Under $300 and quiet"}), "price claim in role: 'under $300'"),
    (entry(topic="cheapest treadmills"), "price claim in topic: 'cheapest'"),
    (entry(url="https://example.com/privacy-policy/"), "low-intent page: legal page"),
    (entry(url="https://example.com/about-us/"), "low-intent page: about or contact page"),
    (entry(url="https://example.com/tag/treadmills/"), "low-intent page: category, tag or author archive"),
    (entry(url="https://example.com/author/jane/"), "low-intent page: category, tag or author archive"),
    (entry(url="https://example.com/"), "low-intent page: home page"),
    (entry(url="https://example.com/fitness-hub/"), "low-intent page: hub page"),
    (entry(url="https://example.com/running/vo2-max-calculator/"), "low-intent page: calculator page"),
    (entry(url="https://example.com/news/new-treadmills/"), "low-intent page: news page"),
    (entry(topic="seo software", pick={"keywords": "seo software subscription", "index": "All", "must": ["software"]}),
     "software-only product type: 'seo software subscription'"),
    (entry(pick={"must": ["zz"]}), "required word 'zz' is under 3 letters"),
    (entry(pick={"must": []}), "no required words for 'folding treadmill'"),
    (entry(pick={"must": ["adios pro 4"], "avoid": ["pro"]}), "avoid 'pro' rules out required 'adios pro 4'"),
    (entry(picks=[]), "box planned with no product type"),
])
def test_critic_rejects(bad, reason):
    verdict = planner.critique(bad)
    assert verdict["passed"] is False and reason in verdict["reasons"]


@pytest.mark.parametrize("good", [
    entry(),
    entry(pick={"must": ["b12"]}),            # numeric model terms may be short
    entry(pick={"must": ["x 2"]}),
    entry(url="https://dogs.example/frenchie-training/", topic="french bulldog training treats",
          pick={"keywords": "dog training treats", "index": "PetSupplies", "must": ["treat"]}),
    entry(url="https://dogs.example/healthy-treats-guide/", topic="healthy french bulldog treats"),
    entry(pick={"keywords": "womens running tank top", "must": ["tank"]}),
    entry(url="https://example.com/fitness-and-health-calculators/bmi-guide/"),  # an article in the calculators section
    entry(pick={"keywords": "prompt engineering book", "index": "Books", "must": ["prompt"]}),
    {"url": "https://example.com/privacy/", "box": False, "picks": []},  # no box: nothing to check
])
def test_critic_passes(good):
    assert planner.critique(good) == {"passed": True, "reasons": []}


def test_critic_takes_plan_entries_too():
    pe = products.PlanEntry(url="https://example.com/x/", box=True, topic="best boots",
                            picks=(products.Pick("boots", "All", ("boot",), ("boot",), ""),))
    reasons = planner.critique(pe)["reasons"]
    assert "superlative in topic: 'best'" in reasons and "avoid 'boot' rules out required 'boot'" in reasons


def test_critic_report_lists_flagged_reviewed_entries_without_changing_them():
    reviewed = {"example.com/a": entry(topic="best treadmills"), "example.com/b": entry(), "example.com/c": {"box": False}}
    before = json.dumps(reviewed, sort_keys=True)
    md = planner.critic_report(reviewed, today="2026-11-30")
    assert "Entries flagged: 1" in md and "| example.com/a | best treadmills | superlative in topic: 'best' |" in md
    assert "example.com/b" not in md and json.dumps(reviewed, sort_keys=True) == before


# ---------- plan-auto.json and the picker ----------

class FakeAPI:
    def __init__(self, searches=None, fail=False):
        self.searches, self.asked, self.calls, self.fail = searches or {}, [], 0, fail

    def get_items(self, asins, tag):
        return {}

    def search(self, keywords, tag, index="All", count=10):
        self.asked.append((keywords, index, tag))
        self.calls += 1
        if self.fail:
            raise amazon.AmazonError("searchItems: HTTP 503 InternalServerException")
        return self.searches.get(keywords, [])


def item(asin, title):
    return Item(asin=asin, title=title, url=f"https://www.amazon.com/dp/{asin}?tag=ex-20", image=f"https://m.media-amazon.com/{asin}.jpg", available=True)


def auto(url, keywords, must, passed=True, box=True):
    e = {"url": url, "box": box, "topic": keywords, "why": "auto", "source": "auto",
         "picks": [{"keywords": keywords, "index": "All", "must": must, "avoid": [], "role": ""}]}
    e["critic"] = {"passed": passed, "reasons": [] if passed else ["x"]}
    return e


def test_auto_plan_loads_only_entries_the_critic_passes(tmp_path):
    path = tmp_path / "plan-auto.json"
    path.write_text(json.dumps({
        "example.com/ok": auto("https://example.com/ok/", "folding treadmill", ["treadmill"]),
        "example.com/rejected": auto("https://example.com/rejected/", "folding treadmill", ["treadmill"], passed=False),
        "example.com/edited": auto("https://example.com/edited/", "best treadmill", ["treadmill"]),  # passed by hand, critic says no
    }))
    assert list(products.load_auto_plan(path)) == ["example.com/ok"]
    assert products.load_auto_plan(tmp_path / "missing.json") == {}


def test_picker_uses_reviewed_plan_then_auto_plan_then_a_title_the_critic_passes():
    reviewed = {"example.com/a": products.PlanEntry(url="https://example.com/a/", box=False)}
    auto_plan = {"example.com/a": products.entry_from_dict("example.com/a", auto("https://example.com/a/", "x treadmill", ["treadmill"])),
                 "example.com/b": products.entry_from_dict("example.com/b", auto("https://example.com/b/", "folding treadmill", ["treadmill"]))}
    pk = products.Picker(FakeAPI(), reviewed, auto_plan=auto_plan, image_check=lambda u: True, log=lambda *a: None)
    assert pk.entry("https://example.com/a/", "Best Treadmills").box is False           # the reviewed plan wins
    assert pk.entry("https://example.com/b/", "Best Rowing Machines").topic == "folding treadmill"  # then the planner
    assert pk.entry("https://example.com/c/", "Best Rowing Machines").picks[0].must == ("machine",)  # then the title
    assert pk.entry("https://example.com/d/", "Best Vitamins That Help With Anxiety") is None  # the critic says no
    assert pk.entry("https://example.com/privacy-policy/", "Best Privacy Screens") is None    # low-intent page
    assert not pk.wants_box("https://example.com/news/x/", "Best Treadmills")


def test_picker_reads_the_auto_plan_from_disk_only_with_the_default_plan():
    pk = products.Picker(FakeAPI(), {}, image_check=lambda u: True, log=lambda *a: None)
    assert pk.auto_plan == {}


def test_verify_keeps_entries_with_a_passing_product_and_rejects_the_rest():
    plan = {"example.com/a": auto("https://example.com/a/", "folding treadmill", ["treadmill"]),
            "example.com/b": auto("https://example.com/b/", "garmin enduro 3", ["garmin", "enduro 3"]),
            "example.com/c": auto("https://example.com/c/", "x", ["x"], passed=False)}
    api = FakeAPI(searches={"folding treadmill": [item("B0TREAD001", "Folding Treadmill for Home")],
                            "garmin enduro 3": [item("B0ENDU0002", "Garmin Enduro 2 Watch")]})
    counts = planner.verify(plan, api, lambda domain: "ex-20", log=lambda *a: None)
    assert counts == {"checked": 2, "confirmed": 1, "no_product": 1, "unknown": 0}
    assert plan["example.com/a"]["critic"]["passed"] and not plan["example.com/b"]["critic"]["passed"]
    assert all(tag == "ex-20" for _, _, tag in api.asked)
    outage = {"example.com/a": auto("https://example.com/a/", "folding treadmill", ["treadmill"])}
    assert planner.verify(outage, FakeAPI(fail=True), lambda d: "ex-20", log=lambda *a: None)["unknown"] == 1
    assert outage["example.com/a"]["critic"]["passed"]  # an outage is not a verdict


def test_cli_plan_new_writes_plan_auto_and_skips_verify_without_credentials(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AMAZON_CREATORS_CREDENTIAL_ID", raising=False)
    monkeypatch.delenv("AMAZON_CREATORS_CREDENTIAL_SECRET", raising=False)
    write_report(tmp_path / "reports" / "2026-11-28")
    (tmp_path / "data" / "products").mkdir(parents=True)
    (tmp_path / "data" / "products" / "plan.json").write_text(json.dumps({"example.com/reviewed-page": {"box": True, "topic": "best x",
                                                                          "picks": [{"keywords": "x", "must": ["xyz"]}]}}))
    (tmp_path / "data" / "products" / "lexicon.yaml").write_text(LEXICON_YAML)
    (tmp_path / "sites.yaml").write_text("sites:\n  - domain: example.com\n    tags: [ex-20]\n")
    cli.main(["plan-new", "--verify", "--critic-report", "docs/critic.md"])
    out = capsys.readouterr().out
    assert "verify skipped" in out and "2 unreviewed pages planned" in out
    plan = json.loads((tmp_path / "data" / "products" / "plan-auto.json").read_text())
    assert set(plan) == {"example.com/home-gym", "example.com/review/garmin-enduro-3"}
    assert all(e["source"] == "auto" and "critic" in e for e in plan.values())
    assert "superlative in topic: 'best'" in (tmp_path / "docs" / "critic.md").read_text()


def test_superlatives_are_stripped_from_phrases_not_left_for_the_critic():
    from ace import planner
    assert planner.clean_phrase("best protein for crossfit") == "protein for crossfit"
    assert planner.clean_phrase("Protein Powder - Top Picks") == "Protein Powder"
    assert "best" not in planner.clean_phrase("the most comfortable best running socks").lower()


def test_a_best_list_with_a_year_is_not_read_as_a_model_page():
    from ace import products
    e = products.auto_entry("https://example.com/x/", "7 Best Protein for CrossFit (2026) | Top Recovery Powders")
    assert e.picks[0].keywords == "Protein for CrossFit" and e.picks[0].must == ("protein",)
    m = products.auto_entry("https://example.com/y/", "Brooks Cascadia 20 (2026)")
    assert m is not None and "cascadia 20" in m.picks[0].must  # model number kept with its name
