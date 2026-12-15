"""Contract tests for the Salesforce writer. No network, no database: urlopen is a FakeOrg."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))
from sf_fake import ENV, FakeOrg  # noqa: E402

import crm  # noqa: E402
from crm import salesforce  # noqa: E402


def payload(email, **kw):
    p = {"email": email, "firstname": "F", "lastname": "L", "company": "Co", "lead_owner": "rep_01",
         "lead_queue": "rep", "lead_score": "60", "lead_why": "asked for a demo (30) | round robin in NA/mid"}
    return {**p, **kw}


ROWS = [payload(f"p{i}@x.example") for i in range(450)]


class Base(unittest.TestCase):
    def setUp(self):
        self.org = FakeOrg()
        self.sf = salesforce.Salesforce(ENV)
        for p in (patch.object(salesforce.urllib.request, "urlopen", side_effect=self.org),
                  patch.object(salesforce.time, "sleep")):
            p.start()
            self.addCleanup(p.stop)

    def upserts(self):
        return [r for r in self.org.requests if r.full_url.endswith("/Lead/Lead_Key__c")]


class Upsert(Base):
    def test_batches_of_200_keyed_on_the_external_id(self):
        self.assertEqual(len(self.sf.upsert(ROWS)), 450)
        sizes = [len(json.loads(r.data)["records"]) for r in self.upserts()]
        self.assertEqual(sizes, [200, 200, 50])
        self.assertEqual(self.org.logins, 1)

    def test_run_twice_and_nothing_doubles(self):
        self.sf.upsert(ROWS)
        self.assertEqual(len(self.sf.upsert(ROWS)), 450)
        self.assertEqual(len(self.org.leads), 450)

    def test_only_allowlisted_fields_are_sent(self):
        self.sf.upsert([payload("a@x.example", ssn="123-45-6789", lead_owner="")])
        rec = self.org.leads["a@x.example"]
        self.assertEqual(set(rec) - {"attributes"}, {"Lead_Key__c", *salesforce.LEAD_FIELDS.values()})
        self.assertEqual(rec["Lead_Score__c"], 60)

    def test_missing_name_and_company_get_placeholders(self):
        self.sf.upsert([payload("a@x.example", lastname="", company="")])
        rec = self.org.leads["a@x.example"]
        self.assertEqual((rec["LastName"], rec["Company"]), ("[not provided]", "[not provided]"))

    def test_assignment_rules_are_switched_off(self):
        self.sf.upsert([payload("a@x.example")])
        self.assertEqual(self.upserts()[0].get_header("Sforce-auto-assign"), "FALSE")

    def test_apostrophe_in_email_is_quoted_in_soql(self):
        self.org.contacts = {"o'neil@x.example": ["003C1"]}
        self.assertEqual(self.sf.upsert([payload("o'neil@x.example")]), {"o'neil@x.example"})
        self.assertEqual(self.org.contact_writes[0]["Id"], "003C1")


class PerRecordErrors(Base):
    def test_duplicate_rule_refuses_one_record_not_the_batch(self):
        self.org.reject = {"p3@x.example": "duplicate_rule"}
        done = self.sf.upsert(ROWS[:10])
        self.assertEqual(len(done), 9)
        self.assertNotIn("p3@x.example", done)
        self.assertTrue(self.sf.errors["p3@x.example"].startswith("DUPLICATES_DETECTED"))

    def test_validation_rule_error_is_kept_for_the_audit_log(self):
        self.org.reject = {"p0@x.example": "validation_rule"}
        self.assertEqual(len(self.sf.upsert(ROWS[:3])), 2)
        self.assertIn("FIELD_CUSTOM_VALIDATION_EXCEPTION: Lead Score must be", self.sf.errors["p0@x.example"])

    def test_one_failed_batch_does_not_lose_the_others(self):
        self.org.fail = {2: 500}
        done = self.sf.upsert(ROWS)
        self.assertEqual(len(done), 250)
        self.assertTrue(all(f"p{i}@x.example" not in done for i in range(200, 400)))
        self.assertEqual(self.sf.errors["p250@x.example"], "batch failed with HTTP 500")

    def test_errors_reset_between_runs(self):
        self.org.reject = {"p0@x.example": "validation_rule"}
        self.sf.upsert(ROWS[:1])
        self.org.reject = {}
        self.sf.upsert(ROWS[:1])
        self.assertEqual(self.sf.errors, {})


class Network(Base):
    def test_timeout_fails_one_batch_not_the_run(self):
        real, n = self.org.__call__, iter(range(100))

        def flaky(req, timeout=None):
            if "/Lead/" in req.full_url and next(n) == 0:
                raise TimeoutError("timed out")
            return real(req, timeout)
        with patch.object(salesforce.urllib.request, "urlopen", side_effect=flaky):
            done = self.sf.upsert(ROWS)
        self.assertEqual(len(done), 250)
        self.assertIsNone(self.sf.fatal)
        self.assertEqual(self.sf.errors["p0@x.example"], "batch failed: TimeoutError")


class Contacts(Base):
    def test_contact_lookup_is_chunked_to_keep_the_url_short(self):
        self.sf.upsert(ROWS[:200])
        queries = [r for r in self.org.requests if "/query" in r.full_url]
        self.assertEqual(len(queries), 2)
        self.assertTrue(all(len(r.full_url) < 16000 for r in queries))

    def test_existing_contact_is_updated_not_duplicated_as_a_lead(self):
        self.org.contacts = {"p1@x.example": ["003C1"]}
        self.assertEqual(len(self.sf.upsert(ROWS[:3])), 3)
        self.assertNotIn("p1@x.example", self.org.leads)
        self.assertEqual(set(self.org.contact_writes[0]) - {"attributes", "Id"}, set(salesforce.CONTACT_FIELDS.values()))

    def test_two_contacts_with_one_email_go_to_a_person(self):
        self.org.contacts = {"p1@x.example": ["003C1", "003C2"]}
        done = self.sf.upsert(ROWS[:3])
        self.assertEqual(done, {"p0@x.example", "p2@x.example"})
        self.assertEqual(self.org.contact_writes, [])
        self.assertIn("2 Contacts", self.sf.errors["p1@x.example"])


class Auth(Base):
    def test_expired_token_is_refreshed_once(self):
        self.sf.upsert(ROWS[:1])
        self.org.expire()
        self.assertEqual(len(self.sf.upsert(ROWS[:1])), 1)
        self.assertEqual(self.org.logins, 2)

    def test_token_that_fails_after_refresh_stops_the_run(self):
        self.org.revoked = True
        self.assertEqual(self.sf.upsert(ROWS[:1]), set())
        self.assertEqual(self.sf.fatal, "Salesforce rejected a fresh token")
        self.assertEqual(self.org.logins, 2)

    def test_bad_client_secret_stops_before_any_write(self):
        sf = salesforce.Salesforce({**ENV, "SF_CLIENT_SECRET": "wrong"})
        self.assertEqual(sf.upsert(ROWS[:1]), set())
        self.assertIn("token request failed with 400", sf.fatal)
        self.assertEqual(self.upserts(), [])

    def test_no_credentials_means_no_request(self):
        sf = salesforce.Salesforce({})
        sf.upsert(ROWS[:1])
        self.assertIn("set SF_DOMAIN", sf.fatal)
        self.assertEqual(self.org.requests, [])

    def test_plain_http_domain_is_refused_before_the_secret_is_sent(self):
        sf = salesforce.Salesforce({**ENV, "SF_DOMAIN": "http://demo-org.my.salesforce.com"})
        sf.upsert(ROWS[:1])
        self.assertIn("https", sf.fatal)
        self.assertEqual(self.org.requests, [])

    def test_token_response_without_a_token_is_an_auth_error(self):
        with patch.object(salesforce.urllib.request, "urlopen", side_effect=lambda *a, **k: FakeOrg._ok({"error": "x"})):
            self.sf.upsert(ROWS[:1])
        self.assertEqual(self.sf.fatal, "token response had no access_token")

    def test_api_limit_stops_the_run_but_keeps_what_was_confirmed(self):
        self.org.fail = {2: 403}
        done = self.sf.upsert(ROWS)
        self.assertEqual(len(done), 200)
        self.assertEqual(len(self.upserts()), 2)  # batch 3 never sent
        self.assertEqual(self.sf.fatal, "HTTP 403 on batch 2")
        self.assertEqual(self.sf.errors["p449@x.example"], "run stopped: HTTP 403 on batch 2")

    def test_503_is_retried(self):
        self.org.fail = {1: 503}
        self.assertEqual(len(self.sf.upsert(ROWS[:1])), 1)
        self.assertEqual(len(self.upserts()), 2)


class Selector(unittest.TestCase):
    def test_default_is_dry_run(self):
        with patch.dict(os.environ, {"CRM": ""}):
            self.assertEqual(crm.get().NAME, "dry-run")

    def test_env_picks_salesforce(self):
        with patch.dict(os.environ, {"CRM": "salesforce"}):
            self.assertEqual(crm.get().NAME, "salesforce")

    def test_flag_beats_env(self):
        with patch.dict(os.environ, {"CRM": "salesforce"}):
            self.assertEqual(crm.get("hubspot").NAME, "hubspot")

    def test_unknown_crm_is_refused(self):
        with self.assertRaises(SystemExit):
            crm.get("pipedrive")


if __name__ == "__main__":
    unittest.main()
