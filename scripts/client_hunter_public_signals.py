#!/usr/bin/env python3
"""Read-only public demand signals for MAXIMUM+; no personal contact extraction."""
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
USER_AGENT = "MAXIMUM-Plus-Client-Hunter/0.3 (public RSS, read-only)"

# Search across the six requested operating oblasts and their major service towns.
REGIONS = {
    "mykolaiv": {
        "label": "Mykolaiv Oblast",
        "terms": ("миколаїв", "миколаев", "mykolaiv", "voznesensk", "первомайськ", "южноукраїнськ", "очаків"),
        "cities": ("Миколаїв", "Вознесенськ", "Первомайськ", "Южноукраїнськ", "Очаків"),
        "priority": 1,
    },
    "kherson": {
        "label": "Kherson Oblast",
        "terms": ("херсон", "kherson", "берислав", "скadовськ", "генічеськ", "нова каховка"),
        "cities": ("Херсон", "Берислав", "Нова Каховка", "Генічеськ"),
        "priority": 2,
    },
    "odesa": {
        "label": "Odesa Oblast",
        "terms": ("одес", "odesa", "odessa", "чорноморськ", "ізмаїл", "подільськ", "білгород-дністров"),
        "cities": ("Одеса", "Чорноморськ", "Ізмаїл", "Подільськ", "Білгород-Дністровський"),
        "priority": 2,
    },
    "kirovohrad": {
        "label": "Kirovohrad Oblast",
        "terms": ("кіровоград", "кропивницьк", "kirovohrad", "kropyvnytskyi", "олександрія", "світловодськ"),
        "cities": ("Кропивницький", "Олександрія", "Світловодськ"),
        "priority": 2,
    },
    "dnipropetrovsk": {
        "label": "Dnipropetrovsk Oblast",
        "terms": ("дніпропетровськ", "дніпро", "dnipropetrovsk", "dnipro", "кам'янське", "кривий ріг", "павлоград", "нікополь"),
        "cities": ("Дніпро", "Кам'янське", "Кривий Ріг", "Павлоград", "Нікополь"),
        "priority": 2,
    },
    "cherkasy": {
        "label": "Cherkasy Oblast",
        "terms": ("черкас", "cherkasy", "uman", "уман", "сміла", "золотоноша", "канів"),
        "cities": ("Черкаси", "Умань", "Сміла", "Золотоноша", "Канів"),
        "priority": 3,
    },
}

INTENT_TERMS = (
    "шукаю", "шукаємо", "потрібен", "потрібна", "потрібні", "потрібно",
    "порадьте", "хто може", "підкажіть майстра", "порадьте майстра",
    "хто встановить", "замовити монтаж", "потрібна допомога",
    "ищу", "нужен", "нужна", "посоветуйте", "кто может",
    "looking for", "need a", "recommend a",
)
CATEGORY_TERMS = {
    "plumbing_heating": (
        "сантех", "сантехнік", "сантехник", "бойлер", "котел", "опал",
        "радіатор", "водонагр", "заміна труб", "труби", "насос",
    ),
    "electrical": ("електрик", "электрик", "електрика", "електромонтаж", "освітлення", "проводка", "проводки"),
    "appliances_home": ("побутова техніка", "холодильник", "пральна машина", "кондиціонер", "стиральная машина"),
    "bathroom_renovation": ("ванн", "душов", "плитк", "ремонт санвуз", "ремонт ванной"),
    "installation_delivery": ("монтаж", "встановлення", "установка", "майстер", "мастер", "ремонт", "доставка"),
}
QUERY_TEMPLATES = (
    '"шукаю сантехніка" {cities} when:8d',
    '"потрібен сантехнік" {cities} when:8d',
    '"порадьте сантехніка" {cities} when:8d',
    '"ищу сантехника" {cities} when:8d',
    '"потрібен електрик" {cities} when:8d',
    '"шукаю електрика" {cities} when:8d',
    '"потрібен майстер" ремонт {cities} when:8d',
    '"монтаж бойлера" {cities} when:8d',
    '"встановлення бойлера" {cities} when:8d',
    '"заміна труб" майстер {cities} when:8d',
    '"ремонт ванної" майстер {cities} when:8d',
    '"встановлення кондиціонера" {cities} when:8d',
)
SEARCH_QUERIES = tuple(
    template.format(cities=" OR ".join(f'"{city}"' for city in region["cities"]))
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
            rows.append({"title": title, "url": link, "published_at": published,
                         "publisher": publisher, "query": query})
    return rows


def score_signal(item: dict[str, str]) -> dict[str, Any] | None:
    title = _plain_text(item.get("title", ""))
    if not any(term in title for term in INTENT_TERMS):
        return None

    query = _plain_text(item.get("query", ""))
    title_matches = [
        key for key, region in REGIONS.items()
        if any(_plain_text(term) in title for term in region["terms"])
    ]
    query_matches = [
        key for key, region in REGIONS.items()
        if any(_plain_text(city) in query for city in region["cities"])
    ]
    if title_matches:
        matched_region = next((key for key in title_matches if key in query_matches), title_matches[0])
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
            if age_seconds < -3600 or age_seconds > 9 * 24 * 60 * 60:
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
        "published_at": published_at,
        "query": item.get("query", ""),
        "categories": categories,
        "region": matched_region,
        "region_label": REGIONS[matched_region]["label"],
        "region_basis": region_basis,
        "priority": REGIONS[matched_region]["priority"],
        "score": 5 + len(categories) + (1 if region_basis == "title" else 0),
        "signal_type": "public_service_intent_unverified",
        "review_status": "needs_human_review",
        "contact_data_collected": False,
    }


def fetch_feed(query: str, timeout: int = 20) -> str:
    params = urllib.parse.urlencode({"q": query, "hl": "uk", "gl": "UA", "ceid": "UA:uk"})
    request = urllib.request.Request(
        f"{RSS_ROOT}?{params}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/xml"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError(f"Google News RSS returned HTTP {response.status}")
        return response.read().decode("utf-8")


def discover(queries: tuple[str, ...] = SEARCH_QUERIES, pause_seconds: float = 0.25) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for query in queries:
        for item in parse_rss(fetch_feed(query), query):
            signal = score_signal(item)
            if signal:
                found[signal["source_id"]] = signal
        if pause_seconds:
            time.sleep(pause_seconds)
    return sorted(found.values(), key=lambda row: (row["priority"], -row["score"], row["published_at"]))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="client-hunter-public-signals.json")
    args = parser.parse_args()
    rows = discover()
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "Google News public RSS search",
        "search_query_count": len(SEARCH_QUERIES),
        "regions": {key: {"label": value["label"], "cities": list(value["cities"])}
                    for key, value in REGIONS.items()},
        "count": len(rows),
        "notice": (
            "Unverified public search signals, not confirmed leads or buyers. "
            "A manager must open the source and verify recency, location, context, "
            "and whether a public reply is permitted. No private contact data is "
            "collected; no CRM writes or unsolicited messages are performed."
        ),
        "results": rows,
    }
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Checked {len(SEARCH_QUERIES)} public queries; found {len(rows)} unverified signals.")
    for row in rows[:30]:
        print(f'P{row["priority"]} {row["score"]:>2} | {row["region_label"]} | {", ".join(row["categories"])} | {row["title"]} | {row["source_url"]}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
