"""Offline tests: the ScrapingBee API and Google redirects are mocked."""
import logging
import re
from urllib.parse import urlencode

import httpx
import pytest
from fastapi.testclient import TestClient

import cse_adapter

KEY = "test-adapter-key"
calls = []


def organic(*urls, **meta):
    return {"meta_data": meta, "organic_results": [
        {"url": u, "title": f"<b>Title</b> {i}", "description": f"Snippet {i} & more"}
        for i, u in enumerate(urls)]}


def google_url(params):
    # Like the real API, report the Google URL it requested in meta_data.url.
    extra = dict(pair.split("=", 1) for pair in params.get("extra_params", "").split("&") if "=" in pair)
    query = {"q": params.get("search", ""), "hl": extra.get("locale", "en")}
    if "tbs" in extra:
        query["tbs"] = extra["tbs"]
    if extra.get("safe") in ("1", "true"):
        query["safe"] = "active"
    if "filter" in extra:
        query["filter"] = extra["filter"]
    return "https://www.google.com/search?" + urlencode(query)


def install(upstream_handler, goto_handler=None):
    """Swap both HTTP clients for mocked transports."""
    def sb(request):
        params = dict(request.url.params)
        calls.append(params)
        response = upstream_handler(request)
        if response.status_code == 200:
            body = response.json()
            meta = body.setdefault("meta_data", {})
            if "url" not in meta:  # a test sets url=None to simulate an unconfirmed response
                meta["url"] = google_url(params)
                headers = {k: v for k, v in response.headers.items()
                           if k.lower() not in ("content-length", "content-type")}
                return httpx.Response(200, json=body, headers=headers)
        return response
    cse_adapter.client = httpx.AsyncClient(transport=httpx.MockTransport(sb))
    cse_adapter.plain = httpx.AsyncClient(transport=httpx.MockTransport(
        goto_handler or (lambda r: httpx.Response(404))))


@pytest.fixture(autouse=True)
def reset(monkeypatch):
    calls.clear()
    cse_adapter.cache.clear()

    async def no_sleep(_):
        return None
    monkeypatch.setattr(cse_adapter.asyncio, "sleep", no_sleep)


@pytest.fixture
def api():
    return TestClient(cse_adapter.app)


def get(api, **params):
    return api.get("/customsearch/v1", params={"key": KEY, **params})


def test_whole_web_returns_custom_search_shape(api):
    install(lambda r: httpx.Response(200, json=organic(
        "https://a.example/1", "https://developers.google.com/x", "https://b.example/2")))
    body = get(api, cx="web", q="test", num=2).json()
    assert body["kind"] == "customsearch#search"
    assert [i["link"] for i in body["items"]] == ["https://a.example/1",
                                                   "https://developers.google.com/x"]
    assert body["items"][0]["htmlTitle"] == "&lt;b&gt;Title&lt;/b&gt; 0"
    assert body["items"][0]["htmlSnippet"] == "Snippet 0 &amp; more"
    assert body["queries"]["nextPage"][0]["startIndex"] == 3


def test_engine_sites_filter_by_hostname(api):
    install(lambda r: httpx.Response(200, json=organic(
        "https://meta.stackoverflow.com/q/1", "https://evil.example/x",
        "https://docs.python.org/3/library/socket.html")))
    body = get(api, cx="dev-docs", q="timeout").json()
    assert [i["displayLink"] for i in body["items"]] == ["meta.stackoverflow.com", "docs.python.org"]
    assert "(site:docs.python.org OR site:developer.mozilla.org OR site:stackoverflow.com)" \
        in calls[0]["search"]


def test_goto_links_are_resolved_and_wrappers_dropped(api):
    install(lambda r: httpx.Response(200, json=organic(
        "/goto?url=CAES123", "https://www.google.com/url?q=CAES456", "https://c.example/")),
        goto_handler=lambda r: httpx.Response(302, headers={"location": "https://dest.example/page"}))
    body = get(api, cx="web", q="test").json()
    assert [i["link"] for i in body["items"]] == ["https://dest.example/page", "https://c.example/"]


def test_parameters_are_translated(api):
    install(lambda r: httpx.Response(200, json=organic("https://a.example/")))
    get(api, cx="web", q="news", gl="uk", hl="de", dateRestrict="d7",
        safe="active", filter="0", exactTerms='say "hi"', fileType="pdf")
    sent = calls[0]
    assert sent["country_code"] == "gb"
    assert sent["extra_params"] == "tbs=qdr:d7&safe=1&filter=0&locale=de"
    assert sent["search"] == 'news "say hi" filetype:pdf -site:pinterest.com'


@pytest.mark.parametrize("params, message", [
    ({"cx": "web", "q": "x", "lr": "lang_de"}, "Parameter not translated by the adapter: lr"),
    ({"cx": "web", "q": "x", "sort": "date:r:20260101:20261201"}, "Parameter not translated by the adapter: sort"),
    ({"cx": "web", "q": "x", "sort": "date"}, "Parameter not translated by the adapter: sort"),
    ({"cx": "web", "q": "x", "lowRange": "5"}, "Parameter not translated by the adapter: lowRange/highRange"),
    ({"cx": "web", "q": "x", "snippetLength": "300"}, "Parameter not translated by the adapter: snippetLength"),
    ({"cx": "web", "q": "x", "start": 92}, "Request contains an invalid argument."),
    ({"cx": "web", "q": "x", "start": -1}, "Request contains an invalid argument."),
    ({"cx": "web"}, "Request contains an invalid argument."),
    ({"cx": "missing", "q": "x"}, "Request contains an invalid argument."),
    ({"cx": "web", "q": "x", "key": "wrong"}, "API key not valid. Please pass a valid API key."),
])
def test_invalid_requests_fail_loudly(api, params, message):
    install(lambda r: httpx.Response(200, json=organic()))
    r = api.get("/customsearch/v1", params={"key": KEY, **params})
    assert r.status_code == 400
    assert r.json()["error"]["message"] == message
    assert r.json()["error"]["status"] == "INVALID_ARGUMENT"
    assert calls == []


def test_empty_result_omits_items(api):
    install(lambda r: httpx.Response(200, json=organic()))
    body = get(api, cx="web", q="nothing").json()
    assert "items" not in body and body["searchInformation"]["totalResults"] == "0"


def test_upstream_5xx_is_retried_then_reported(api):
    install(lambda r: httpx.Response(500))
    r = get(api, cx="web", q="x")
    assert r.status_code == 503 and len(calls) == 3


def test_upstream_429_is_retried_then_passed_through(api):
    install(lambda r: httpx.Response(429, headers={"Retry-After": "1"}))
    r = get(api, cx="web", q="x")
    assert r.status_code == 429 and r.json()["error"]["status"] == "RESOURCE_EXHAUSTED"
    assert len(calls) == cse_adapter.SLOT_WAIT + 1  # one call per second of waiting


def test_429_waits_for_retry_after(api, monkeypatch):
    waits = []

    async def record(seconds):
        waits.append(seconds)
    monkeypatch.setattr(cse_adapter.asyncio, "sleep", record)
    replies = iter([httpx.Response(429, headers={"Retry-After": "3"}),
                    httpx.Response(200, json=organic("https://a.example/"))])
    install(lambda r: next(replies))
    body = get(api, cx="web", q="x").json()
    assert waits == [3] and body["items"][0]["link"] == "https://a.example/"


def test_site_restricted_empty_page_is_retried_once(api):
    install(lambda r: httpx.Response(200, json=organic("https://off-scope.example/")))
    body = get(api, cx="dev-docs", q="x").json()
    assert "items" not in body and len(calls) == 2


def test_mostly_off_scope_page_is_retried_once(api):
    replies = iter([
        organic("https://docs.python.org/a", *[f"https://off{i}.example/" for i in range(9)]),
        organic(*[f"https://docs.python.org/{i}" for i in range(8)])])
    install(lambda r: httpx.Response(200, json=next(replies)))
    body = get(api, cx="dev-docs", q="x").json()
    assert len(calls) == 2 and len(body["items"]) == 8


def test_looser_query_fallback_returns_no_items(api):
    # Google found nothing for the query and showed results for a looser one.
    install(lambda r: httpx.Response(200, json=organic(
        "https://docs.python.org/3/", zero_results_for_original_query=True)))
    body = get(api, cx="dev-docs", q='"no such phrase" httpx').json()
    assert "items" not in body and len(calls) == 1


def test_siterestrict_path_is_served(api):
    install(lambda r: httpx.Response(200, json=organic("https://docs.python.org/3/")))
    r = api.get("/customsearch/v1/siterestrict",
                params={"key": KEY, "cx": "dev-docs", "q": "x"})
    assert r.status_code == 200 and r.json()["items"][0]["displayLink"] == "docs.python.org"


# Every cell of the pattern table on Google's help page "Update sites in your
# search engine", plus the two dogs examples from the same page.
GOOGLE_PATTERN_TABLE = [
    ("www.example.com/", "www.example.com/", True),
    ("www.example.com/", "example.com/", False),
    ("www.example.com/", "host.example.com/", False),
    ("www.example.com/", "www.example.com/stamps", False),
    ("www.example.com/*", "www.example.com/", True),
    ("www.example.com/*", "www.example.com/stamps", True),
    ("www.example.com/*", "example.com/stamps", True),
    ("www.example.com/*", "host.example.com/", False),
    ("www.example.com/*", "host.example.com/stamps", False),
    ("www.example.com/*kites", "www.example.com/kites.html", True),
    ("www.example.com/*kites", "www.example.com/kites/page2.html", True),
    ("www.example.com/*kites", "www.example.com/funwithkites.html", True),
    ("www.example.com/*kites", "www.example.com", False),
    ("www.example.com/*kites", "www.example.com/stamps", False),
    ("www.example.com/product.asp*cat=Elec", "www.example.com/product.asp?sku=20283&cat=Elec", True),
    ("www.example.com/product.asp*cat=Elec", "www.example.com", False),
    ("www.example.com/product.asp*cat=Elec", "www.example.com/stamps", False),
    ("www.example.com/*kites*fly", "www.example.com/kites/howto/fly.html", True),
    ("www.example.com/*kites*fly", "www.example.com/fly/howto/kites.html", True),
    ("www.example.com/*kites*fly", "www.example.com/kites/help.html", False),
    ("www.example.com/*kites*fly", "www.example.com/help/fly.html", False),
    ("*.example.com/*", "www.example.com/stamps", True),
    ("*.example.com/*", "host.parent.example.com/kites", True),
    ("*.example.com/*", "example.com/kites/fly.html", True),
    ("*.example.com/*", "example.host.com/", False),
    ("www.example.com/dogs/*", "www.example.com/dogs/a.html", True),
    ("www.example.com/dogs/*", "www.example.com/dogs.html", False),
]


@pytest.mark.parametrize("pattern, url, expected", GOOGLE_PATTERN_TABLE)
def test_url_patterns_match_google_help_table(pattern, url, expected):
    rules = cse_adapter.rules_for({"sites": [pattern]})
    assert cse_adapter.in_scope("https://" + url, rules) is expected


def test_long_site_list_is_split_under_32_terms(api, monkeypatch):
    sites = [f"site{i}.example" for i in range(40)]
    monkeypatch.setitem(cse_adapter.RULES, "big", cse_adapter.rules_for(
        {"sites": [f"{s}/*" for s in sites]}))

    def reply(request):
        first = re.search(r"site:(site\d+\.example)", request.url.params["search"]).group(1)
        return httpx.Response(200, json=organic(f"https://{first}/a", f"https://{first}/b"))
    install(reply)
    body = get(api, cx="big", q="three word query").json()
    assert len(calls) == 2
    for sent in calls:
        assert sum(w != "OR" for w in sent["search"].split()) <= 32
    covered = re.findall(r"site:(site\d+\.example)", " ".join(c["search"] for c in calls))
    assert sorted(covered) == sorted(sites)
    assert [i["link"] for i in body["items"]] == [
        "https://site0.example/a", "https://site29.example/a",
        "https://site0.example/b", "https://site29.example/b"]


def test_path_patterns_and_excluded_sites(api, monkeypatch):
    monkeypatch.setitem(cse_adapter.RULES, "org", cse_adapter.rules_for(
        {"sites": ["github.com/python/*"], "exclude": ["github.com/python/peps/*"]}))
    install(lambda r: httpx.Response(200, json=organic(
        "https://github.com/python/cpython", "https://github.com/psf/requests",
        "https://github.com/python/peps/pull/1")))
    body = get(api, cx="org", q="asyncio").json()
    assert [i["link"] for i in body["items"]] == ["https://github.com/python/cpython"]
    assert calls[0]["search"] == "asyncio site:github.com/python -site:github.com/python/peps"


def test_whole_web_engine_drops_excluded_sites(api):
    install(lambda r: httpx.Response(200, json=organic(
        "https://www.pinterest.com/pin/1", "https://a.example/")))
    body = get(api, cx="web", q="x").json()
    assert [i["link"] for i in body["items"]] == ["https://a.example/"]


def test_engine_defaults_apply_unless_the_request_sets_them(api):
    install(lambda r: httpx.Response(200, json=organic("https://a.example/")))
    get(api, cx="web", q="x")
    get(api, cx="web", q="x", safe="off")
    assert calls[0]["extra_params"] == "safe=1" and "extra_params" not in calls[1]


def test_cjk_query_counts_each_character_as_a_term(api, monkeypatch):
    # Google counted this 19-character Japanese query as 8 terms. Counting each
    # character keeps every query within the limit.
    query = "非同期処理のタイムアウトを設定する方法"
    assert cse_adapter.term_count(query) == 19
    assert cse_adapter.term_count('"complete with a timeout" (a OR b)') == 6
    assert cse_adapter.term_count("Python中Django和Flask的区别") == 8  # 7 words
    monkeypatch.setitem(cse_adapter.RULES, "ja", cse_adapter.rules_for(
        {"sites": [f"site{i}.example/*" for i in range(31)]}))
    install(lambda r: httpx.Response(200, json=organic()))
    get(api, cx="ja", q=query)
    assert len(calls) >= 3
    for sent in calls:
        assert cse_adapter.term_count(sent["search"]) <= 32


def test_page_boundary_merge_drops_repeated_results(api):
    pages = {"1": organic(*[f"https://a.example/{i}" for i in range(10)]),
             "2": organic("https://a.example/9", "https://a.example/10", "https://a.example/11")}
    install(lambda r: httpx.Response(200, json=pages[r.url.params["page"]]))
    body = get(api, cx="web", q="x", start=8, num=5).json()
    assert [i["link"] for i in body["items"]] == [
        "https://a.example/7", "https://a.example/8", "https://a.example/9",
        "https://a.example/10", "https://a.example/11"]


def test_start_zero_is_the_first_page(api):
    install(lambda r: httpx.Response(200, json=organic("https://a.example/")))
    body = get(api, cx="web", q="x", start=0).json()
    assert body["queries"]["request"][0]["startIndex"] == 1
    assert calls[0]["page"] == "1"


@pytest.mark.parametrize("retry_after", ["0", "59", "120"])
def test_slot_wait_never_spins_or_exceeds_the_cap(api, monkeypatch, retry_after):
    waits = []

    async def record(seconds):
        waits.append(seconds)
    monkeypatch.setattr(cse_adapter.asyncio, "sleep", record)
    install(lambda r: httpx.Response(429, headers={"Retry-After": retry_after}))
    r = get(api, cx="web", q="x")
    assert r.status_code == 429
    assert all(w >= 1 for w in waits) and sum(waits) == cse_adapter.SLOT_WAIT


def test_repeated_query_is_served_from_the_cache(api):
    install(lambda r: httpx.Response(200, json=organic("https://a.example/")))
    first = get(api, cx="web", q="cached query").json()
    second = get(api, cx="web", q="cached query").json()
    assert first["items"] == second["items"] and len(calls) == 1
    get(api, cx="web", q="cached query", gl="de")
    assert len(calls) == 2  # different parameters, different cache entry


def test_later_pages_drop_results_shown_on_earlier_pages(api):
    pages = {"1": organic(*[f"https://a.example/{i}" for i in range(10)]),
             "2": organic("https://a.example/3", "https://a.example/10", "https://a.example/11")}
    install(lambda r: httpx.Response(200, json=pages[r.url.params["page"]]))
    get(api, cx="web", q="x")
    body = get(api, cx="web", q="x", start=11).json()
    assert [i["link"] for i in body["items"]] == ["https://a.example/10", "https://a.example/11"]


@pytest.mark.parametrize("num", [1, 3, 4, 5, 10])
def test_paging_a_short_page_never_repeats_or_skips(api, num):
    # Page 1 holds 7 results, so a request that starts mid-page borrows from page 2.
    pages = {"1": organic(*[f"https://a.example/{i}" for i in range(7)]),
             "2": organic(*[f"https://a.example/{i}" for i in range(7, 17)])}
    install(lambda r: httpx.Response(200, json=pages.get(r.url.params["page"], organic())))
    seen = []
    for start in range(1, 31, num):
        seen += [i["link"] for i in get(api, cx="web", q="x", start=start, num=num).json().get("items", [])]
    assert seen == [f"https://a.example/{i}" for i in range(17)]


def test_split_engine_pages_never_repeat(api, monkeypatch):
    # Two site groups make each page hold up to 20 results. Page 1 holds 12.
    monkeypatch.setattr(cse_adapter, "queries", lambda p, rules: ["x site:a.example", "x site:b.example"])
    def upstream(r):
        group, page = r.url.params["search"][-9], int(r.url.params["page"])
        count = 6 if page == 1 else 10 if page == 2 else 0
        return httpx.Response(200, json=organic(*[f"https://{group}.example/{page}-{i}" for i in range(count)]))
    install(upstream)
    seen = []
    for start in range(1, 61, 10):
        seen += [i["link"] for i in get(api, cx="web", q="x", start=start).json().get("items", [])]
    assert len(seen) == len(set(seen)) == 32


def test_a_short_first_page_costs_one_call(api):
    install(lambda r: httpx.Response(200, json=organic(*[f"https://a.example/{i}" for i in range(7)])))
    assert len(get(api, cx="web", q="x").json()["items"]) == 7
    assert len(calls) == 1


def test_identical_requests_in_flight_share_one_call(monkeypatch):
    import asyncio

    async def slow(request):
        calls.append(dict(request.url.params))
        await asyncio.sleep(0.05)
        return httpx.Response(200, json=organic("https://a.example/", url=google_url(calls[-1])))
    cse_adapter.client = httpx.AsyncClient(transport=httpx.MockTransport(slow))

    async def run():
        transport = httpx.ASGITransport(app=cse_adapter.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://adapter") as c:
            params = {"key": KEY, "cx": "web", "q": "same"}
            return await asyncio.gather(*(c.get("/customsearch/v1", params=params) for _ in range(5)))
    responses = asyncio.run(run())
    assert all(r.status_code == 200 for r in responses) and len(calls) == 1


def test_cache_ttl_zero_turns_the_cache_off(api, monkeypatch):
    monkeypatch.setattr(cse_adapter, "CACHE_TTL", 0)
    install(lambda r: httpx.Response(200, json=organic("https://a.example/")))
    get(api, cx="web", q="x")
    get(api, cx="web", q="x")
    assert len(calls) == 2 and not cse_adapter.cache


def summary(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("request ")]


def test_request_summary_logs_outcomes_and_credits(api, caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    replies = iter([
        organic("https://docs.python.org/a", *[f"https://off{i}.example/" for i in range(9)]),
        organic(*[f"https://docs.python.org/{i}" for i in range(8)])])
    install(lambda r: httpx.Response(200, json=next(replies), headers={"spb-cost": "10"}))
    get(api, cx="dev-docs", q="x")
    get(api, cx="dev-docs", q="x")
    first, second = summary(caplog)
    assert "items=8 scrapingbee_calls=2 credits=20 outcomes=off_scope,ok" in first
    assert "items=8 scrapingbee_calls=0 credits=0 outcomes=cached" in second


def test_request_summary_names_silent_failures(api, caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    install(lambda r: httpx.Response(200, json=organic("https://a.example/", zero_results_for_original_query=True),
                                     headers={"spb-cost": "10"}))
    get(api, cx="web", q="no such phrase")
    install(lambda r: httpx.Response(429, headers={"Retry-After": "60"}))
    get(api, cx="web", q="busy")
    no_match, busy = summary(caplog)
    assert "items=0 scrapingbee_calls=1 credits=10 outcomes=no_match" in no_match
    assert "items=0" in busy and "outcomes=http_429" in busy and "credits=0" in busy


def test_unconfirmed_filters_are_retried_then_reported(api, caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    # The response's meta_data.url is missing, so nothing confirms the filters.
    install(lambda r: httpx.Response(200, json=organic("https://a.example/", url=None),
                                     headers={"spb-cost": "10"}))
    res = get(api, cx="web", q="news", dateRestrict="m6")
    assert res.status_code == 503 and len(calls) == 2
    assert res.json()["error"]["message"] == "Upstream results didn't confirm these filters: dateRestrict, safe"
    assert "items=0 scrapingbee_calls=2 credits=20 outcomes=unfiltered,unfiltered" in summary(caplog)[0]
    # The error isn't cached: the next identical request calls ScrapingBee again.
    install(lambda r: httpx.Response(200, json=organic("https://a.example/")))
    assert [i["link"] for i in get(api, cx="web", q="news", dateRestrict="m6").json()["items"]] == [
        "https://a.example/"]


def test_unconfirmed_empty_page_is_not_reported_as_no_match(api):
    # With the filter unconfirmed, a "zero results" flag can't be trusted either.
    install(lambda r: httpx.Response(200, json=organic(url=None, zero_results_for_original_query=True)))
    res = get(api, cx="web", q="news", dateRestrict="m6")
    assert res.status_code == 503 and len(calls) == 2


def test_unconfirmed_filters_recover_on_the_retry(api):
    responses = iter([organic("https://a.example/", url=None), organic("https://a.example/")])
    install(lambda r: httpx.Response(200, json=next(responses)))
    body = get(api, cx="web", q="news", dateRestrict="d7").json()
    assert [i["link"] for i in body["items"]] == ["https://a.example/"] and len(calls) == 2


def test_requests_without_filters_skip_the_check(api):
    # dev-docs has no defaults, so this request carries no filter to confirm.
    install(lambda r: httpx.Response(200, json=organic("https://docs.python.org/3/", url=None)))
    body = get(api, cx="dev-docs", q="asyncio").json()
    assert [i["link"] for i in body["items"]] == ["https://docs.python.org/3/"] and len(calls) == 1


@pytest.mark.parametrize("value", ["high", "medium"])
def test_deprecated_safe_values_turn_safesearch_on(api, value):
    install(lambda r: httpx.Response(200, json=organic("https://docs.python.org/3/")))
    assert get(api, cx="dev-docs", q="test", safe=value).status_code == 200
    assert "safe=1" in calls[0]["extra_params"]


def test_safe_undefined_falls_back_to_the_engine_setting(api):
    install(lambda r: httpx.Response(200, json=organic("https://a.example/1")))
    assert get(api, cx="web", q="test", safe="safeUndefined").status_code == 200
    assert "safe=1" in calls[0]["extra_params"]  # the web engine defaults to active


def test_unknown_safe_value_is_rejected(api):
    install(lambda r: httpx.Response(200, json=organic("https://a.example/1")))
    r = get(api, cx="web", q="test", safe="strict")
    assert r.status_code == 400 and "safe=strict" in r.json()["error"]["message"]
    assert calls == []


def test_query_with_no_room_for_a_site_term_is_rejected(api):
    install(lambda r: httpx.Response(200, json=organic("https://docs.python.org/3/")))
    r = get(api, cx="dev-docs", q=" ".join(["word"] * 32))
    assert r.status_code == 400
    assert calls == []


def test_only_google_redirects_are_fetched(api):
    fetched = []

    def goto(request):
        fetched.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://docs.python.org/3/library/asyncio.html"})
    install(lambda r: httpx.Response(200, json=organic(
        "https://www.google.com/goto?url=abc", "https://evil.example/google.com/goto?url=x")), goto)
    assert get(api, cx="web", q="test").status_code == 200
    assert fetched == ["https://www.google.com/goto?url=abc"]


def test_network_errors_are_logged_as_network_error(api, caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error")

    def down(request):
        raise httpx.ConnectError("connection refused", request=request)
    install(down)
    assert get(api, cx="web", q="test").status_code == 503
    assert summary(caplog)[-1].endswith("outcomes=network_error")


def test_any_wrong_key_gets_a_400(api):
    install(lambda r: httpx.Response(200, json=organic("https://a.example/1")))
    for key in ("wrong", "ключ", ""):
        r = api.get("/customsearch/v1", params={"key": key, "cx": "web", "q": "test"})
        assert r.status_code == 400
    assert calls == []
