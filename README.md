# lead-routing-crm-sync

Takes messy leads, dedupes them, matches them to accounts, scores them in SQL, picks an owner and writes to HubSpot. Run it twice and nothing doubles.

You need Docker. No API keys, because the default is a dry run.

```bash
git clone https://github.com/mikegrowsgreens/lead-routing-crm-sync
cd lead-routing-crm-sync
docker compose run --rm app
```

```
  would upsert cleo.castro1@tamarackanalytics.example owner=rep_01   queue=rep      score=40
  would upsert ana.diaz2@newco2.example               owner=rep_04   queue=rep      score=60
  would upsert june.kaur3@newco3.example              owner=-        queue=review   score=30
  ...
leads        122
bad_email    2
duplicates   10
match        {'ambiguous': 1, 'domain': 67, 'name': 22, 'none': 20}
queues       {'nurture': 29, 'rep': 76, 'review': 5}
crm_written  110
crm_failed   0
```

Run it again and `crm_written` is 0.

All the data is made up. `data/generate.py` builds it, and every domain ends in `.example`.

## The problem

Routing usually breaks in quiet ways. The same person shows up as two leads and gets two reps. A lead from a known account goes to whoever was next in line. A rep leaves and their leads sit there. Someone re-runs the job and the CRM gets a second copy of everything.

I carried a quota for six years and was on the receiving end of most of these.

## How it works

```mermaid
flowchart LR
  A[Leads, accounts, reps] --> B[Dedupe]
  B --> C[Match to account]
  C --> D[Score]
  D --> E[Route]
  E -->|rep, nurture or review| F[Upsert to CRM]
  F --> G[(Audit log)]
```

| Step | File | Rule |
|---|---|---|
| Dedupe | [`sql/02_dedupe.sql`](sql/02_dedupe.sql) | Case, spaces and plus-tags ignored. Earliest lead survives |
| Match | [`sql/03_match.sql`](sql/03_match.sql) | Email domain, then company name. Free mail never matches by domain. Two possible accounts means a person decides |
| Score | [`sql/04_score.sql`](sql/04_score.sql) | Rules live in a table. Every score carries its reasons |
| Route | [`sql/05_route.sql`](sql/05_route.sql) | Account owner first, then round robin by territory and segment. Under 30 points goes to nurture |
| Sync | [`run.py`](run.py) | Hashes each payload and sends only what changed |

- **Nothing is dropped.** A lead nobody covers goes to review with the reason written down.
- **Reps keep their leads.** Adding a rep doesn't reshuffle anyone. If a rep goes inactive, their leads move on the next run.
- **A CRM failure doesn't undo routing.** Only rows the CRM confirms are marked as synced. The rest retry next time.
- **One run at a time.** A Postgres lock covers the whole run, including the CRM write.

## What broke

My first version ran fine on the sample data and had four bugs I only found by reading it back and writing tests to prove them:

1. Dry run and HubSpot shared one sync record per lead, so a dry run after a real run made everything look unsent.
2. A domain listed on two accounts crashed the match step. It goes to review now.
3. The lock was released before the CRM write, so two runs could have sent the same leads.
4. One failed batch of 100 threw away the record of every batch that had worked.

## HubSpot

```bash
HUBSPOT_TOKEN=... docker compose run --rm app run.py --crm hubspot
```

Uses the contacts batch upsert endpoint, keyed on email, with retries on 429 and 5xx gateway errors. Create four contact properties first: `lead_owner`, `lead_queue`, `lead_score`, `lead_why`.

I've tested this against mocked responses. It hasn't run against a live HubSpot account yet.

## n8n

[`n8n/lead-routing.workflow.json`](n8n/lead-routing.workflow.json) is the same pipeline as an importable workflow. It's built from the `sql/` files by `n8n/build.py`, and CI fails if the two drift. Load your leads first, then set the Postgres and HubSpot header credentials.

I ran it in Docker against a fake HubSpot that refused one contact. It sent 110 in two batches, marked 109, and the second run retried only the refused one.

## What I'd change for Salesforce

- Upsert on an external ID field, through the Composite or Bulk API.
- Check for an existing Contact before creating a Lead, and write to the Contact if there is one.
- Set the real `OwnerId` and turn off the assignment rules, so two systems aren't both routing.
- Read owners and territories from Salesforce each run. Here they're CSVs.

## Where it's weak

- Name matching is exact after stripping "Inc", "LLC" and friends. No fuzzy matching on purpose: a wrong match is worse than a review.
- Round robin doesn't know about capacity or time off.
- The scoring weights are made up, like the data.

## Tests

```bash
docker compose run --rm app -m unittest discover -s tests -v
```

25 tests against a real Postgres. The [routing tests](tests/test_pipeline.py) read like the rules above.

Built by [Mike Paulus](https://mikegrowsgreens.com) with Claude Code. MIT license.
