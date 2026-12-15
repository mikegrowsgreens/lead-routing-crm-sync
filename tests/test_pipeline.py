import io
import os
import sys
import tempfile
import unittest
import urllib.error
import uuid
from pathlib import Path
from unittest.mock import patch

import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import run as pipeline  # noqa: E402
from crm import hubspot, salesforce  # noqa: E402

sys.path.insert(0, str(ROOT / "tests"))
from sf_fake import ENV, FakeOrg  # noqa: E402

REPS = "rep_id,name,territory,segment,active\n"
ACCT = "account_id,name,domain,alt_domains,employees,region,industry,owner_id\n"
LEAD = "lead_id,email,first_name,last_name,company,title,region,employees,source,created_at\n"


class Fake:
    """CRM stand-in. Records writes, can refuse some emails."""
    def __init__(self, name="fake", refuse=()):
        self.NAME, self.refuse, self.calls = name, set(refuse), []

    def upsert(self, payloads):
        self.calls.append(payloads)
        return {p["email"] for p in payloads} - self.refuse


def lead(i, email, company="", title="VP RevOps", region="NA", emp=300, src="demo_request", at=None):
    return f"{i},{email},F,L,{company},{title},{region},{emp},{src},{at or f'2026-11-01T00:{int(i[1:]):02}:00Z'}\n"


class Case(unittest.TestCase):
    def setUp(self):
        self.conn = psycopg.connect(pipeline.DSN)
        self.schema = "t_" + uuid.uuid4().hex[:10]
        self.conn.execute(f"CREATE SCHEMA {self.schema}")
        self.conn.execute(f"SET search_path TO {self.schema}")
        self.conn.commit()
        self.dir = tempfile.TemporaryDirectory()
        self.crm = Fake()

    def tearDown(self):
        self.conn.rollback()
        self.conn.execute(f"DROP SCHEMA {self.schema} CASCADE")
        self.conn.commit()
        self.conn.close()
        self.dir.cleanup()

    def go(self, leads, accts="", reps="r1,A,NA,mid,true\nr2,B,NA,mid,true\n", crm=None):
        for n, head, body in (("reps", REPS, reps), ("accounts", ACCT, accts), ("leads", LEAD, leads)):
            (Path(self.dir.name) / f"{n}.csv").write_text(head + body)
        return pipeline.run(self.conn, self.dir.name, crm or self.crm)

    def one(self, sql, *a):
        return self.conn.execute(sql, a).fetchone()

    def route(self, i):
        return self.one("SELECT owner_id, queue, reason FROM lead_route WHERE lead_id = %s", i)

    def method(self, i):
        return self.one("SELECT method, account_id FROM lead_match WHERE lead_id = %s", i)


class Dedupe(Case):
    def test_plus_tag_case_and_spaces_are_one_person(self):
        r = self.go(lead("L1", "ana@x.example") + lead("L2", "ANA@x.example") + lead("L3", " ana+demo@x.example"))
        self.assertEqual((r["duplicates"], r["crm_written"]), (2, 1))

    def test_earliest_lead_survives(self):
        self.go(lead("L1", "a@x.example", at="2026-11-05T00:00:00Z") + lead("L2", "a@x.example", at="2026-11-01T00:00:00Z"))
        self.assertEqual(self.one("SELECT duplicate_of FROM leads WHERE lead_id='L1'")[0], "L2")

    def test_bad_email_is_kept_but_never_routed(self):
        r = self.go(lead("L1", "nope"))
        self.assertEqual((r["bad_email"], r["crm_written"]), (1, 0))


class Match(Case):
    ACC = "a1,Alder Inc,alder.example,alder-eu.example,300,NA,sw,r1\n"

    def test_domain_alt_domain_and_name(self):
        self.go(lead("L1", "a@alder.example") + lead("L2", "b@alder-eu.example") + lead("L3", "c@freemail.example", "ALDER LLC"), self.ACC)
        self.assertEqual([self.method(i) for i in ("L1", "L2", "L3")], [("domain", "a1"), ("domain", "a1"), ("name", "a1")])

    def test_free_mail_domain_on_an_account_is_ignored(self):
        self.go(lead("L1", "x@gmail.com"), "a1,Alder,gmail.com,,300,NA,sw,r1\n")
        self.assertEqual(self.method("L1")[0], "none")

    def test_same_name_twice_goes_to_review(self):
        self.go(lead("L1", "x@freemail.example", "Alder"), self.ACC + "a2,Alder LLC,alder2.example,,300,NA,sw,r2\n")
        self.assertEqual(self.route("L1")[:2], (None, "review"))

    def test_domain_on_two_accounts_goes_to_review(self):
        self.go(lead("L1", "x@alder-eu.example"), self.ACC + "a2,Other,other.example,alder-eu.example,300,NA,sw,r2\n")
        self.assertEqual(self.method("L1")[0], "ambiguous")
        self.assertEqual(self.route("L1")[1], "review")


class Score(Case):
    def test_reasons_add_up_to_the_score(self):
        self.go(lead("L1", "x@new.example"))
        score, why = self.one("SELECT score, why FROM lead_score WHERE lead_id='L1'")
        self.assertEqual(score, 100 if score == 100 else sum(int(p.split("(")[1].rstrip(")")) for p in why.split("; ")))

    def test_never_below_zero(self):
        self.go(lead("L1", "x@new.example", title="Student", emp="", src="content"))
        self.assertEqual(self.one("SELECT score FROM lead_score")[0], 0)


class Route(Case):
    def test_account_owner_wins(self):
        self.go(lead("L1", "a@alder.example"), "a1,Alder,alder.example,,300,NA,sw,r2\n")
        self.assertEqual(self.route("L1")[0], "r2")

    def test_inactive_owner_falls_back_to_round_robin(self):
        self.go(lead("L1", "a@alder.example"), "a1,Alder,alder.example,,300,NA,sw,r9\n", "r1,A,NA,mid,true\nr9,Z,NA,mid,false\n")
        self.assertEqual(self.route("L1")[0], "r1")

    def test_round_robin_is_even_across_runs(self):
        first = "".join(lead(f"L{i}", f"p{i}@n{i}.example") for i in range(1, 4))
        self.go(first)
        r = self.go(first + lead("L4", "p4@n4.example"))
        self.assertEqual(r["owners"], {"r1": 2, "r2": 2})

    def test_hiring_a_rep_does_not_move_existing_leads(self):
        leads = "".join(lead(f"L{i}", f"p{i}@n{i}.example") for i in range(1, 6))
        self.go(leads)
        before = self.conn.execute("SELECT lead_id, owner_id FROM lead_route ORDER BY 1").fetchall()
        self.go(leads, reps="r0,N,NA,mid,true\nr1,A,NA,mid,true\nr2,B,NA,mid,true\n")
        self.assertEqual(before, self.conn.execute("SELECT lead_id, owner_id FROM lead_route ORDER BY 1").fetchall())

    def test_rep_leaves_and_leads_move(self):
        leads = lead("L1", "a@n1.example") + lead("L2", "b@n2.example")
        self.go(leads)
        r = self.go(leads, reps="r1,A,NA,mid,true\nr2,B,NA,mid,false\n")
        self.assertEqual(r["owners"], {"r1": 2})

    def test_uncovered_territory_is_reviewed_not_dropped(self):
        self.go(lead("L1", "a@n.example", region="APAC"))
        self.assertEqual(self.route("L1")[1], "review")

    def test_low_score_is_nurture(self):
        self.go(lead("L1", "a@n.example", title="Engineer", emp=10, src="content"))
        self.assertEqual(self.route("L1")[:2], (None, "nurture"))


class Sync(Case):
    LEADS = lead("L1", "a@n1.example") + lead("L2", "b@n2.example")

    def test_second_run_writes_nothing(self):
        self.assertEqual(self.go(self.LEADS)["crm_written"], 2)
        self.assertEqual(self.go(self.LEADS)["crm_written"], 0)
        self.assertEqual(len(self.crm.calls), 1)

    def test_one_change_is_one_write(self):
        self.go(self.LEADS)
        r = self.go(lead("L1", "a@n1.example", title="Student") + lead("L2", "b@n2.example"))
        self.assertEqual(r["crm_written"], 1)

    def test_refused_rows_are_logged_and_retried(self):
        r = self.go(self.LEADS, crm=Fake(refuse=["a@n1.example"]))
        self.assertEqual((r["crm_written"], r["crm_failed"]), (1, 1))
        self.assertEqual(self.one("SELECT count(*) FROM audit_log WHERE action = 'fake:failed'")[0], 1)
        self.assertEqual(self.go(self.LEADS)["crm_written"], 1)

    def test_dry_run_does_not_mark_anything_as_synced_elsewhere(self):
        self.go(self.LEADS, crm=Fake("dry-run"))
        self.assertEqual(self.go(self.LEADS, crm=Fake("hubspot"))["crm_written"], 2)
        self.assertEqual(self.go(self.LEADS, crm=Fake("dry-run"))["crm_written"], 0)

    def test_second_process_is_locked_out_during_sync(self):
        test = self

        class Nosy(Fake):
            def upsert(self, payloads):
                with psycopg.connect(pipeline.DSN) as other:
                    test.got = other.execute("SELECT pg_try_advisory_lock(%s)", (pipeline.LOCK,)).fetchone()[0]
                return super().upsert(payloads)
        self.go(self.LEADS, crm=Nosy())
        self.assertFalse(self.got)


class SalesforceSync(Case):
    """The real Salesforce writer through the whole pipeline, against a fake org."""
    LEADS = Sync.LEADS

    def setUp(self):
        super().setUp()
        self.org = FakeOrg()
        p = patch.object(salesforce.urllib.request, "urlopen", side_effect=self.org)
        p.start()
        self.addCleanup(p.stop)

    def test_run_twice_and_salesforce_has_each_lead_once(self):
        self.assertEqual(self.go(self.LEADS, crm=salesforce.Salesforce(ENV))["crm_written"], 2)
        self.assertEqual(self.go(self.LEADS, crm=salesforce.Salesforce(ENV))["crm_written"], 0)
        self.assertEqual(sorted(self.org.leads), ["a@n1.example", "b@n2.example"])

    def test_refused_record_is_audited_with_the_reason_and_retried(self):
        self.org.reject = {"a@n1.example": "duplicate_rule"}
        r = self.go(self.LEADS, crm=salesforce.Salesforce(ENV))
        self.assertEqual((r["crm_written"], r["crm_failed"]), (1, 1))
        err = self.one("SELECT detail->>'error' FROM audit_log WHERE action = 'salesforce:failed'")[0]
        self.assertTrue(err.startswith("DUPLICATES_DETECTED"))
        self.org.reject = {}
        self.assertEqual(self.go(self.LEADS, crm=salesforce.Salesforce(ENV))["crm_written"], 1)

    def test_run_stopped_by_salesforce_still_audits_what_was_written(self):
        leads = "".join(lead(f"L{i}", f"p{i}@n{i}.example", at=f"2026-11-01T{i // 60:02}:{i % 60:02}:00Z") for i in range(1, 251))
        self.org.fail = {2: 403}
        sf = salesforce.Salesforce(ENV)
        r = self.go(leads, crm=sf)
        self.assertEqual((r["crm_written"], r["crm_failed"]), (200, 50))
        self.assertEqual(sf.fatal, "HTTP 403 on batch 2")
        self.assertEqual(self.one("SELECT count(*) FROM audit_log WHERE action = 'salesforce:create'")[0], 200)
        self.assertEqual(self.one("SELECT count(*) FROM crm_sync WHERE target = 'salesforce'")[0], 200)


def ok(payloads):
    return {"results": [{"properties": {"email": i["id"]}} for i in payloads["inputs"]]}


class HubSpot(unittest.TestCase):
    ROWS = [{"email": f"p{i}@x.example"} for i in range(250)]

    def test_batches_of_100(self):
        with patch.object(hubspot, "_post", side_effect=ok) as m:
            self.assertEqual(len(hubspot.upsert(self.ROWS)), 250)
        self.assertEqual([len(c.args[0]["inputs"]) for c in m.call_args_list], [100, 100, 50])

    def test_one_bad_batch_does_not_lose_the_others(self):
        err = urllib.error.HTTPError(hubspot.URL, 400, "bad", {}, io.BytesIO(b""))
        n = iter([0, 1, 2])
        with patch.object(hubspot, "_post", side_effect=lambda b: (_ for _ in ()).throw(err) if next(n) == 1 else ok(b)):
            self.assertEqual(len(hubspot.upsert(self.ROWS)), 150)

    def test_bad_token_stops_the_run(self):
        err = urllib.error.HTTPError(hubspot.URL, 401, "no", {}, io.BytesIO(b""))
        with patch.object(hubspot, "_post", side_effect=err), self.assertRaises(urllib.error.HTTPError):
            hubspot.upsert(self.ROWS)

    def test_only_allowlisted_properties_are_sent(self):
        with patch.object(hubspot, "_post", side_effect=ok) as m:
            hubspot.upsert([{"email": "a@x.example", "ssn": "123-45-6789"}])
        self.assertEqual(m.call_args.args[0]["inputs"][0]["properties"], {"email": "a@x.example"})

    def test_retries_on_429(self):
        err = urllib.error.HTTPError(hubspot.URL, 429, "slow", {}, io.BytesIO(b""))
        with patch.dict(os.environ, {"HUBSPOT_TOKEN": "x"}), patch.object(hubspot.time, "sleep"), \
             patch.object(hubspot.urllib.request, "urlopen", side_effect=[err, io.BytesIO(b'{"results": []}')]) as m:
            hubspot._post({"inputs": []})
        self.assertEqual(m.call_count, 2)


if __name__ == "__main__":
    unittest.main()
