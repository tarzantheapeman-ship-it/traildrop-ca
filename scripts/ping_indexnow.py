#!/usr/bin/env python3
"""
Notify IndexNow-participating search engines (Bing, DuckDuckGo, Yahoo, Yandex,
Naver, Seznam, Yep) whenever traildrop.ca pages are updated.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

HOST = "traildrop.ca"
KEY = "2e5eefac6831289aaf4091c5e87bbbff"
KEY_LOCATION = f"https://{HOST}/{KEY}.txt"
URLS = [
    f"https://{HOST}/",
    f"https://{HOST}/privacy",
]
ENDPOINT = "https://api.indexnow.org/indexnow"


def main() -> int:
    payload = json.dumps({
        "host": HOST,
        "key": KEY,
        "keyLocation": KEY_LOCATION,
        "urlList": URLS,
    }).encode("utf-8")

    req = urllib.request.Request(
        ENDPOINT,
        data=payload,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "TrailDropCA/1.0 (+https://traildrop.ca)",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read().decode("utf-8", "ignore").strip()
            print(f"[ok] IndexNow {ENDPOINT} -> HTTP {resp.status} {body}".strip())
            return 0
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "ignore").strip()
        print(f"[warn] IndexNow HTTP {exc.code}: {body}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"[warn] IndexNow failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
