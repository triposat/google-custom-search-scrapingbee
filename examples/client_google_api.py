"""Call the adapter through Google's own Python client."""
import httplib2
from googleapiclient.discovery import build

service = build(
    "customsearch", "v1",
    developerKey="choose-a-long-random-string",
    client_options={"api_endpoint": "http://127.0.0.1:8000"},  # new
    http=httplib2.Http(timeout=300),  # new
)
res = service.cse().list(q="connection pooling", cx="dev-docs", num=5).execute()
for item in res.get("items", []):
    print(item["displayLink"], "|", item["title"])
