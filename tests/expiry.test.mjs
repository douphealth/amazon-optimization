// Run from the repository root with: workerd test tests/expiry.capnp
import { plainLinks, fullArticle, suppressBlocks } from "./ace-expiry.mjs";

function check(truth, message) {
  if (!truth) throw new Error(message);
}

export default {
  async test() {
    const req = new Request("https://example.com/boots/", {
      headers: { range: "bytes=0-1000", "if-none-match": "old", "accept-language": "en" }
    });
    const request = fullArticle(req);
    check(!request.headers.has("range") && !request.headers.has("if-none-match"), "a partial body could be reused");
    check(request.headers.get("accept-language") === "en" && req.headers.has("range"), "unrelated request changed");
    const markup = '<header>Header</header><article><p>Keep this original copy.</p>' +
        '<div class="ace-quick-picks" data-ace-box="3" data-asins="B000000001,B000000002">' +
        '<p>Expired title</p><img src="https://m.media-amazon.com/expired.jpg">' +
        '<a href="https://example.invalid/?tag=bad">stale link</a></div>' +
        '<div class="ace-quick-picks">unmarked stale content</div>' +
        '<section data-ace-box="3" data-asins="unsafe">malformed content</section>' +
        '<a href="/reference">Outside the box</a></article>';
    const html = () => new Response(markup, { headers: {
      "content-type": "text/html; charset=UTF-8", "etag": "old", "cache-control": "public, max-age=86400",
      "content-security-policy": "default-src 'self'", "cloudflare-cdn-cache-control": "max-age=7200"
    }});
    for (const tags of [{}, { "other.test": "other-20" }, { "example.com": "example-20" }]) {
      const out = suppressBlocks(request, html(), tags);
      const body = await out.text();
      check(!/expired|stale|malformed|example\.invalid|data-ace-box/i.test(body), "stale product block survived");
      check(body.includes("Keep this original copy.") && body.includes("Outside the box"), "article was changed");
      check(!out.headers.has("etag") && !out.headers.has("cloudflare-cdn-cache-control"), "old validator retained");
      check(out.headers.get("cache-control").includes("no-store"), "emergency representation was cacheable");
      check(out.headers.get("content-security-policy") === "default-src 'self'", "CSP dropped");
      if (tags["example.com"]) {
        check((body.match(/tag=example-20/g) || []).length === 2, "wrong link count");
        check(body.includes("qualifying purchases") && body.includes("sponsored nofollow"), "disclosure or rel missing");
      } else check(!body.includes("amazon.com"), "tag invented for unknown host");
    }
    const asset = new Response("data", { headers: { "content-type": "application/json" } });
    check(suppressBlocks(request, asset) === asset, "non-HTML asset touched");
    for (const status of [206, 304]) {
      const partial = new Response(null, { status, headers: { "content-type": "text/html" } });
      check(suppressBlocks(request, partial).status === 503, "unexpected incomplete response was used");
    }
    for (const ids of [null, "", "B000000001,B000000001", "<img>", "B000000001,B000000002,B000000003,B000000004"]) {
      check(!plainLinks(ids, "example-20"), "invalid ASIN accepted");
    }
    check(!plainLinks("B000000001", 'bad" onclick="x-20'), "invalid tag accepted");
  }
};
