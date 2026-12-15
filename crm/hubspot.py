"""HubSpot contact upsert, keyed on email. Needs HUBSPOT_TOKEN (a private app token).

The four lead_* properties have to exist on the contact object first.
"""
import json
import os
import time
import urllib.error
import urllib.request

NAME = "hubspot"
URL = "https://api.hubapi.com/crm/v3/objects/contacts/batch/upsert"
BATCH = 100  # HubSpot's limit for batch endpoints
# The only properties ever sent. Anything else in a payload is dropped.
FIELDS = ("email", "firstname", "lastname", "company", "lead_owner", "lead_queue", "lead_score", "lead_why")


def _post(body, tries=4):
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": f"Bearer {os.environ['HUBSPOT_TOKEN']}", "Content-Type": "application/json"})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 502, 503) or attempt == tries - 1:
                raise
            time.sleep(2 ** attempt)


def upsert(payloads):
    """Return the emails HubSpot confirmed. Only those get marked as synced."""
    done = set()
    for i in range(0, len(payloads), BATCH):
        chunk = payloads[i:i + BATCH]
        try:
            res = _post({"inputs": [{"idProperty": "email", "id": p["email"], "properties": {k: p[k] for k in FIELDS if k in p}} for p in chunk]})
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise  # bad token: every batch would fail, so stop here
            print(f"  batch {i // BATCH + 1} failed with {e.code}; those rows retry next run")
            continue
        done |= {r["properties"]["email"].lower() for r in res.get("results", []) if r.get("properties", {}).get("email")}
    return done
