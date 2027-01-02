#!/usr/bin/env python3
"""Read-only, privacy-minimised public demand signals for MAXIMUM+.

Uses Google News' public RSS search endpoint for recent, explicitly worded
service-intent queries. It stores only public result metadata, never extracts
phone numbers/emails, never contacts authors, and never writes to CRM.
Every result requires manager verification before any response.
"""
from __future__ import annotations

import argparse
import hashlib
import email.utils
import json
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RSS_ROOT = "https://news.google.com/rss/search"
USER_AGENT = "MAXIMUM-Plus-Client-Hunter/0.2 (public RSS, read-only)"
REGION_TERMS = ("миколаїв", "mykolaiv")
INTENT_TERMS = (
    "шукаю", "шукаємо", "потрібен", "потрібна", "потрібні",
    "порадьте", "хто може", "підкажіть майстра", "порадьте майстра",
    "потрібно встановити", "хто встановить", "замовити монтаж", "потрібна допомога",
    "need a", "looking for", "recommend a",
)
CATEGORY_TERMS = {
    "plumbing_heating": ("сантех", "сантехнік", "бойлер", "котел", "опал", "радіатор", "водонагр"),
    "electrical": ("електрик", "електрика", "електромонтаж", "освітлення", "проводка"),
    "appliances_home": ("побутова техніка", "холодильник", "пральна машина", "кондиціонер"),
    "bathroom_renovation": ("ванн", "душов", "плитк", "ремонт санвуз"),
    "installation_delivery": ("монтаж", "встановлення", "майстер", "ремонт", "доставка"),
}
SEARCH_QUERIES = (
    '"шукаю сантехніка" Миколаїв when:7d',
    '"потрібен сантехнік" Миколаїв when:7d',
    '"порадьте сантехніка" Миколаїв when:7d',
    '"шукаю електрика" Миколаїв when:7d',
    '"потрібен електрик" Миколаїв when:7d',
    '"потрібен майстер" Миколаїв ремонт when:7d',
    '"монтаж бойлера" Миколаїв when:7d',
    '"ремонт ванної" Миколаїв майстер when:7d',
    '"встановлення котла" Миколаїв майстер when:7d',
    '"шукаю майстра" Миколаїв сантехніка електрика when:7d',
)


def _plain_text(value: str) -> str:
    value = re.sub(r"<[^>]+>", " ", value or "")
    return re.sub(r"\s+", " ", value).strip().casefold()


def parse_rss(xml_text: str, query: str) -> list[dict[str, str]]:
    root = ET.fromstring(xml_text)
    rows: list[dict[str, str]] = []
    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        published = (item.findtext("pubDate") or "").strip()
        source_el = item.find("source")
        publisher = (source_el.text or "").strip() if source_el is not None else ""
        if title and link:
            rows.append({
                "title": title,
                "url": link,
                "published_at": published,
                "publisher": publisher,
                "query": query,
            })
    return rows


def score_signal(item: dict[str, str]) -> dict[str, Any] | None:
    title = _plain_text(item.get("title", ""))
    if not any(term in title for term in INTENT_TERMS):
        return None
    query = _plain_text(item.get("query", ""))
    title_region_match = any(term in title for term in REGION_TERMS)
    query_region_match = any(term in query for term in REGION_TERMS)
    if not (title_region_match or query_region_match):
        return None
    published_at = item.get("published_at", "")
    if published_at:
        try:
            published = email.utils.parsedate_to_datetime(published_at)
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            age_seconds = (datetime.now(timezone.utc) - published.astimezone(timezone.utc)).total_seconds()
            if age_seconds < -3600 or age_seconds > 8 * 24 * 60 * 60:
                return None
        except (TypeError, ValueError, OverflowError):
            return None

    categories = [
        category for category, terms in CATEGORY_TERMS.items()
        if any(term in title for term in terms)
    ]
    if not categories:
        return None

    url = item.get("url", "").strip()
    if not url.startswith(("https://", "http://")):
        return None
    source_id = hashlib.sha256(url.encode("utf-8")).hexdigest()[:20]
    return {
        "source": "google_news_rss",
        "source_id": source_id,
        "source_url": url,
        "title": item.get("title", ""),
        "publisher": item.get("publisher", ""),
        "published_at": item.get("published_at", ""),
        "query": item.get("query", ""),
        "categories": categories,
        "region": "Mykolaiv",
        "region_basis": "title" if title_region_match else "targeted_search_query",
        "score": 5 + len(categories) + (1 if title_region_match else 0),
        "signal_type": "public_service_intent_unverified",
        "review_status": "needs_human_review",
        "contact_data_collected": False,
    }


def fetch_feed(query: str, timeout: int = 20) -> str:
    params = urllib.parse.urlencode({
        "q": query,
        "hl": "uk",
        "gl": "UA",
        "ceid": "UA:uk",
    })
    request = urllib.request.Request(
        f"{RSS_ROOT}?{params}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/xml"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError(f"Google News RSS returned HTTP {response.status}")
        return response.read().decode("utf-8")


def discover(
    queries: tuple[str, ...] = SEARCH_QUERIES,
    pause_seconds: float = 0.25,
) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for query in queries:
        rows = parse_rss(fetch_feed(query), query)
        for item in rows:
            signal = score_signal(item)
            if signal:
                found[signal["source_id"]] = signal
        if pause_seconds:
            time.sleep(pause_seconds)
    return sorted(
        found.values(),
        key=lambda row: (row["score"], row["published_at"]),
        reverse=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="client-hunter-public-signals.json")
    args = parser.parse_args()
    rows = discover()
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "Google News public RSS search",
        "region": "Mykolaiv",
        "count": len(rows),
        "notice": (
            "Signals are unverified public search results, not confirmed leads. "
            "A manager must open the source, verify recency and context, and use "
            "only a platform-permitted public reply. Do not collect contact data "
            "or send unsolicited private messages."
        ),
        "results": rows,
    }
    Path(args.output).write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Found {len(rows)} unverified public demand signals; output={args.output}")
    for row in rows[:20]:
        print(f'{row["score"]:>2} | {", ".join(row["categories"])} | {row["title"]} | {row["source_url"]}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
