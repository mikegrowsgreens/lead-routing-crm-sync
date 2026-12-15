"""Salesforce upsert over REST. Leads keyed on an External ID field; existing Contacts updated in place.

Auth is the OAuth 2.0 client credentials flow against your My Domain:
  SF_DOMAIN         https://yourco.my.salesforce.com
  SF_CLIENT_ID      Connected App consumer key
  SF_CLIENT_SECRET  Connected App consumer secret
  SF_API_VERSION    optional, default 62.0
  SF_LEAD_KEY       optional, External ID field on Lead, default Lead_Key__c

Per batch of up to 200 (the sObject Collections limit):
  1. Find Contacts that already have the email. Those get their routing fields updated, no Lead is made.
  2. Upsert the rest as Leads on SF_LEAD_KEY, allOrNone=false, so one bad record doesn't sink the batch.
Only fields in LEAD_FIELDS / CONTACT_FIELDS are ever sent.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

BATCH = 200  # sObject Collections limit
LOOKUP = 100  # emails per Contact query, keeps the GET URL well under the 16K limit

# payload key -> Salesforce field. Anything not listed here is never sent.
LEAD_FIELDS = {
    "email": "Email", "firstname": "FirstName", "lastname": "LastName", "company": "Company",
    "lead_owner": "Lead_Owner__c", "lead_queue": "Lead_Queue__c", "lead_score": "Lead_Score__c", "lead_why": "Lead_Why__c",
}
# An existing Contact keeps its name and account. Only the routing fields change.
CONTACT_FIELDS = {k: LEAD_FIELDS[k] for k in ("lead_owner", "lead_queue", "lead_score", "lead_why")}
REQUIRED = {"LastName": "[not provided]", "Company": "[not provided]"}  # Lead won't save without these
RETRY = (502, 503)


class AuthError(Exception):
    """Credentials are wrong. Every batch would fail, so the run stops."""


def soql_quote(s: str) -> str:
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def describe(res: dict) -> str:
    return "; ".join(f"{e.get('statusCode')}: {e.get('message')}" for e in res.get("errors") or []) or "rejected"


class Salesforce:
    NAME = "salesforce"

    def __init__(self, env=None):
        env = os.environ if env is None else env
        self.domain = (env.get("SF_DOMAIN") or "").rstrip("/")
        self.client_id = env.get("SF_CLIENT_ID") or ""
        self.client_secret = env.get("SF_CLIENT_SECRET") or ""
        self.version = env.get("SF_API_VERSION") or "62.0"
        self.lead_key = env.get("SF_LEAD_KEY") or "Lead_Key__c"
        self.token = self.instance = None
        self.errors: dict[str, str] = {}
        self.fatal: str | None = None  # set when the run had to stop early; run.py exits non-zero

    # --- transport -------------------------------------------------------------------------------

    def _login(self):
        if not (self.domain and self.client_id and self.client_secret):
            raise AuthError("set SF_DOMAIN, SF_CLIENT_ID and SF_CLIENT_SECRET")
        if not self.domain.startswith("https://"):
            raise AuthError("SF_DOMAIN must start with https://")
        body = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": self.client_id,
                                       "client_secret": self.client_secret}).encode()
        req = urllib.request.Request(f"{self.domain}/services/oauth2/token", data=body, method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                tok = json.load(r)
        except urllib.error.HTTPError as e:
            raise AuthError(f"token request failed with {e.code}") from e
        except (OSError, ValueError) as e:
            raise AuthError(f"token request failed: {type(e).__name__}") from e
        if not tok.get("access_token"):
            raise AuthError("token response had no access_token")
        self.token, self.instance = tok["access_token"], tok.get("instance_url") or self.domain

    def _call(self, method, path, body=None, tries=4):
        """One REST call. Logs in on first use, refreshes once on 401, backs off on 502/503."""
        if not self.token:
            self._login()
        refreshed = False
        attempt = 0
        while True:
            req = urllib.request.Request(
                f"{self.instance}/services/data/v{self.version}{path}", method=method,
                data=None if body is None else json.dumps(body).encode(),
                headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
                         # Routing already picked the owner. Don't let lead assignment rules re-route on insert.
                         "Sforce-Auto-Assign": "FALSE"})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                e.close()
                if e.code == 401 and not refreshed:
                    refreshed = True  # access tokens expire; get a new one and try again, once
                    self._login()
                    continue
                if e.code == 401:
                    raise AuthError("Salesforce rejected a fresh token") from e
                attempt += 1
                if e.code not in RETRY or attempt >= tries:
                    raise
                time.sleep(2 ** attempt)

    # --- writes ----------------------------------------------------------------------------------

    def _contacts(self, emails):
        """email -> [Contact Id] for the emails that already exist as Contacts."""
        found: dict[str, list[str]] = {}
        for i in range(0, len(emails), LOOKUP):
            q = f"SELECT Id, Email FROM Contact WHERE Email IN ({', '.join(soql_quote(e) for e in emails[i:i + LOOKUP])})"
            for r in self._call("GET", "/query?q=" + urllib.parse.quote(q))["records"]:
                found.setdefault((r.get("Email") or "").lower(), []).append(r["Id"])
        return found

    def lead_record(self, p):
        rec = {"attributes": {"type": "Lead"}, self.lead_key: p["email"]}
        rec.update({sf: p.get(k, "") for k, sf in LEAD_FIELDS.items()})
        rec.update({f: v for f, v in REQUIRED.items() if not rec.get(f)})
        rec["Lead_Score__c"] = int(rec["Lead_Score__c"] or 0)
        return rec

    @staticmethod
    def contact_record(cid, p):
        rec = {"attributes": {"type": "Contact"}, "Id": cid}
        rec.update({sf: p.get(k, "") for k, sf in CONTACT_FIELDS.items()})
        rec["Lead_Score__c"] = int(rec["Lead_Score__c"] or 0)
        return rec

    def _collect(self, emails, results, done):
        """Results come back in the order the records went in."""
        for email, res in zip(emails, results):
            if res.get("success"):
                done.add(email)
            else:
                self.errors[email] = describe(res)

    def _batch(self, chunk, done):
        contacts = self._contacts([p["email"] for p in chunk])
        leads, updates = [], []
        for p in chunk:
            ids = contacts.get(p["email"], [])
            if len(ids) > 1:
                self.errors[p["email"]] = f"{len(ids)} Contacts share this email; a person decides"
            elif ids:
                updates.append((p["email"], self.contact_record(ids[0], p)))
            else:
                leads.append(p)
        if updates:
            res = self._call("PATCH", "/composite/sobjects",
                             {"allOrNone": False, "records": [r for _, r in updates]})
            self._collect([e for e, _ in updates], res, done)
        if leads:
            res = self._call("PATCH", f"/composite/sobjects/Lead/{self.lead_key}",
                             {"allOrNone": False, "records": [self.lead_record(p) for p in leads]})
            self._collect([p["email"] for p in leads], res, done)

    def upsert(self, payloads):
        """Return the emails Salesforce confirmed. Only those get marked as synced.

        Never raises for a Salesforce problem: what was confirmed before a failure still has to
        reach the audit log. A failure that would hit every batch sets self.fatal and stops.
        """
        self.errors, self.fatal = {}, None
        done: set[str] = set()
        for i in range(0, len(payloads), BATCH):
            chunk = payloads[i:i + BATCH]
            try:
                self._batch(chunk, done)
                continue
            except AuthError as e:
                self.fatal = str(e)
            except urllib.error.HTTPError as e:
                if e.code == 403:  # missing permission or API limit hit: every batch would fail
                    self.fatal = f"HTTP 403 on batch {i // BATCH + 1}"
                else:
                    reason = f"batch failed with HTTP {e.code}"
            except OSError as e:  # network down, DNS, timeout
                reason = f"batch failed: {type(e).__name__}"
            if self.fatal:
                for p in payloads[i:]:
                    if p["email"] not in done:
                        self.errors.setdefault(p["email"], f"run stopped: {self.fatal}")
                break
            print(f"  batch {i // BATCH + 1}: {reason}; those rows retry next run")
            for p in chunk:
                if p["email"] not in done:
                    self.errors.setdefault(p["email"], reason)
        return done
