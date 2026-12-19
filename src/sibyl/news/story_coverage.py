"""Optional, bounded publisher comparisons for the live Reporter."""

import json
import re
from datetime import UTC, datetime

import httpx

from sibyl.news.feeds import FeedSource, canonical_url, plain_text, published_date
from sibyl.news.providers import read_public

API = "https://api.alphai.io/api"
STORY_ID = re.compile(r"[0-9a-f]{16}")
DOMAIN = re.compile(r"(?:[a-z0-9-]+\.)+[a-z]{2,63}")


def _article(row: dict, domain: str) -> dict:
    """Only show a link attributed to the same domain. Never visit it."""
    if not DOMAIN.fullmatch(domain):
        raise ValueError("Invalid publisher")
    source = FeedSource(domain, domain, "", f"https://{domain}")
    url = canonical_url(row["url"], source)
    published = published_date(row["time_published"], datetime.now(UTC))
    title = plain_text(row["title"], 180)
    if not url or not published or not title or len(url) > 1024:
        raise ValueError("Invalid article")
    return {"publisher": domain, "url": url, "published_at": published, "title": title}


class StoryCoverage:
    """One explicit read per tool call. All publication text is untrusted evidence."""

    def __init__(self, key: str, transport: httpx.BaseTransport | None = None):
        self._key = key.strip()
        self.transport = transport

    def _get(self, path: str, **params) -> dict:
        return json.loads(
            read_public(
                API + path,
                params=params,
                headers={"Authorization": f"Bearer {self._key}"},
                transport=self.transport,
            )
        )

    def read(self, asset: str | None = None, story_id: str | None = None) -> dict:
        """List multi-publisher stories for a coin or expand one story with a second call."""
        base = {"source": "AlphAI", "note": "Several domains may repeat the same original report."}
        if not self._key:
            return {**base, "status": "not_configured"}
        if (asset is None) == (story_id is None):
            return {**base, "status": "invalid_request"}
        try:
            if story_id is not None:
                if not STORY_ID.fullmatch(story_id):
                    return {**base, "status": "invalid_request"}
                data = self._get(f"/stories/{story_id}/materials/", page_size=20)
                if data["story_id"] != story_id or not isinstance(data["results"], list):
                    raise ValueError("Unexpected story")
                links = {}
                for row in data["results"]:
                    publisher = row["publisher"].lower().removeprefix("www.")
                    if publisher not in links:
                        links[publisher] = _article(row, publisher)
                    if len(links) == 5:
                        break
                return {
                    **base,
                    "status": "ok" if links else "empty",
                    "story_id": story_id,
                    "articles": list(links.values()),
                    "sample": "Up to five domains from the oldest 20 articles.",
                }

            if asset not in ("BTC", "ETH"):
                return {**base, "status": "invalid_request"}
            data = self._get("/news/", symbol=f"{asset}-USD", collapse="story", page_size=20)
            stories = []
            if not isinstance(data["results"], list):
                raise ValueError("Unexpected story sample")
            for row in data["results"]:
                count = row["sources_count"]
                if type(count) is not int or count < 1 or not STORY_ID.fullmatch(row["story_id"]):
                    raise ValueError("Invalid coverage")
                if count < 2:
                    continue
                original = row["original"]
                stories.append(
                    {
                        **_article(original, original["source_domain"].lower().removeprefix("www.")),
                        "story_id": row["story_id"],
                        "publisher_domains": count,
                    }
                )
                if len(stories) == 3:
                    break
            return {
                **base,
                "status": "ok" if stories else "empty",
                "asset": asset,
                "stories": stories,
                "sample": "Up to three multi-publisher stories from the latest 20 results.",
            }
        except httpx.HTTPStatusError as exc:
            status = "rate_limited" if exc.response.status_code == 429 else "unavailable"
            return {**base, "status": status}
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            return {**base, "status": "unavailable"}
