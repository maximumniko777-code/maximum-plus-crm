#!/usr/bin/env python3
"""Read-only MAXIMUM+ public procurement opportunity discovery.

This tool reads Prozorro's public API, scores relevant open tenders, and writes
only public buyer/tender metadata. It never contacts buyers or writes to CRM.
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

API_ROOT = "https://public-api.prozorro.gov.ua/api/2.5"
USER_AGENT = "MAXIMUM-Plus-Client-Hunter/0.1 (read-only public-data discovery)"
REGIONS = {
    "mykolaiv": ("миколаїв", "mykolaiv"),
    "kherson": ("херсон", "kherson"),
    "odesa": ("одеськ", "одеса", "odesa"),
    "kirovohrad": ("кіровоградська область", "кіровоград", "кропивницьк", "kirovohrad", "kropyvnytskyi"),
    "dnipropetrovsk": ("дніпропетровська область", "дніпропетровськ", "дніпро", "dnipropetrovsk", "dnipro"),
    "cherkasy": ("черкаськ", "черкаси", "cherkasy"),
}
REGION_PRIORITY = {
    "mykolaiv": 1, "kherson": 2, "odesa": 2,
    "kirovohrad": 2, "dnipropetrovsk": 2, "cherkasy": 3,
}
KEYWORDS = {
    "plumbing_heating": (
        "сантех", "опал", "котел", "бойлер", "водонагр", "радіатор",
        "труб", "насос", "теплопостач", "heating", "boiler", "plumbing",
    ),
    "electrical": (
        "електромонтаж", "електрооблад", "освітл", "світиль", "кабел",
        "ламп", "розетк", "провод", "щит електр", "lighting", "cable",
    ),
    "appliances_home": (
        "побутов", "холодиль", "пральн", "посудомийн", "електроплит",
        "кондиціон", "пилосос", "appliance",
    ),
    "installation_delivery": (
        "монтаж", "встановлен", "ремонт", "поточний ремонт", "сервісне",
        "installation", "maintenance",
    ),
}
CPV_PREFIXES = {
    "plumbing_heating": ("4213", "4416", "4462", "39715", "4533"),
    "electrical": ("310", "312", "313", "315", "316", "4531"),
    "appliances_home": ("397", "425"),
    "installation_delivery": ("453", "507", "508"),
}
OPEN_STATUSES = {"active.tendering", "active.pre-qualification", "active.auction"}


def fetch_json(url: str, timeout: int = 20) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError(f"Prozorro returned HTTP {response.status}")
        return json.loads(response.read().decode("utf-8"))


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value.casefold()
    if isinstance(value, dict):
        return " ".join(_text(v) for v in value.values())
    if isinstance(value, list):
        return " ".join(_text(v) for v in value)
    return ""


def _tender_region(tender: dict[str, Any]) -> str:
    entity = tender.get("procuringEntity") or {}
    address = entity.get("address") or {}
    return " ".join(str(address.get(key) or "") for key in ("region", "locality", "streetAddress"))


def score_tender(tender: dict[str, Any]) -> dict[str, Any] | None:
    status = tender.get("status")
    if status not in OPEN_STATUSES:
        return None

    region = _tender_region(tender)
    region_key = next((key for key, terms in REGIONS.items()
                       if any(token in region.casefold() for token in terms)), None)
    region_match = region_key is not None
    items = tender.get("items") or []
    descriptions = [tender.get("title", ""), tender.get("description", "")]
    cpv_codes: list[str] = []
    for item in items:
        descriptions.append(item.get("description", ""))
        classification = item.get("classification") or {}
        code = str(classification.get("id") or "")
        if code:
            cpv_codes.append(code)

    haystack = " ".join(str(v) for v in descriptions).casefold()
    matched: list[str] = []
    score = 0
    for category, words in KEYWORDS.items():
        keyword_hit = any(word in haystack for word in words)
        cpv_hit = any(code.startswith(prefix) for code in cpv_codes for prefix in CPV_PREFIXES[category])
        if keyword_hit or cpv_hit:
            matched.append(category)
            score += 2 if cpv_hit else 1
    if not matched:
        return None
    if region_match:
        score += 3

    entity = tender.get("procuringEntity") or {}
    value = tender.get("value") or {}
    return {
        "source": "prozorro",
        "source_id": tender.get("id"),
        "source_url": f"https://prozorro.gov.ua/tender/{tender.get('id')}",
        "title": tender.get("title") or "",
        "buyer_name": entity.get("name") or "",
        "region": region,
        "region_key": region_key,
        "region_priority": REGION_PRIORITY.get(region_key, 99),
        "categories": matched,
        "status": status,
        "amount": value.get("amount"),
        "currency": value.get("currency"),
        "date_modified": tender.get("dateModified"),
        "score": score,
        "region_match": region_match,
        "discovered_at": datetime.now(timezone.utc).isoformat(),
        "review_status": "needs_human_review",
    }


def discover(limit: int = 50, pause_seconds: float = 0.15) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode({"limit": min(max(limit, 1), 100), "descending": "1"})
    feed = fetch_json(f"{API_ROOT}/tenders?{query}")
    results: list[dict[str, Any]] = []
    for item in feed.get("data") or []:
        tender_id = item.get("id")
        if not tender_id:
            continue
        detail = fetch_json(f"{API_ROOT}/tenders/{urllib.parse.quote(str(tender_id), safe='')}")
        tender = detail.get("data") or {}
        scored = score_tender(tender)
        if scored:
            results.append(scored)
        if pause_seconds:
            time.sleep(pause_seconds)
    results.sort(key=lambda row: (row["region_match"], -row["region_priority"], row["score"], row.get("date_modified") or ""), reverse=True)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=50, help="Maximum newest feed records to inspect (1-100)")
    parser.add_argument("--output", default="client-hunter-results.json")
    args = parser.parse_args()
    rows = discover(limit=args.limit)
    Path(args.output).write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Discovered {len(rows)} relevant public opportunities; output={args.output}")
    for row in rows[:20]:
        print(f'P{row["region_priority"]} {row["score"]:>2} | {row["region"] or "регіон не вказано"} | {row["buyer_name"]} | {row["title"]} | {row["source_url"]}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
