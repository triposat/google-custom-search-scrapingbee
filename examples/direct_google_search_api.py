import os

import requests

r = requests.get(
    "https://app.scrapingbee.com/api/v1/google",
    headers={"Authorization": f"Bearer {os.environ['SCRAPINGBEE_API_KEY']}"},
    params={"search": "cors preflight site:developer.mozilla.org", "country_code": "us",
            "date_range": "past_year"},  # was q, siteSearch, gl, and dateRestrict=y1
    timeout=150,
)
r.raise_for_status()  # show the API's error instead of printing nothing
for result in r.json().get("organic_results", [])[:3]:
    print(result["url"])
