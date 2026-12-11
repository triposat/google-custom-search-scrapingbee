"""Serve Custom Search JSON API responses from ScrapingBee's Google Search API.

Point existing Custom Search code at this server instead of
https://www.googleapis.com or https://customsearch.googleapis.com and keep
most of the request and response format.
"""
import asyncio
import contextvars
import html
import itertools
import logging
import os
import re
import secrets
import time
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

SB_URL = "https://app.scrapingbee.com/api/v1/google"
SB_KEY = os.environ["SCRAPINGBEE_API_KEY"]
ADAPTER_KEY = os.environ["ADAPTER_KEY"]  # the value your clients send as ?key=

# Use your real cx IDs as keys, so clients keep sending the same cx. Copy
# "Sites to search" and "Sites to exclude" from the control panel exactly as
# they appear there. An engine without "sites" runs a full web search.
# "defaults" holds engine settings, such as SafeSearch, that clients never sent.
ENGINES = {
    "web": {"exclude": ["*.pinterest.com/*"], "defaults": {"safe": "active"}},
    "dev-docs": {"sites": ["docs.python.org/*", "developer.mozilla.org/*", "*.stackoverflow.com/*"]},
}

# Other cse.list parameters in Google's discovery document. The adapter rejects
# them, and the img* image filters, instead of ignoring them. Google ranks web
# results by relevance, so sort is rejected too. Use dateRestrict for recency.
UNSUPPORTED = {"searchType", "lr", "cr", "rights", "linkSite", "relatedSite", "sort",
               "c2coff", "googlehost", "snippetLength", "enableAlternateSearchHandler"}
SLOT_WAIT = 60  # seconds to wait for a free concurrent request slot after a 429
CACHE_TTL = int(os.environ.get("CACHE_TTL", "3600"))  # seconds to keep a query's pages, 0 for none
MAX_TERMS = 32  # Google ignores query terms after the 32nd. OR doesn't count.
# Chinese, Japanese, Thai, Lao, Khmer, and Burmese write words without spaces.
NO_SPACE_SCRIPT = re.compile(
    r"[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
COUNTRY_FIXES = {"uk": "gb"}  # Custom Search codes that differ from ISO 3166
ERRORS = {400: ("INVALID_ARGUMENT", "badRequest"),
          429: ("RESOURCE_EXHAUSTED", "rateLimitExceeded"),
          503: ("UNAVAILABLE", "backendError")}

app = FastAPI()
log = logging.getLogger("uvicorn.error")
client = httpx.AsyncClient(timeout=120, headers={"Authorization": f"Bearer {SB_KEY}"})
plain = httpx.AsyncClient(timeout=15)
cache: dict[tuple, dict] = {}
# The ScrapingBee calls behind the current client request, for its summary log line.
calls: contextvars.ContextVar[list] = contextvars.ContextVar("calls")


def compile_pattern(pattern: str) -> re.Pattern:
    # Google's URL patterns: *.example.com/* covers every subdomain, and
    # www.example.com/* also covers example.com. After the first * in the path,
    # the URL must contain each remaining part, in any order. A pattern
    # without * names one page.
    host, _, path = pattern.partition("/")
    host = host.lower()
    first, *rest = ("/" + path).split("*")
    if host.startswith("*."):
        host_rx = r"([^/]*\.)?" + re.escape(host[2:])
    elif host.startswith("www.") and rest:
        host_rx = r"(www\.)?" + re.escape(host[4:])
    else:
        host_rx = re.escape(host)
    if not rest:
        return re.compile(host_rx + re.escape(first) + "$")
    return re.compile(host_rx + re.escape(first) + "".join(f"(?=.*{re.escape(s)})" for s in rest if s))


def site_terms(patterns: list[str]) -> list[str]:
    # One site: term per host and fixed path prefix, such as github.com/python.
    terms = []
    for pattern in patterns:
        host, _, path = pattern.partition("/")
        host = host.lower().removeprefix("*.").removeprefix("www.")
        prefix = path.split("*")[0].rstrip("/")
        terms.append(f"{host}/{prefix}" if prefix else host)
    return [t for t in dict.fromkeys(terms) if not any(t.startswith(o + "/") for o in terms)]


def rules_for(engine: dict) -> dict:
    sites, exclude = engine.get("sites", []), engine.get("exclude", [])
    return {"include": [compile_pattern(s) for s in sites],
            "exclude": [compile_pattern(s) for s in exclude],
            "sites": site_terms(sites), "not_sites": site_terms(exclude),
            "defaults": engine.get("defaults", {})}


RULES = {cx: rules_for(engine) for cx, engine in ENGINES.items()}


def cse_error(code: int, message: str) -> JSONResponse:
    status, reason = ERRORS[code]
    body = {"error": {"code": code, "message": message, "status": status,
                      "errors": [{"message": message, "domain": "global", "reason": reason}]}}
    return JSONResponse(body, status_code=code)


def build_query(p: dict) -> str:
    q = p["q"]
    if p.get("exactTerms"):
        q += ' "' + p["exactTerms"].replace('"', "") + '"'
    if p.get("excludeTerms"):
        q += ' -"' + p["excludeTerms"].replace('"', "") + '"'
    if p.get("orTerms"):
        q += " (" + " OR ".join(p["orTerms"].split()) + ")"
    if p.get("hq"):
        q += f" {p['hq']}"
    if p.get("fileType"):
        q += f" filetype:{p['fileType']}"
    if p.get("lowRange"):
        q += f" {p['lowRange']}..{p['highRange']}"
    if p.get("siteSearch"):
        prefix = "-" if p.get("siteSearchFilter") == "e" else ""
        q += f" {prefix}site:{p['siteSearch']}"
    return q.strip()


def site_group(sites: list[str]) -> str:
    if len(sites) == 1:  # (site:github.com/python) in parentheses didn't restrict results
        return f" site:{sites[0]}"
    return " (" + " OR ".join(f"site:{s}" for s in sites) + ")" if sites else ""


def term_count(query: str) -> int:
    # Count each character of those scripts as a term, and each run of other
    # text as one more. A word has at least one character, so this doesn't
    # count fewer terms than the words in the query.
    return sum(len(NO_SPACE_SCRIPT.findall(w)) + sum(1 for s in NO_SPACE_SCRIPT.split(w) if s)
               for w in query.split() if w != "OR")


def queries(p: dict, rules: dict) -> list[str]:
    # A long site: group passes Google's 32-term limit, and Google drops the
    # sites at the end without an error. Split the group so each query fits.
    base = build_query(p)
    room = max(MAX_TERMS - term_count(base), 1)
    sites = rules["sites"]
    groups = [sites[i:i + room] for i in range(0, len(sites), room)] or [[]]
    excluded = "".join(f" -site:{s}" for s in rules["not_sites"])
    return [base + site_group(g) + excluded for g in groups]


def build_params(p: dict, query: str, page: int) -> dict:
    country = (p.get("gl") or "us").lower()
    params = {"search": query, "page": page,
              "country_code": COUNTRY_FIXES.get(country, country)}
    extra = []
    if p.get("dateRestrict"):
        extra.append(f"tbs=qdr:{p['dateRestrict']}")  # Custom Search format, such as d7 or m6
    if p.get("safe") == "active":
        extra.append("safe=1")
    if p.get("filter") == "0":
        extra.append("filter=0")
    if p.get("hl"):
        extra.append(f"locale={p['hl']}")
    if extra:
        params["extra_params"] = "&".join(extra)  # httpx URL-encodes it
    return params


def result_filters(p: dict) -> dict:
    # Filters that change which results come back, keyed by Custom Search name,
    # with the parameter that shows each one in the Google URL.
    wanted = {}
    if p.get("dateRestrict"):
        wanted["dateRestrict"] = ("tbs", f"qdr:{p['dateRestrict']}")
    if p.get("safe") == "active":
        wanted["safe"] = ("safe", "active")
    if p.get("filter") == "0":
        wanted["filter"] = ("filter", "0")
    return wanted


class Unfiltered(Exception):
    """The response didn't confirm a filter that the request carried."""


def is_wrapper(url: str) -> bool:
    # Google result wrappers live on google.com under these paths. Other
    # google.com pages, such as developers.google.com, are real results.
    parts = urlparse(url)
    return (not parts.hostname
            or (parts.hostname in ("google.com", "www.google.com")
                and parts.path.startswith(("/goto", "/url", "/search"))))


def in_scope(url: str, rules: dict) -> bool:
    if is_wrapper(url):
        return False
    parts = urlparse(url)
    target = parts.hostname + (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    allowed = not rules["include"] or any(rx.match(target) for rx in rules["include"])
    return allowed and not any(rx.match(target) for rx in rules["exclude"])


async def resolve(url: str) -> str:
    # Google can return result links as /goto redirects. A GET request without
    # redirect following has the destination in the Location header.
    if url.startswith("/goto?"):
        url = "https://www.google.com" + url
    parts = urlparse(url)
    if parts.hostname not in ("google.com", "www.google.com") or parts.path != "/goto":
        return url  # only Google's own redirects are fetched
    try:
        r = await plain.get(url, follow_redirects=False)
        return r.headers.get("location", url)
    except httpx.HTTPError:
        return url


async def fetch(params: dict) -> httpx.Response:
    waited, errors = 0, 0
    while True:
        r = await client.get(SB_URL, params=params)
        if r.status_code == 429 and waited < SLOT_WAIT:
            # The plan's concurrent request limit. ScrapingBee doesn't bill a
            # 429 and says how long to wait in Retry-After.
            wait = r.headers.get("retry-after", "")
            wait = min(max(int(wait), 1) if wait.isdigit() else 1, SLOT_WAIT - waited)
        elif r.status_code >= 500 and errors < 2:
            errors += 1
            wait = 2 ** (errors - 1)  # retry 5xx responses with backoff
        else:
            if waited:
                log.info("waited %ss after 429 or 5xx responses", waited)
            return r
        waited += wait
        await asyncio.sleep(wait)


async def search(p: dict, query: str, rules: dict, page: int, retry: bool = True) -> list[dict] | None:
    r = await fetch(build_params(p, query, page))
    # ScrapingBee support can locate a call from its spb-request-id.
    log.info("scrapingbee status=%s spb-cost=%s spb-request-id=%s",
             r.status_code, r.headers.get("spb-cost"), r.headers.get("spb-request-id"))
    # Record each call's outcome for the summary line, 200 responses included.
    record = {"credits": int(r.headers.get("spb-cost") or 0), "outcome": f"http_{r.status_code}"}
    calls.get([]).append(record)
    r.raise_for_status()
    data = r.json()
    meta = data.get("meta_data") or {}
    # meta_data.url is the Google URL that ScrapingBee requested. A filter missing
    # from it may not have reached Google, so check each one.
    google = parse_qs(urlparse(meta.get("url") or "").query)
    missing = [name for name, (key, value) in result_filters(p).items()
               if value not in ",".join(google.get(key, [])).split(",")]
    if missing:
        record["outcome"] = "unfiltered"
        if retry:
            return await search(p, query, rules, page, retry=False)  # try the call once more
        raise Unfiltered(", ".join(missing))
    if meta.get("zero_results_for_original_query"):
        record["outcome"] = "no_match"
        return None  # nothing matched, and Google showed results for a looser query
    organic = [o for o in data.get("organic_results", []) if o.get("url")]
    urls = await asyncio.gather(*(resolve(o["url"]) for o in organic))
    kept = [{**o, "url": url} for o, url in zip(organic, urls) if in_scope(url, rules)]
    record["outcome"] = "empty" if not organic else "ok" if len(kept) * 2 >= len(organic) else "off_scope"
    if rules["sites"] and retry and record["outcome"] == "off_scope":
        return await search(p, query, rules, page, retry=False)  # the site: group missed, try once more
    return kept


async def search_all(p: dict, rules: dict, page: int) -> list[dict] | None:
    # Run one query per site group and interleave the results by rank.
    pages = await asyncio.gather(*(search(p, q, rules, page) for q in queries(p, rules)))
    if all(r is None for r in pages):
        return None
    merged = {}
    for row in itertools.zip_longest(*(r or [] for r in pages)):
        for o in row:
            if o:
                merged.setdefault(o["url"], o)
    return list(merged.values())


def query_state(p: dict) -> dict:
    # One entry per query. Its pages and identical requests share it.
    now = time.monotonic()
    for key in [k for k, e in cache.items() if e["expires"] <= now]:
        del cache[key]
    key = tuple(sorted((k, v) for k, v in p.items() if k not in ("key", "start", "num")))
    if key not in cache:
        entry = {"pages": {}, "slots": {}, "lock": asyncio.Lock(), "expires": now + CACHE_TTL}
        if not CACHE_TTL:
            return entry
        if len(cache) >= 10_000:
            del cache[next(iter(cache))]  # drop the oldest query
        cache[key] = entry
    return cache[key]


async def page_results(p: dict, rules: dict, state: dict, n: int) -> list[dict]:
    if n not in state["pages"]:
        state["pages"][n] = await search_all(p, rules, n) or []
    # Google's later pages can repeat results from earlier ones.
    shown = {o["url"] for m, rs in state["pages"].items() if m < n for o in rs}
    return [o for o in state["pages"][n] if o["url"] not in shown]


async def page_slots(p: dict, rules: dict, state: dict, n: int, end: int, borrow: bool) -> list:
    # Page n's results by position, up to position `end`. A short page can fill
    # its last positions from page n+1, which then skips those results. A
    # served position keeps its result, so later pages don't repeat it.
    slots = state["slots"]
    if n not in slots:
        lent = {o["url"] for o in slots.get(n - 1, []) if o}
        slots[n] = [o for o in await page_results(p, rules, state, n) if o["url"] not in lent]
    if len(slots[n]) < end and borrow and n + 1 not in slots:
        taken = {o["url"] for o in slots[n] if o}
        more = [o for o in await page_results(p, rules, state, n + 1) if o["url"] not in taken]
        slots[n] += more[:end - len(slots[n])]
    slots[n] += [None] * (end - len(slots[n]))  # a position served empty stays empty
    return slots[n][:end]


def summarize(cx: str, start: int, items: int, made: list[dict]) -> None:
    # One line per client request: divide credits by items for cost per result.
    log.info("request cx=%s start=%s items=%s scrapingbee_calls=%s credits=%s outcomes=%s",
             cx, start, items, len(made), sum(c["credits"] for c in made),
             ",".join(c["outcome"] for c in made) or "cached")


@app.get("/customsearch/v1")
@app.get("/customsearch/v1/siterestrict")  # Google's client libraries also call this path
async def cse_list(request: Request):
    p = dict(request.query_params)
    if not secrets.compare_digest((p.get("key") or "").encode(), ADAPTER_KEY.encode()):
        return cse_error(400, "API key not valid. Please pass a valid API key.")
    if p.get("cx") not in RULES or not p.get("q"):
        return cse_error(400, "Request contains an invalid argument.")
    rules = RULES[p["cx"]]
    if p.get("safe") == "safeUndefined":  # Custom Search falls back to the engine's setting
        del p["safe"]
    p = {**rules["defaults"], **p}  # a parameter in the request wins
    if p.get("safe") in ("high", "medium"):  # deprecated values that mean "active"
        p["safe"] = "active"
    unsupported = sorted(k for k in p if k in UNSUPPORTED or k.startswith("img"))
    if p.get("safe") not in (None, "active", "off"):
        unsupported.append(f"safe={p['safe']}")
    if bool(p.get("lowRange")) != bool(p.get("highRange")):
        unsupported.append("lowRange/highRange")
    if unsupported:
        return cse_error(400, f"Parameter not translated by the adapter: {', '.join(unsupported)}")
    try:
        num, start = int(p.get("num", 10)), int(p.get("start", 1))
    except ValueError:
        return cse_error(400, "Request contains an invalid argument.")
    start = start or 1  # some clients send start=0 for the first page
    if not 1 <= num <= 10 or start < 1 or start + num - 1 > 100:
        return cse_error(400, "Request contains an invalid argument.")
    if rules["sites"] and term_count(build_query(p)) >= MAX_TERMS:
        # No room is left for a site: term, so Google would drop it and ignore the sites.
        return cse_error(400, "Query too long to restrict to the engine's sites.")

    per_page = 10 * len(queries(p, rules))  # one Google page from each site group
    page, offset = (start - 1) // per_page + 1, (start - 1) % per_page
    end = offset + num
    state = query_state(p)
    made = []
    calls.set(made)
    try:
        async with state["lock"]:  # requests for one query take turns, so they share calls
            # Only a request that starts mid-page borrows, so start=1 never fetches page 2.
            results = await page_slots(p, rules, state, page, min(end, per_page), offset > 0)
            if end > per_page:  # the request runs into the next page
                results += await page_slots(p, rules, state, page + 1, end - per_page, False)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        summarize(p["cx"], start, 0, made)
        return cse_error(code if code in (400, 429) else 503, f"Upstream returned {code}")
    except httpx.HTTPError as exc:
        made.append({"credits": 0, "outcome": "network_error"})  # no response arrived
        summarize(p["cx"], start, 0, made)
        return cse_error(503, f"Upstream search failed: {exc.__class__.__name__}")
    except Unfiltered as exc:
        summarize(p["cx"], start, 0, made)
        return cse_error(503, f"Upstream results didn't confirm these filters: {exc}")

    items = []
    for o in filter(None, results[offset:end]):
        title, snippet = o.get("title") or "", o.get("description") or ""
        items.append({"kind": "customsearch#result", "title": title,
                      "htmlTitle": html.escape(title), "link": o["url"],
                      "displayLink": urlparse(o["url"]).hostname,
                      "snippet": snippet, "htmlSnippet": html.escape(snippet),
                      "formattedUrl": o["url"], "htmlFormattedUrl": html.escape(o["url"])})
    summarize(p["cx"], start, len(items), made)
    request_meta = {"searchTerms": p["q"], "count": len(items), "startIndex": start, "cx": p["cx"]}
    body = {"kind": "customsearch#search",
            "queries": {"request": [request_meta]},
            "searchInformation": {"totalResults": str(len(items))}}
    if items:  # like Custom Search, omit "items" when nothing matched
        body["items"] = items
        if start + 2 * num - 1 <= 100:
            body["queries"]["nextPage"] = [{**request_meta, "startIndex": start + num}]
    return body
