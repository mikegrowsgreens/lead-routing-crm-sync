"""A fake Salesforce org that answers urllib requests with the bodies in fixtures/salesforce.json.

Patch urllib.request.urlopen with FakeOrg() and the real writer code runs end to end with no network.
"""
import copy
import io
import json
import re
import urllib.error
import urllib.parse
from pathlib import Path

FX = json.loads((Path(__file__).parent / "fixtures/salesforce.json").read_text())
ENV = {"SF_DOMAIN": "https://demo-org.my.salesforce.com", "SF_CLIENT_ID": "fake-id", "SF_CLIENT_SECRET": "fake-secret"}


def http_error(url, code, body):
    return urllib.error.HTTPError(url, code, "error", {}, io.BytesIO(json.dumps(body).encode()))


class FakeOrg:
    def __init__(self, reject=None, contacts=None, fail=None):
        self.leads = {}                     # Lead_Key__c -> record, as Salesforce stores it
        self.contacts = contacts or {}      # email -> [Contact Id]
        self.contact_writes = []
        self.reject = reject or {}          # email -> fixture name, a per-record error
        self.fail = fail or {}              # nth lead upsert call (1-based) -> HTTP status for the whole request
        self.requests = []
        self.logins = 0
        self.token = None
        self.upserts = 0
        self.revoked = False                # logins work but every token is refused

    def expire(self):
        self.token = "expired"

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        url, method = req.full_url, req.get_method()
        if url.endswith("/services/oauth2/token"):
            form = urllib.parse.parse_qs(req.data.decode())
            if form.get("client_secret") != [ENV["SF_CLIENT_SECRET"]]:
                raise http_error(url, 400, FX["bad_client"])
            self.logins += 1
            self.token = f"tok-{self.logins}"
            return self._ok({**FX["token"], "access_token": self.token})
        if self.revoked or req.get_header("Authorization") != f"Bearer {self.token}":
            raise http_error(url, 401, FX["invalid_session"])
        path = urllib.parse.urlparse(url).path
        if method == "GET" and path.endswith("/query"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["q"][0]
            emails = [re.sub(r"\\(.)", r"\1", m) for m in re.findall(r"'((?:[^'\\]|\\.)*)'", q)]
            recs = [{"attributes": {"type": "Contact"}, "Id": cid, "Email": e}
                    for e in emails for cid in self.contacts.get(e, [])]
            return self._ok({"totalSize": len(recs), "done": True, "records": recs})
        body = json.loads(req.data)
        if method == "PATCH" and path.endswith("/composite/sobjects/Lead/Lead_Key__c"):
            self.upserts += 1
            code = self.fail.get(self.upserts)
            if code:
                raise http_error(url, code, FX["request_limit"] if code == 403 else FX["server_error"])
            out = []
            for rec in body["records"]:
                key = rec["Lead_Key__c"]
                if key in self.reject:
                    out.append(copy.deepcopy(FX[self.reject[key]]))
                    continue
                out.append({**FX["updated" if key in self.leads else "created"]})
                self.leads[key] = rec
            return self._ok(out)
        if method == "PATCH" and path.endswith("/composite/sobjects"):
            self.contact_writes += body["records"]
            return self._ok([dict(FX["contact_updated"], id=r["Id"]) for r in body["records"]])
        raise AssertionError(f"unexpected {method} {url}")

    @staticmethod
    def _ok(body):
        return io.BytesIO(json.dumps(body).encode())
