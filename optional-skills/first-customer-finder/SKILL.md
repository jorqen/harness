---
name: first-customer-finder
description: Find prospective customers from public signals for ICP research and outreach drafts; never send messages.
---

# First Customer Finder

Turn a startup URL or product description into a small, evidence-backed shortlist of plausible first customers. Use public signals, preserve privacy, and distinguish a potential prospect from a confirmed buyer.

Use the owner's language for findings, recommendations, outreach drafts, and report content (Russian by default for Astra/Fable); search and cite sources in their original language when useful.

Read [references/research-framework.md](references/research-framework.md) when qualifying or scoring prospects. Read [references/report-artifact.md](references/report-artifact.md) only when creating an HTML report.

For the owner's pet-projects, use [references/pet-projects.md](references/pet-projects.md)
to identify current source documents and research boundaries; confirm product facts there before making external queries.

## Workflow

### 1. Understand the product

- Inspect the supplied URL, repository, landing-page copy, or product description.
- Identify the product, outcome, economic buyer, user, buying motion, geography, and strongest use case.
- Define one primary ICP, one adjacent ICP, pain triggers, positive signals, and disqualifiers.
- Infer missing context when safe and label the inference. Ask one concise question only when ambiguity would materially change the search.

### 2. Build a public-signal search plan

Search recent public sources for:

- explicit tool or alternative requests
- first-person descriptions of the target problem
- manual workflows and repeated workaround complaints
- migration, churn, or competitor-frustration signals
- public company changes that create timing, such as hiring, launching, expanding, or adopting a relevant workflow

Use multiple query angles and source types. Prefer original pages over search snippets. Record an exact source URL, source type, visible publication date (or “date unavailable”), and the specific evidence supporting qualification. Search snippets never qualify a prospect by themselves.

### 3. Research safely

- Use public, intentionally shared professional or business information only.
- Do not bypass login walls, paywalls, access controls, rate limits, or robots restrictions.
- Do not use data brokers, leaked datasets, private groups, personal email discovery, phone enrichment, or sensitive personal information.
- Do not infer protected traits or target people using health, financial hardship, political belief, sexuality, religion, or other sensitive attributes.
- Prefer companies, public professional profiles, public requests, and community posts relevant to the product.
- Quote minimally and paraphrase by default. Link every material pain or timing signal.

### 4. Qualify and deduplicate

Score each candidate using the bundled framework; calculate from observed evidence, never invent a score or a signal:

- pain strength
- product fit
- timing
- public reachability
- evidence quality

Remove duplicates and weak matches. A candidate without a cited pain, need, or timing signal is a **potential fit**, not a qualified prospect; keep it outside the primary shortlist. A qualified prospect is still only a **potential customer based on public signals**, never a confirmed buyer.

Never claim that a prospect is interested, has consented, or will buy. Make stale evidence visible and lower its timing score.

### 5. Draft outreach, never send it

- Recommend the most natural public or professional channel already associated with the source.
- Write one short opener grounded only in the cited public context.
- Avoid pretending to know the person, overstating familiarity, or mentioning unrelated personal details.
- Do not send messages, submit forms, connect, follow, comment, create CRM records, or disclose personal data unless the user separately requests and authorizes that action.

### 6. Produce the report

Lead with the most actionable evidence. Use this order:

1. **Verdict** — whether the startup has reachable early-customer signals.
2. **ICP** — buyer, job, trigger, and disqualifiers.
3. **Top prospect** — strongest evidence-backed candidate and why now.
4. **Prospect shortlist** — source, pain signal, fit score, stage, why now, channel, and opener.
5. **Repeated patterns** — pains and triggers appearing across prospects.
6. **Seven-day outreach plan** — a manual, low-volume validation sequence.
7. **Limits** — missing evidence and what must be confirmed through real conversations.

Default to a concise chat response. Create a standalone HTML report only when the user requests one:

1. Write structured JSON using `references/report-artifact.md`.
2. Run `scripts/generate_report.py <analysis.json> <report.html>`.
3. Save the report in the workspace `outputs/` directory.
4. Verify prospect cards, source links, scores, patterns, outreach plan, and limitations.
5. Return a clickable absolute file link in the final response.

## Scope

By default, return up to five strong qualified prospects. Expand the list only when additional candidates remain useful and well evidenced, or when the user asks for a larger set. For design partners, prioritize willingness to test and give feedback; for B2B, prioritize companies, public business triggers, and relevant decision roles; for community research, prioritize explicit public requests.

## Quality bar

- Link every prospect to at least one meaningful public signal.
- Prefer a small strong shortlist over a long generic lead list.
- Make uncertainty and stale evidence visible.
- Personalize from the source, not from invented assumptions.
- Keep outreach manual and respectful.
- Treat the shortlist as a research hypothesis, not a customer database.
