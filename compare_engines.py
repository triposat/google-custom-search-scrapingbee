"""Compare two Custom Search endpoints on your own queries before the cutover.

Both sides speak the Custom Search protocol, so point OLD at Google and NEW at
the adapter. Run it while your Custom Search key still works.

    python compare_engines.py queries.txt
"""
import os
import sys
from urllib.parse import urlparse

import requests

OLD = {"base": os.environ.get("OLD_BASE", "https://www.googleapis.com"),
       "key": os.environ["OLD_KEY"], "cx": os.environ["OLD_CX"]}
NEW = {"base": os.environ.get("NEW_BASE", "http://127.0.0.1:8000"),
       "key": os.environ["NEW_KEY"], "cx": os.environ.get("NEW_CX", os.environ["OLD_CX"])}


def top10(side: dict, q: str) -> list[str]:
    r = requests.get(f"{side['base']}/customsearch/v1",
                     params={"key": side["key"], "cx": side["cx"], "q": q, "num": 10},
                     timeout=300)
    r.raise_for_status()
    links = [i["link"] for i in r.json().get("items", [])]
    # Compare host and path, so tracking parameters don't count as differences.
    return [(urlparse(u).hostname or "") + urlparse(u).path.rstrip("/") for u in links]


def main(path: str) -> None:
    with open(path, encoding="utf-8") as f:
        queries = [line.strip() for line in f if line.strip()]
    shared = same_first = 0
    for q in queries:
        old, new = top10(OLD, q), top10(NEW, q)
        overlap = len(set(old) & set(new))
        first = bool(old and new and old[0] == new[0])
        shared += overlap
        same_first += first
        print(f"{overlap:>2}/10 shared  first {'same' if first else 'diff'}  {q}")
    print(f"\n{len(queries)} queries: {shared} of {10 * len(queries)} top-10 results shared, "
          f"first result the same in {same_first}")


if __name__ == "__main__":
    main(sys.argv[1])
