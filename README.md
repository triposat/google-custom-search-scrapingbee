# Google Custom Search API Alternative

This is a working Google Custom Search API alternative built on [ScrapingBee's Google Search API](https://www.scrapingbee.com/features/google/). It answers on the same `/customsearch/v1` path, accepts most Custom Search parameters, and returns Custom Search-shaped JSON. Code that called the Custom Search JSON API changes its base URL and key, and keeps most of the rest.

## Why the old endpoint stops working

Google's [Custom Search JSON API overview](https://developers.google.com/custom-search/v1/overview) says the API is closed to new customers. Existing customers have until January 1, 2027 to move to an alternative. A project without access gets a 403 error with the message "This project does not have the access to Custom Search JSON API".

Google recommends Vertex AI Search for up to 50 domains, and a contact form for full web search. This adapter serves both full web and site-restricted search from ScrapingBee's Google Search API.

## What the adapter does

- Serves `/customsearch/v1` and `/customsearch/v1/siterestrict`, the two `cse` methods in the Custom Search API's Discovery document.
- Keeps each engine's control panel setup in `ENGINES`: **Sites to search** and **Sites to exclude** as URL patterns, plus settings such as SafeSearch as `defaults`. An engine without sites runs a full web search.
- Matches URL patterns by the rules on Google's [help page](https://support.google.com/programmable-search/answer/12397162). The tests check every cell of its pattern table.
- Splits long site lists so each query's `site:` terms stay within Google's 32-term limit. In live checks, Google ignored every term after the 32nd without an error, so the last sites of a long `site:` group never appeared. Excluded sites go at the end of the query, and the adapter filters them from results even when Google drops them. In Chinese, Japanese, Thai, and other scripts written without spaces, the adapter counts each character as a term, because Google still counts terms there. A query too long to leave room for 1 `site:` term gets a 400.
- Translates Custom Search parameters into a ScrapingBee request: `start`, `num`, `gl`, `hl`, `dateRestrict`, `safe`, `filter`, `siteSearch`, `siteSearchFilter`, `exactTerms`, `excludeTerms`, `orTerms`, `hq`, `fileType`, `lowRange`, and `highRange`.
- Treats the deprecated `safe=high` and `safe=medium` as `active`, and `safe=safeUndefined` as the engine's setting. Other `safe` values get a 400.
- Filters every result against the engine's patterns, paths and excluded sites included, because `site:` in the query doesn't always restrict results. On an engine with **Sites to search**, a page with fewer than half of its results in scope is retried once.
- Resolves Google `/goto` redirect URLs to destination URLs with a direct request to `www.google.com`, and drops links that are still Google redirect URLs.
- Returns a Custom Search-style 400 for the rest of the Discovery document's parameters, such as `lr`, `cr`, `snippetLength`, and image filters.
- Confirms `dateRestrict`, `safe`, and `filter` in each response's `meta_data.url`. A response that doesn't confirm one is retried once, and then the adapter returns a 503 that names the filter.
- Returns no items when Google matched nothing and showed results for a broader query. ScrapingBee's response flags that case with `meta_data.zero_results_for_original_query`, and the summary log records it as `no_match`.
- Waits up to 60 seconds for a free concurrent request slot after a 429, honoring ScrapingBee's `Retry-After` header. Google's Python client doesn't retry a 429 unless the caller passes `num_retries`.
- Rejects `sort`, because Google ranks web results by relevance. Use `dateRestrict` for recent results.
- Keeps each query's pages for `CACHE_TTL` seconds (default 3600, `0` disables it). Later pages drop links an earlier page returned, a repeated query costs no ScrapingBee call, and identical requests in flight share one call. With `0`, none of these apply.
- Escapes `htmlTitle` and `htmlSnippet`, and omits `items` when nothing matched.

## Run it locally

You need Python 3.11 or later and a [ScrapingBee API key](https://dashboard.scrapingbee.com/account/register). Clone the repository:

```bash
git clone https://github.com/triposat/google-custom-search-scrapingbee.git
cd google-custom-search-scrapingbee
```

Then edit `ENGINES` in `cse_adapter.py`. Use your real `cx` IDs (the search engine ID your code sends as `cx`) as keys, and copy **Sites to search** and **Sites to exclude** exactly as the [Programmable Search Engine control panel](https://programmablesearchengine.google.com/controlpanel/all) lists them. The control panel's **Overview** page also shows SafeSearch, region, and language. Your clients never sent those, so put the ones you need in `defaults`, using `"safe": "active"` for SafeSearch, `"gl": "de"` for a region, and `"hl": "de"` for a language. Don't use `cr` or `lr`, because the adapter rejects them and every request would get a 400.

Start the server on macOS or Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export SCRAPINGBEE_API_KEY="YOUR_SCRAPINGBEE_API_KEY"
export ADAPTER_KEY="choose-a-long-random-string"
python -m uvicorn cse_adapter:app --port 8000 --no-access-log
```

On Windows PowerShell:

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
$env:SCRAPINGBEE_API_KEY = "YOUR_SCRAPINGBEE_API_KEY"
$env:ADAPTER_KEY = "choose-a-long-random-string"
python -m uvicorn cse_adapter:app --port 8000 --no-access-log
```

If PowerShell's execution policy blocks `Activate.ps1`, run `Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser` once.

`choose-a-long-random-string` is the sample key the examples send. Before other machines can reach the adapter, set `ADAPTER_KEY` to your own long random value. The server keeps this terminal busy, so run the next commands in a second terminal, in the same folder, after you activate the virtual environment again.

## Run it with Docker

Edit `ENGINES` before you build, because the image copies `cse_adapter.py`. Copy `.env.example` to `.env`, set `SCRAPINGBEE_API_KEY`, and set `ADAPTER_KEY` to your own long random value, such as the output of `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` (`py -c` on Windows). Then build and run:

```bash
docker build -t cse-adapter .
docker run --rm -p 127.0.0.1:8000:8000 --env-file .env cse-adapter
```

The `127.0.0.1` port mapping keeps the adapter reachable only from this machine.

## Point your client at it

`ADAPTER_URL` below means your adapter's address, such as `http://127.0.0.1:8000`.

| Client | Change |
|---|---|
| Direct REST calls | Base URL `https://www.googleapis.com` or `https://customsearch.googleapis.com` becomes your adapter URL. Send `ADAPTER_KEY` as `key`. |
| Google's Python client | Add `client_options={"api_endpoint": ADAPTER_URL}` and `http=httplib2.Http(timeout=300)` to `build()`. |
| Google's Node.js client | Pass `rootUrl: ADAPTER_URL` to `customsearch()`. A string `auth` is sent as `key`. |
| LangChain `GoogleSearchAPIWrapper` | Assign `search.search_engine = build(...)` after construction. Its validator replaces a `search_engine` passed to the constructor. |
| curl | Replace the host, set `key` to your `ADAPTER_KEY`, and set `cx` to one of your `ENGINES` IDs. See [examples/curl.sh](examples/curl.sh). In PowerShell, type `curl.exe`. |

Working examples are in [examples/](examples/). They send the sample key `choose-a-long-random-string` and the sample engines `web` and `dev-docs`, so replace those with your own values. The Python examples need `python -m pip install -r requirements-dev.txt`, and each file names any other package it needs. With one or two call sites that you own, [examples/direct_google_search_api.py](examples/direct_google_search_api.py) shows the same parameters sent straight to the Google Search API, without the adapter.

## Find every caller first

Google's client libraries call `customsearch.googleapis.com`, and Google's REST guide uses `www.googleapis.com`. Both hosts answer Custom Search requests. Run this [ripgrep](https://github.com/BurntSushi/ripgrep#installation) search from the root of each repository:

```bash
rg -n --hidden -g '!.git' -g '!node_modules' \
  -e 'customsearch/v1' -e 'customsearch\.googleapis\.com' \
  -e 'customsearch\W{1,2},' -e 'customsearch(\(|_v1)' \
  -e 'Customsearch' -e 'CustomSearchAPI' -e '@googleapis/customsearch' \
  -e 'GoogleSearchAPIWrapper' -e 'GOOGLE_CSE_ID' .
```

In PowerShell, end each line with a backtick (`` ` ``) instead of `\`.

To find callers outside your repositories, open Metrics Explorer in Cloud Monitoring and select `serviceruntime.googleapis.com/api/request_count` on the Consumed API resource type. Filter `service` to `customsearch.googleapis.com` and sum by `credential_id` to see each credential that still calls the API.

## Compare before the cutover

`compare_engines.py` sends the same queries to two Custom Search endpoints and reports how many top-10 results they share. Run it while your Custom Search key still works. First, create `queries.txt` with one query per line, such as real queries from your logs. [examples/queries.txt](examples/queries.txt) is a sample with 12 developer queries. Then run:

```bash
python -m pip install -r requirements-dev.txt
export OLD_KEY="YOUR_GOOGLE_API_KEY" OLD_CX="YOUR_CX"
export NEW_KEY="YOUR_ADAPTER_KEY"
python compare_engines.py queries.txt
```

In PowerShell, set each variable with `$env:NAME = "value"`. Expect some differences, because Custom Search results don't always match Google.com results.

## Credit cost

Each search is one [Google Search API](https://www.scrapingbee.com/documentation/google-api/) call per site group. Longer queries leave less room for `site:` terms, so an engine's sites split into more groups and more calls. Light requests are the default, and the documentation lists the credits for each request option. A repeated query makes no call while it is cached. The server log prints the `spb-cost` and `spb-request-id` headers of every call. Quote the request ID to ScrapingBee support when a result needs tracing. Each client request that passes validation also gets one summary line, `request cx=… items=… scrapingbee_calls=… credits=… outcomes=…`. The outcomes are `ok`, `off_scope`, `no_match`, `empty`, `unfiltered`, `http_<code>`, `network_error`, or `cached`. Watch `off_scope`, `no_match`, `empty`, and `unfiltered`, because they all come from ScrapingBee responses with status 200. Choose the plan on the [pricing page](https://www.scrapingbee.com/pricing/) from the logged credits divided by client requests.

Each plan includes a fixed number of concurrent requests, listed on the pricing page. A request over the limit gets an unbilled 429 with a `Retry-After` header. The adapter waits up to 60 seconds for a free slot, so size batch workers to the plan's limit divided by the site groups per search.

## Tests

The tests mock the ScrapingBee API and Google's redirects, so they run offline and spend no credits:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

The 84 tests cover the response format, parameter translation, `safe` values, rejected parameters, Google's URL pattern table, path patterns and excluded sites, the 32-term split with Japanese term counting, queries too long for a `site:` term, engine defaults, paging without repeated or skipped results, the query cache, the per-request summary log, `/goto` resolution, retries with `Retry-After`, error mapping, the no-match flag, filter confirmation, and the `siterestrict` path.

## Scope

- `totalResults` counts the returned items, so a pagination loop that uses `totalResults` stops after the first page. Loop on `queries.nextPage`.
- Items have no `pagemap`, and fields such as `spelling`, `formattedTotalResults`, and `searchTime` are missing.
- A Google search results page has about 10 organic results, often fewer, so `num=10` can return fewer items.
- Send image searches directly to ScrapingBee's `search_type=images`, which returns image results in its own format.
- The cache lives in each process. With several workers or replicas, each keeps its own cache, so a later page can repeat a result and a repeated query can cost credits again.

For production, run the adapter behind HTTPS. The commands above and the Dockerfile disable Uvicorn's access log, because the adapter key travels in the query string. Configure your proxy to redact the `key` parameter from its logs.

## License

MIT
