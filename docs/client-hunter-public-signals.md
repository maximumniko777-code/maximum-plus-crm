# MAXIMUM+ Client Hunter — public demand signals

## Purpose

Add a second discovery channel beside Prozorro: recent, publicly indexed search results whose titles appear to express a request for a relevant home service in Mykolaiv and the expanded nearby operating area.

This is a **demand-signal monitor**, not a confirmed customer database. Search results may be irrelevant, stale, promotional, or incorrectly geolocated. Every item must be opened and verified by a manager.

## Source and query scope

- Source: Google News public RSS search endpoint; no paid API key.
- Geography: Mykolaiv (priority 1); Kherson, Odesa, Kirovohrad, and Dnipropetrovsk oblasts (priority 2); Cherkasy oblast (priority 3). City-specific searches are issued for Mykolaiv, Kherson, Odesa, Kropyvnytskyi, Dnipro, and Cherkasy.
- Results are labelled by region. The manager-review report sorts Mykolaiv first, nearby oblasts second, and Cherkasy third; the region explicitly named in a result title takes precedence over the search query.
- Query families: explicit first-person or recommendation requests for plumbing, electrical work, home appliances, bathroom renovation, boiler/heating work, and installation.
- Freshness: queries request the last seven days; the adapter also rejects results older than eight days or implausibly future-dated.
- The adapter uses RSS title, publisher, link, publication date, and the search query only. It does not persist RSS descriptions or extract phone numbers, email addresses, author profiles, or other contact details.

## Review rules

1. Open the source link and verify that the request is recent, genuinely public, relevant, and located in the service area.
2. Treat every result as unverified until a manager reviews it.
3. If the platform permits a response, reply in the original public discussion and follow that platform's rules.
4. Do not scrape private profiles, enrich identities, collect contact details, send unsolicited private messages, or add a signal to CRM as a customer without a voluntary enquiry and the required consent.
5. Ignore advertisements, supplier promotions, duplicate content, closed requests, and results that cannot be verified.
6. Do not promise stock, prices, or installation dates; managers confirm these individually.

## Automation

The existing daily GitHub Actions workflow runs the Prozorro and public-signal adapters independently after tests pass. Each produces a separate JSON artifact. Public-signal artifacts are retained for seven days; they are not written to Supabase or CRM.

## Limitations

Google News RSS is an index, not a complete feed of local social posts or private requests. It may return zero relevant results. Search ranking and coverage are not guaranteed. A zero-result run is a valid result and must not be replaced with fabricated prospects.

## Next expansion

- Add additional public sources only where an official, permitted API or RSS feed exists.
- Measure relevance separately for each included oblast before adding more sources or regions.
- Connect verified, voluntary enquiries to the existing consented CRM lead intake; do not create CRM leads from search signals alone.
