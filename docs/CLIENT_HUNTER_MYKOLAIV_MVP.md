# MAXIMUM+ CLIENT HUNTER — Mykolaiv MVP

## Status

Design and implementation plan only. This document does not enable prospecting, send messages, publish advertisements, change production, or modify customer data.

## Goal

Build a free-first, opt-in lead acquisition workflow for MAXIMUM+, starting in Mykolaiv and Mykolaiv Oblast. The workflow should turn legitimate public discovery and customer-initiated interest into attributed CRM leads and, after qualification, orders.

## MVP boundaries

### Included
- A controlled registry of approved lead sources (official public business-request boards, partner/referral forms, MAXIMUM+ website, Telegram bot/channel, and manually submitted opportunities).
- A source/campaign taxonomy and UTM conventions for website and campaign links.
- A lead intake/normalization contract that records only necessary business contact details and the customer's stated need.
- Mykolaiv-first service-area tagging, with oblast expansion and later Odesa/Ukraine rollout.
- Duplicate detection, source attribution, consent/permission evidence, status history, and manager review.
- Draft generation for posts and replies. A human must approve outbound publication or contact until each channel's rules and permissions are verified.
- Funnel reporting: discovered opportunities, inbound inquiries, qualified leads, orders, and conversion by source/campaign.

### Explicitly excluded
- Scraping private profiles, closed groups, or personal contact databases.
- Harvesting phone numbers/emails without a lawful basis or the person's request.
- Bulk unsolicited direct messages, spam, deceptive engagement, fake reviews, or bypassing platform limits.
- Automatic publication or outbound messaging without a separately reviewed, channel-specific approval mechanism.
- Paid APIs, subscriptions, advertising spend, or production changes without owner approval.

## Proposed flow

1. **Discover** — check only approved public sources and manually curated opportunities. Store source URL, discovery timestamp, region, category, and a short factual summary; do not copy unnecessary personal data.
2. **Prepare** — AI drafts a MAXIMUM+ response or useful post based on the public request and approved service catalogue. Drafts remain unpublished.
3. **Approve** — an authorized manager reviews the source, relevance, channel rules, wording, and permission to contact/publish.
4. **Capture** — interested people initiate contact through the website or Telegram bot, or submit an approved partner/referral form.
5. **Attribute** — assign campaign/source identifiers (UTM where applicable) and preserve them through the CRM handoff.
6. **Qualify** — manager confirms location, requested product/service, timing, and next action.
7. **Convert** — create/associate an order only after the customer actually requests one.
8. **Measure** — report inbound leads and completed orders by region, source, campaign, and category.

## Region and service taxonomy

- Initial city: Mykolaiv.
- Initial expansion: Mykolaiv Oblast.
- Later rollout: Odesa Oblast, then other Ukrainian regions.
- Initial categories: plumbing/heating, electrical, household appliances, home goods, tools/accessories, delivery and professional installation.

The website and CRM currently use Mykolaiv as the default city in customer/order flows. The bot's Telegram order contract also defaults city to Mykolaiv. Do not silently overwrite a city explicitly supplied by a customer.

## CRM integration contract (proposal; not yet implemented)

A lead record should minimally contain:
- lead_id
- created_at
- region / city
- category
- need_summary
- source_type and source_url (when applicable)
- campaign_id / UTM fields (when applicable)
- contact_channel and contact details only when supplied by the person
- consent_status / contact_permission_basis and timestamp where relevant
- status (new, reviewing, qualified, converted, disqualified, opted_out)
- assigned_manager_id
- duplicate_of (optional)

Do not store scraped personal data. Define retention/deletion rules before enabling collection. Restrict access by CRM role and log reads/changes of sensitive lead details.

## Proposed implementation phases

### Phase 0 — audit (current)
- Confirm existing order, customer, source, and Telegram intake contracts.
- Identify existing campaign/source fields and safe extension points.
- Review CI/test conventions and current role/RLS controls.
- No production changes.

### Phase 1 — inbound attribution
- Add campaign/source parsing to website entry points and Telegram start/deep links.
- Carry attribution through authenticated website orders and bot-created requests.
- Add tests for missing, malformed, and spoofed attribution values.
- Avoid collecting extra personal data.

### Phase 2 — CRM lead workflow
- Add a manager-reviewed lead inbox, deduplication, status history, and source reporting.
- Require role checks, server-side validation, rate limits, and RLS/migration review.
- Add tests for cross-customer isolation and unauthorized access.

### Phase 3 — approved discovery and content drafts
- Add only explicitly approved public source adapters; each adapter must document terms, rate limits, data minimization, and provenance.
- Generate drafts only. Human approval is required before contacting anyone or publishing.

### Phase 4 — controlled automation
- Enable narrowly scoped scheduled checks only after adapter tests and owner approval.
- Automate only permitted public data retrieval and internal draft preparation.
- Keep outbound contact and paid promotion disabled unless separately authorized.

## Acceptance criteria

- No production schema, service, secret, or customer data changes during this MVP design phase.
- A person who contacts MAXIMUM+ can be attributed to a source/campaign without changing existing order ownership or authentication gates.
- Unknown or untrusted source parameters cannot grant permissions or alter customer identity.
- Leads are visible only to authorized CRM roles.
- No unsolicited bulk messaging or private-profile scraping.
- Reports distinguish discovered public opportunities from actual inbound leads and from paid/organic campaign traffic.
- Every outbound message/publication has an auditable human approval until a future channel-specific automation review.

## Current observations from code audit

- The website checkout sends orders to the CRM customer-account API and defaults the city field to Mykolaiv.
- The CRM order input and Telegram order input also default city to Mykolaiv.
- The website's category links and contact CTA route users to the MAXIMUM+ Telegram bot/channel.
- The current visible website checkout path requires an authenticated customer session; a separate low-friction, privacy-reviewed inquiry route may be considered later.
- This audit did not establish that a full lead-source attribution pipeline or prospect discovery worker already exists.

## Immediate next tasks

1. Inspect existing CRM order source handling and Telegram bot payload construction in detail.
2. Inspect current CI tests and add tests before any implementation.
3. Design a backwards-compatible attribution payload for website and bot.
4. Present the migration/API plan for review before implementing schema changes.


## Deeper source-attribution audit (2027-01-02)

### Confirmed current behavior
- Staff-created CRM orders accept a free-form `source` string and default it to `crm`.
- The authenticated website order flow creates CRM orders with `source: website`.
- The Telegram bot sends a signed server-to-server request to `/api/public/telegram-order`; the payload includes the customer's request and Telegram update/user identifiers, but currently has no campaign, UTM, or referral fields.
- The CRM Telegram order input currently has no attribution fields. The Telegram creation path delegates to the database RPC `crm_create_telegram_order` and does not expose campaign attribution in the API contract.
- The Telegram bot's `/start` handler already reads a deep-link argument and uses it for a small set of category routes. This is a potential low-friction place to accept a strictly allow-listed campaign token, but it must not accept arbitrary URLs or influence identity/permissions.
- The existing bot test checks the Telegram update ID and webhook secret header; it does not yet assert source/campaign attribution.
- No `utm_` handling was found in the inspected website checkout JavaScript. The checkout sends its existing order payload to the authenticated customer-account API.

### Recommended backwards-compatible attribution contract
- Accept a short, validated `campaign_code` or `source_code` only from an allow-list maintained server-side. Do not trust client-supplied free-form source labels as authoritative.
- For website visits, read only the standard UTM fields (source, medium, campaign, content, term) with strict length/character limits; preserve them in a first-party session/client flow and send them with the order request.
- For Telegram, use a short opaque deep-link code mapped server-side to a campaign. Preserve existing category deep links; campaign tokens must be distinct, allow-listed, and parsed without changing the customer's identity or request flow.
- CRM should normalize the incoming values to a small canonical set (website, telegram, referral, organic, manual) plus optional campaign ID. Keep the raw referrer URL out of CRM unless there is a documented need.
- If the value is absent, malformed, unknown, or oversized, ignore attribution and process the existing order path unchanged. Attribution must never block a valid customer order.
- Do not add contact fields or expose any new public lead endpoint as part of attribution alone.

### Test requirements before implementation
- Valid allow-listed website UTM and Telegram campaign codes persist with the order.
- Missing/unknown/malformed/oversized codes fall back safely without failing order creation.
- A client cannot forge the canonical source by sending arbitrary values.
- Existing Telegram update-id idempotency and webhook-secret checks remain unchanged.
- Existing customer-account ownership, pending-registration gates, and staff-role checks remain unchanged.
- Campaign attribution cannot be used to read or modify another customer's records.

### Implementation sequencing
1. Add pure validation/normalization helpers and unit tests in the CRM.
2. Extend the Telegram bot payload with an optional allow-listed opaque campaign code and add payload tests.
3. Extend the website checkout to carry validated UTM values without local-storage persistence of personal data.
4. Only after review, prepare a separate database migration/RPC update and integration tests; do not apply it to production in this PR.
5. Build manager reporting after the attribution path is proven end-to-end.

This is a code-audit finding and design update only. No runtime code or database schema has been changed.
