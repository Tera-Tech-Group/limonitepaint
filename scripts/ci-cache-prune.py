#!/usr/bin/env python3
"""Keep the newest Actions cache whose key contains each CONTENT_KEYS token.

Older caches that match a token are deleted. Caches that match none are left
alone, so this cannot sweep an unrelated entry. A failed delete is reported
and does not stop the rest. Needs GH_TOKEN and GITHUB_REPOSITORY.
"""

import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"


def request(method, path):
    token = os.environ["GH_TOKEN"]
    req = urllib.request.Request(
        API + path,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            body = response.read()
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")
        raise RuntimeError(f"{method} {path} failed ({error.code}): {detail}") from error
    return json.loads(body) if body else {}


def caches(repo):
    found = []
    page = 1
    while True:
        payload = request("GET", f"/repos/{repo}/actions/caches?per_page=100&page={page}")
        batch = payload.get("actions_caches", [])
        found.extend(batch)
        if len(batch) < 100:
            return found
        page += 1


def main():
    tokens = os.environ.get("CONTENT_KEYS", "").split()
    if not tokens:
        print("CONTENT_KEYS is empty; nothing to prune")
        return 0
    repo = os.environ["GITHUB_REPOSITORY"]
    grouped = {token: [] for token in tokens}
    for entry in caches(repo):
        key = entry.get("key") or ""
        for token in tokens:
            if token in key:
                grouped[token].append(entry)
                break
    deleted = 0
    for token, entries in grouped.items():
        entries.sort(key=lambda entry: entry.get("created_at") or "", reverse=True)
        if len(entries) < 2:
            print(f"{token}: {len(entries)} cache, nothing to delete")
            continue
        keep = entries[0]
        print(f"{token}: keep {keep.get('key')} ({keep.get('created_at')})")
        for entry in entries[1:]:
            cache_id = entry.get("id")
            print(f"{token}: delete {entry.get('key')} id={cache_id}")
            try:
                request("DELETE", f"/repos/{repo}/actions/caches/{cache_id}")
                deleted += 1
            except RuntimeError as error:
                print(f"warning: {error}", file=sys.stderr)
    print(f"deleted {deleted} cache(s)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        print(f"cache prune failed: {error}", file=sys.stderr)
        sys.exit(1)
