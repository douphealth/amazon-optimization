/**
 * Optional server-side emergency fallback for explicitly selected public article routes.
 * This module has NO fetch handler, bindings, scheduled task or deployment configuration.
 * Compose it into the site's existing Worker only after staging and owner review.
 * It deliberately never trusts a date on the page, or contacts Amazon on a visitor request.
 */

const ASIN = /^[A-Z0-9]{10}$/;
const TAG = /^[a-z0-9][a-z0-9-]{0,58}-20$/;
const EMPTY = "";
const DISCLOSURE = "<p>As an Amazon Associate I earn from qualifying purchases.</p>";

/** No trusted, site-specific approval -> no links. Never copy a destination or tag from the HTML. */
export function plainLinks(asins, tag) {
  if (typeof asins !== "string" || typeof tag !== "string" || !TAG.test(tag)) return EMPTY;
  const ids = asins.split(",");
  if (ids.length > 3 || new Set(ids).size !== ids.length || !ids.every(id => ASIN.test(id))) return EMPTY;
  const items = ids.map((id, i) =>
    '<li><a href="https://www.amazon.com/dp/' + id + '/?tag=' + tag + '" rel="sponsored nofollow noopener">' +
    (ids.length === 1 ? "View on Amazon" : "View option " + (i + 1) + " on Amazon") + "</a></li>"
  );
  return '<aside class="ace-links-only">' + DISCLOSURE + '<ul>' +
    items.join("") + "</ul></aside>";
}

/** Fetch a complete representation, not a 304 that resurrects an old browser copy. */
export function fullArticle(request) {
  if (request.method !== "GET") throw new TypeError("Only public GET article routes are supported");
  const headers = new Headers(request.headers);
  for (const header of ["if-modified-since", "if-none-match", "if-range", "range"]) headers.delete(header);
  return new Request(request, { headers });
}

export function suppressBlocks(request, response, approvedTags = {}) {
  const type = (response.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
  if (response.status === 304 || (response.status === 206 && type === "text/html")) {
    return new Response("Complete article unavailable. Please retry.", {
      status: 503, headers: { "cache-control": "no-store", "retry-after": "60" }
    });
  }
  if (type !== "text/html" || !response.body) return response;
  const host = new URL(request.url).hostname;
  const tag = Object.hasOwn(approvedTags, host) ? approvedTags[host] : null;
  const cleaned = new HTMLRewriter()
    .on("[data-ace-box]", {
      element(element) {
        const links = plainLinks(element.getAttribute("data-asins"), tag);
        element.replace(links || DISCLOSURE, { html: true });
      }
    })
    .on("div.ace-quick-picks:not([data-ace-box])", { element: element => element.replace(DISCLOSURE, { html: true }) })
    .transform(response);
  // Preserve CSP, cookies, status and unrelated headers. Do not retain origin validators
  // or permit an emergency representation to mask a later switch back to normal rendering.
  const result = new Response(cleaned.body, cleaned);
  for (const header of ["content-length", "content-md5", "digest", "content-digest", "etag", "last-modified",
                        "accept-ranges", "content-range", "cdn-cache-control", "cloudflare-cdn-cache-control"]) {
    result.headers.delete(header);
  }
  result.headers.set("cache-control", "private, no-store");
  return result;
}
