"""Call the adapter the way existing Custom Search REST code does.

This runs a full web search for the 403 error message that Custom Search returns
to projects without access, as an exact phrase.
"""
import requests

BASE = "http://127.0.0.1:8000"  # was https://www.googleapis.com

r = requests.get(
    f"{BASE}/customsearch/v1",
    params={"key": "choose-a-long-random-string", "cx": "web",
            "q": '"This project does not have the access to Custom Search JSON API"',
            "num": 5},
    timeout=300,
)
r.raise_for_status()  # show the adapter's 400 or 503 instead of printing nothing
for item in r.json().get("items", []):
    print(item["displayLink"], item["link"])
