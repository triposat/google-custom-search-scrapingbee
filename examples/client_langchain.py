"""Keep LangChain's GoogleSearchAPIWrapper and point it at the adapter.

python -m pip install langchain-google-community

The wrapper's validator builds a new customsearch.googleapis.com client every
time you create it, and it replaces a search_engine passed to the constructor.
Assign the adapter client after construction instead.
"""
import httplib2
from googleapiclient.discovery import build
from langchain_google_community import GoogleSearchAPIWrapper

search = GoogleSearchAPIWrapper(google_api_key="choose-a-long-random-string",
                                google_cse_id="dev-docs", siterestrict=True)
search.search_engine = build(  # replaces the googleapis.com client
    "customsearch", "v1",
    developerKey="choose-a-long-random-string",
    client_options={"api_endpoint": "http://127.0.0.1:8000"},
    http=httplib2.Http(timeout=300),
)
for result in search.results("asyncio timeout", num_results=3):
    print(result["link"])
