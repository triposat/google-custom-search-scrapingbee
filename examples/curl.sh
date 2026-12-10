#!/usr/bin/env bash
# Send one Custom Search request to a locally running adapter.
curl "http://127.0.0.1:8000/customsearch/v1?key=choose-a-long-random-string&cx=dev-docs&q=cors%20preflight&num=3"
