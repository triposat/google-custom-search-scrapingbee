import os

import requests

res = requests.get(
    "https://app.scrapingbee.com/api/v1/google",
    headers={"Authorization": f"Bearer {os.environ['SCRAPINGBEE_API_KEY']}"},
    params={"search": "cors preflight site:developer.mozilla.org", "country_code": "us",
            "date_range": "past_year"},  # was q, siteSearch, gl, and dateRestrict=y1
    timeout=150,
).json()
for result in res.get("organic_results", [])[:3]:
    print(result["url"])
