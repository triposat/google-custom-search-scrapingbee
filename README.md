# Google Custom Search API Alternative

This is a working Google Custom Search API alternative built on [ScrapingBee's Google Search API](https://www.scrapingbee.com/features/google/). It answers on the same `/customsearch/v1` path, accepts Custom Search parameters, and returns Custom Search-shaped JSON. Code that called the Custom Search JSON API changes its base URL and key, and keeps most of the rest.

## Why the old endpoint stops working

Google's [Custom Search JSON API overview](https://developers.google.com/custom-search/v1/overview) says the API is closed to new customers. Existing customers have until January 1, 2027 to move to an alternative. A project without access gets this error:

```json
{
  "error": {
    "code": 403,
    "message": "This project does not have the access to Custom Search JSON API.",
    "status": "PERMISSION_DENIED"
  }
}
```

Google recommends Vertex AI Search for up to 50 domains, and a contact form for full web search. This adapter provides full web search with ScrapingBee's Google Search API.

## What the adapter does

- Serves `/customsearch/v1` and `/customsearch/v1/siterestrict`, the two `cse` methods in the Custom Search API's Discovery document.
- Keeps each engine's control panel setup in `ENGINES`: **Sites to search** and **Sites to exclude** as URL patterns, plus settings such as SafeSearch as `defaults`. An engine without sites runs a full web search.
- Matches URL patterns by the rules on Google's [help page](https://support.google.com/programmable-search/answer/12397162). The tests check every cell of its pattern table.
- Splits long site lists so each query stays within 32 terms. In tests, Google ignored every term after the 32nd without an error, so the last sites of a long `site:` group never appeared. In Chinese, Japanese, Thai, and other scripts written without spaces, the adapter counts each character as a term, because Google still counts terms there.
- Translates Custom Search parameters into a ScrapingBee request: `start`, `num`, `gl`, `hl`, `dateRestrict`, `safe`, `filter`, `siteSearch`, `exactTerms`, `excludeTerms`, `orTerms`, `fileType`, `lowRange`, and `highRange`.
- Filters every result against the engine's patterns, paths and excluded sites included, because `site:` in the query doesn't always restrict results. A page with fewer than half of its results in scope is retried once.
- Resolves Google `/goto` redirect URLs to destination URLs, and drops links that are still Google redirect URLs.
- Returns a Custom Search-style 400 for the rest of the Discovery document's parameters, such as `lr`, `cr`, `snippetLength`, and image filters.
- Confirms `dateRestrict`, `safe`, and `filter` in each response's `meta_data.url`. A response that doesn't confirm one is retried once, and then the adapter returns a 503 that names the filter.
- Returns no items when Google matched nothing and showed results for a broader query. The response flags that case with `meta_data.zero_results_for_original_query`.
- Waits up to 60 seconds for a free concurrent request slot after a 429, honoring ScrapingBee's `Retry-After` header. Google's Python client doesn't retry a 429 unless the caller passes `num_retries`.
- Rejects `sort`, because Google ranks web results by relevance. Use `dateRestrict` for recent results.
- Keeps each query's pages for `CACHE_TTL` seconds (default 3600, `0` disables it). Later pages drop links an earlier page returned, a repeated query costs no ScrapingBee call, and identical requests in flight share one call. With `0`, none of these apply.
- Escapes `htmlTitle` and `htmlSnippet`, and omits `items` when nothing matched.

## Run it locally

You need Python 3.11 or later and a [ScrapingBee API key](https://dashboard.scrapingbee.com/account/register). New accounts include free API credits for testing, with no credit card required.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export SCRAPINGBEE_API_KEY="YOUR_SCRAPINGBEE_API_KEY"
export ADAPTER_KEY="choose-a-long-random-string"
python -m uvicorn cse_adapter:app --port 8000
```

Edit `ENGINES` in `cse_adapter.py` first. Use your real `cx` IDs as keys, and copy **Sites to search** and **Sites to exclude** exactly as the control panel lists them. The control panel's Overview page also shows SafeSearch, region, and language. Your clients never sent those, so put the ones you need in `defaults`.

## Run it with Docker

```bash
docker build -t cse-adapter .
docker run --rm -p 8000:8000 --env-file .env cse-adapter
```

Copy `.env.example` to `.env` and fill in both values before you run the container.

## Point your client at it

| Client | Change |
|---|---|
| Direct REST calls | Base URL `https://www.googleapis.com` or `https://customsearch.googleapis.com` becomes your adapter URL. Send `ADAPTER_KEY` as `key`. |
| Google's Python client | Add `client_options={"api_endpoint": ADAPTER_URL}` and `http=httplib2.Http(timeout=300)` to `build()`. |
| Google's Node.js client | Pass `rootUrl: ADAPTER_URL` to `customsearch()`. A string `auth` is sent as `key`. |
| LangChain `GoogleSearchAPIWrapper` | Assign `search.search_engine = build(...)` after construction. Its validator replaces a `search_engine` passed to the constructor. |
| curl | Replace the host. See [examples/curl.sh](examples/curl.sh). |

Working examples are in [examples/](examples/). With one or two call sites that you own, [examples/direct_google_search_api.py](examples/direct_google_search_api.py) shows the same parameters sent straight to the Google Search API, without the adapter.

## Find every caller first

Google's client libraries call `customsearch.googleapis.com`, and Google's REST guide uses `www.googleapis.com`. Both hosts answer Custom Search requests. Run this from the root of each repository:

```bash
rg -n --hidden -g '!.git' -g '!node_modules' \
  -e 'customsearch/v1' -e 'customsearch\.googleapis\.com' \
  -e 'customsearch\W{1,2},' -e 'customsearch(\(|_v1)' \
  -e 'Customsearch' -e 'CustomSearchAPI' -e '@googleapis/customsearch' \
  -e 'GoogleSearchAPIWrapper' -e 'GOOGLE_CSE_ID' .
```

To find callers outside your repositories, open Metrics Explorer in Cloud Monitoring and select `serviceruntime.googleapis.com/api/request_count` on the Consumed API resource type. Filter `service` to `customsearch.googleapis.com` and sum by `credential_id` to see each credential that still calls the API.

## Compare before the cutover

`compare_engines.py` sends the same queries to two Custom Search endpoints and reports how many top-10 results they share. Run it while your Custom Search key still works:

```bash
export OLD_KEY="YOUR_GOOGLE_API_KEY" OLD_CX="YOUR_CX"
export NEW_KEY="choose-a-long-random-string"
python compare_engines.py queries.txt
```

`queries.txt` contains one query per line. Expect differences: on 12 developer queries against a new 3-site engine, the first result matched in 10, and the top 10 lists shared 67 of 120 results.

## Credit cost

Each search is one [Google Search API](https://www.scrapingbee.com/documentation/google-api/) call per site group. Light requests are the default, and the documentation lists the credits for each request option. A repeated query makes no call while it is cached. The server log prints the `spb-cost` and `spb-request-id` headers of every call. Quote the request ID to ScrapingBee support when a result needs tracing. Each client request that passes validation also gets one summary line, `request cx=… items=… scrapingbee_calls=… credits=… outcomes=…`. The outcomes are `ok`, `off_scope`, `no_match`, `empty`, `unfiltered`, `http_<code>`, or `cached`. Watch `off_scope`, `no_match`, `empty`, and `unfiltered`, because they all come from responses with status 200. Choose the plan based on the logged credits divided by client requests, and pick it on the [pricing page](https://www.scrapingbee.com/pricing/).

Each plan includes a fixed number of concurrent requests, listed on the pricing page. A request over the limit gets an unbilled 429 with a `Retry-After` header. The adapter waits up to 60 seconds for a free slot, so size batch workers to the plan's limit divided by the site groups per search.

## Tests

The tests mock the ScrapingBee API and Google's redirects, so they run offline and spend no credits:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

The 76 tests cover the response format, parameter translation, rejected parameters, Google's URL pattern table, path patterns and excluded sites, the 32-term split with Japanese term counting, engine defaults, paging without repeated or skipped results, the query cache, the per-request summary log, `/goto` resolution, retries with `Retry-After`, error mapping, the no-match flag, filter confirmation, and the `siterestrict` path.

## Scope

- `totalResults` counts the returned items, so a loop that counts pages from `totalResults` stops after the first page. Loop on `queries.nextPage`.
- Items have no `pagemap`, and fields such as `spelling`, `formattedTotalResults`, and `searchTime` are missing.
- A Google search results page has about 10 organic results, often fewer, so `num=10` can return fewer items.
- Send image searches directly to ScrapingBee's `search_type=images`, which returns image results in its own format.

For production, run the adapter behind HTTPS. The Dockerfile disables Uvicorn's access log, because the adapter key travels in the query string. Configure your proxy to redact the `key` parameter from its logs.

## License

MIT
