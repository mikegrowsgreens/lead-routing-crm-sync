"""Builds lead-routing.workflow.json from sql/, so the n8n version can't drift from the SQL."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PG = {"postgres": {"id": "REPLACE_ME", "name": "Routing Postgres"}}
HS = {"httpHeaderAuth": {"id": "REPLACE_ME", "name": "HubSpot token"}}
CHANGED = """WITH p AS (
  SELECT l.lead_id, jsonb_build_object('email', l.email_key, 'firstname', coalesce(l.first_name, ''), 'lastname', coalesce(l.last_name, ''),
    'company', coalesce(l.company, ''), 'lead_owner', coalesce(r.owner_id, ''), 'lead_queue', r.queue, 'lead_score', s.score::text,
    'lead_why', s.why || ' | ' || r.reason) AS payload
  FROM lead_route r JOIN leads l USING (lead_id) JOIN lead_score s USING (lead_id)
)
SELECT p.lead_id, p.payload, md5(p.payload::text) AS payload_hash FROM p
LEFT JOIN crm_sync c ON c.lead_id = p.lead_id AND c.target = 'n8n'
WHERE c.payload_hash IS DISTINCT FROM md5(p.payload::text)"""
MARK = """WITH done AS (
  SELECT * FROM jsonb_to_recordset($1::jsonb) AS d(lead_id text, payload_hash text, payload jsonb)
), logged AS (
  INSERT INTO audit_log (lead_id, action, detail) SELECT lead_id, 'n8n:upsert', payload FROM done
)
INSERT INTO crm_sync (lead_id, target, payload_hash) SELECT lead_id, 'n8n', payload_hash FROM done
ON CONFLICT (lead_id, target) DO UPDATE SET payload_hash = EXCLUDED.payload_hash, synced_at = now()"""
BUNDLE = """const rows = $input.all().map(i => i.json);
return [{ json: { rows, body: { inputs: rows.map(r => ({ idProperty: 'email', id: r.payload.email, properties: r.payload })) } } }];"""
CONFIRM = """// Only rows HubSpot confirmed get marked. The rest retry on the next run.
const sent = $('Build HubSpot batch').item.json.rows;
const ok = new Set(($json.results || []).map(r => (r.properties?.email || '').toLowerCase()));
return [{ json: { done: JSON.stringify(sent.filter(r => ok.has(r.payload.email))) } }];"""


def node(name, kind, ver, x, params, y=300, **kw):
    return {"id": name.lower().replace(" ", "-"), "name": name, "type": f"n8n-nodes-base.{kind}", "typeVersion": ver,
            "position": [x, y], "parameters": params, **kw}


def pg(name, x, q, **opt):
    return node(name, "postgres", 2.6, x, {"operation": "executeQuery", "query": q, "options": opt}, credentials=PG)


sql = "\n\n".join((ROOT / "sql" / f).read_text() for f in ("02_dedupe.sql", "03_match.sql", "04_score.sql", "05_route.sql"))
nodes = [
    node("Every 15 minutes", "scheduleTrigger", 1.2, 0, {"rule": {"interval": [{"field": "minutes", "minutesInterval": 15}]}}),
    pg("Dedupe match score route", 220, sql, queryBatching="transaction"),
    pg("Leads that changed", 440, CHANGED),
    node("Batches of 100", "splitInBatches", 3, 660, {"batchSize": 100, "options": {}}),
    node("Build HubSpot batch", "code", 2, 880, {"jsCode": BUNDLE}),
    node("Upsert contacts", "httpRequest", 4.2, 1100, {
        "method": "POST", "url": "https://api.hubapi.com/crm/v3/objects/contacts/batch/upsert",
        "authentication": "genericCredentialType", "genericAuthType": "httpHeaderAuth", "sendBody": True,
        "specifyBody": "json", "jsonBody": "={{ JSON.stringify($json.body) }}", "options": {}},
        credentials=HS, retryOnFail=True, maxTries=4, waitBetweenTries=5000, onError="continueRegularOutput"),
    node("Keep confirmed rows", "code", 2, 1320, {"jsCode": CONFIRM}),
    pg("Mark synced and audit", 1540, MARK, queryReplacement="={{ [$json.done] }}"),
]
order = [n["name"] for n in nodes]
conn = {a: {"main": [[{"node": b, "type": "main", "index": 0}]]} for a, b in zip(order, order[1:])}
conn["Batches of 100"] = {"main": [[], [{"node": "Build HubSpot batch", "type": "main", "index": 0}]]}
conn["Mark synced and audit"] = {"main": [[{"node": "Batches of 100", "type": "main", "index": 0}]]}
nodes[-1]["alwaysOutputData"] = True
nodes[1]["alwaysOutputData"] = True
(Path(__file__).parent / "lead-routing.workflow.json").write_text(json.dumps(
    {"id": "leadroutingdemo1", "name": "Lead routing to HubSpot", "nodes": nodes, "connections": conn, "active": False, "settings": {"executionOrder": "v1"}}, indent=1) + "\n")
