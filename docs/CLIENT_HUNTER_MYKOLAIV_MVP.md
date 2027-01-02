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
