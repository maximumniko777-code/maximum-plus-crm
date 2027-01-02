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
# Nearby operating area requested by MAXIMUM+.
# Priority 1: Mykolaiv. Priority 2: adjacent oblasts. Priority 3: Cherkasy.
REGIONS = {
    "mykolaiv": {
        "label": "Mykolaiv Oblast",
        "terms": ("миколаїв", "mykolaiv"),
        "search_city": "Миколаїв",
        "priority": 3,
    },
    "kherson": {
        "label": "Kherson Oblast",
        "terms": ("херсон", "kherson"),
        "search_city": "Херсон",
        "priority": 2,
    },
    "odesa": {
        "label": "Odesa Oblast",
        "terms": ("одес", "odesa", "odessa"),
        "search_city": "Одеса",
        "priority": 2,
    },
    "kirovohrad": {
        "label": "Kirovohrad Oblast",
        "terms": ("кіровоград", "кропивницьк", "kirovohrad", "kropyvnytskyi"),
        "search_city": "Кропивницький",
        "priority": 2,
    },
    "dnipropetrovsk": {
        "label": "Dnipropetrovsk Oblast",
        "terms": ("дніпропетровськ", "дніпро", "dnipropetrovsk", "dnipro"),
        "search_city": "Дніпро",
        "priority": 2,
    },
    "cherkasy": {
        "label": "Cherkasy Oblast",
        "terms": ("черкас", "cherkasy"),
        "search_city": "Черкаси",
        "priority": 1,
    },
}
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
QUERY_TEMPLATES = (
    '"шукаю сантехніка" {city} when:7d',
    '"потрібен сантехнік" {city} when:7d',
    '"порадьте сантехніка" {city} when:7d',
    '"шукаю електрика" {city} when:7d',
    '"потрібен електрик" {city} when:7d',
    '"потрібен майстер" {city} ремонт when:7d',
    '"монтаж бойлера" {city} when:7d',
    '"ремонт ванної" {city} майстер when:7d',
)
SEARCH_QUERIES = tuple(
    template.format(city=region["search_city"])
    for region in REGIONS.values()
    for template in QUERY_TEMPLATES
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
    title_matches = [
        key for key, region in REGIONS.items()
        if any(term in title for term in region["terms"])
    ]
    query_matches = [
        key for key, region in REGIONS.items()
        if _plain_text(region["search_city"]) in query
    ]
    if title_matches:
        matched_region = query_matches[0] if query_matches and query_matches[0] in title_matches else title_matches[0]
        region_basis = "title"
    elif query_matches:
        matched_region = query_matches[0]
        region_basis = "targeted_search_query"
    else:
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
        "region": matched_region,
        "region_label": REGIONS[matched_region]["label"],
        "region_basis": region_basis,
        "priority": REGIONS[matched_region]["priority"],
        "score": 5 + len(categories) + REGIONS[matched_region]["priority"] + (1 if region_basis == "title" else 0),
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
        key=lambda row: (row["priority"], row["score"], row["published_at"]),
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
        "regions": {key: value["label"] for key, value in REGIONS.items()},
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
        print(f'P{row["priority"]} {row["score"]:>2} | {row["region_label"]} | {", ".join(row["categories"])} | {row["title"]} | {row["source_url"]}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
