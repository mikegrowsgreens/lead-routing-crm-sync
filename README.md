# lead-routing-crm-sync

Takes messy leads, dedupes them, matches them to accounts, scores them in SQL, picks an owner and writes to HubSpot or Salesforce. Run it twice and nothing doubles.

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
| Sync | [`run.py`](run.py), [`crm/`](crm) | Hashes each payload and sends only what changed. One writer interface, CRM picked by `--crm` or `CRM` |

- **Nothing is dropped.** A lead nobody covers goes to review with the reason written down.
- **Reps keep their leads.** Adding a rep doesn't reshuffle anyone. If a rep goes inactive, their leads move on the next run.
- **A CRM failure doesn't undo routing.** Only rows the CRM confirms are marked as synced. The rest retry next time.
- **One run at a time.** A Postgres lock covers the whole run, including the CRM write.
- **Every write is in the audit log.** Successes and failures, with the CRM's reason when it refuses a record.
- **Only listed fields go out.** Each writer has a field allowlist. Anything else in a payload is dropped.
- **Dry run unless you say otherwise.** No `--crm` and no `CRM` means nothing leaves the machine.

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

## Salesforce

```bash
CRM=salesforce SF_DOMAIN=https://yourco.my.salesforce.com SF_CLIENT_ID=... SF_CLIENT_SECRET=... \
  docker compose run --rm app
```

Or copy [`.env.example`](.env.example) to `.env` and fill it in. `--crm salesforce` works too and beats the env var.

What [`crm/salesforce.py`](crm/salesforce.py) does, per batch of 200 (the sObject Collections limit):

1. Looks up Contacts with the same email. If there's one, it updates that Contact's routing fields and makes no Lead. If there are two, the row fails and a person decides.
2. Upserts everyone else as a Lead on an External ID field, `Lead_Key__c`, holding the normalised email. Running it twice updates the same Leads. Nothing doubles.
3. Sends `allOrNone: false`, so a duplicate rule or validation rule refuses one record, not the batch. The refusal reason (`DUPLICATES_DETECTED: ...`) goes into the audit log and the row retries next run.
4. Sends `Sforce-Auto-Assign: FALSE` so lead assignment rules don't re-route what this already routed.

Auth is the OAuth client credentials flow, https only. An expired token gets refreshed once. A second 401, a bad secret or a 403 (permissions or API limit) stops the run, because every batch would fail the same way. It still audits and marks what Salesforce already confirmed, then exits non-zero. 502 and 503 are retried with backoff. A timeout or network error fails that batch only. Routing is saved either way.

### Setting up the org

1. **Fields.** On Lead, add `Lead_Key__c` (Text 255, **External ID**, **Unique**, case-insensitive), `Lead_Owner__c` (Text 64), `Lead_Queue__c` (Text 16), `Lead_Score__c` (Number 3,0) and `Lead_Why__c` (Long Text). Add the last four to Contact too. Use a different key field name with `SF_LEAD_KEY`.
2. **Connected App.** Setup → App Manager → New Connected App. Enable OAuth, add the `api` scope, tick **Enable Client Credentials Flow**. Then Manage → Edit Policies → set **Run As** to an integration user.
3. **Integration user.** Give it a permission set with read/edit on Lead and Contact and edit access to the five fields. Nothing else.
4. **Credentials.** Copy the consumer key and secret into `SF_CLIENT_ID` and `SF_CLIENT_SECRET`. `SF_DOMAIN` is your My Domain URL. Client credentials doesn't work against `login.salesforce.com`.

### What it doesn't do yet

- `lead_owner` is this repo's rep id, written to `Lead_Owner__c`. It doesn't set the real `OwnerId`. That needs a rep id → User Id map, read from Salesforce each run.
- Leads already in your org without `Lead_Key__c` aren't matched. A duplicate rule will refuse the new one (and the audit log says so); without one you get a second Lead. Backfill `Lead_Key__c` with the lowercased email before the first real run.
- No Account writes. A matched account here is a CSV row, not a Salesforce Id, and creating Accounts from raw leads is conversion's job.
- No Bulk API. Collections is fine at hundreds of rows. At tens of thousands, Bulk API 2.0 is the right call.
- JWT bearer auth isn't wired up. It needs a signing library; client credentials needs none.
- The n8n workflow is still HubSpot only.

Same as HubSpot: tested against a fake org that returns the response shapes from Salesforce's docs ([`tests/fixtures/salesforce.json`](tests/fixtures/salesforce.json)). It hasn't run against a live org yet.

## Where it's weak

- Name matching is exact after stripping "Inc", "LLC" and friends. No fuzzy matching on purpose: a wrong match is worse than a review.
- Round robin doesn't know about capacity or time off.
- The scoring weights are made up, like the data.

## Tests

```bash
docker compose run --rm app -m unittest discover -s tests -v
```

55 tests. The [routing tests](tests/test_pipeline.py) run against a real Postgres and read like the rules above. The [Salesforce contract tests](tests/test_salesforce.py) cover batching, the duplicate rule, a validation rule, a failed batch, token refresh and the Contact check, with no network.

Built by [Mike Paulus](https://mikegrowsgreens.com) with Claude Code. MIT license.
