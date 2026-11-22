CREATE TABLE IF NOT EXISTS reps (
  rep_id text PRIMARY KEY, name text NOT NULL, territory text NOT NULL, segment text NOT NULL,
  active boolean NOT NULL DEFAULT true
);
CREATE TABLE IF NOT EXISTS accounts (
  account_id text PRIMARY KEY, name text NOT NULL, domain text NOT NULL UNIQUE,
  alt_domains text NOT NULL DEFAULT '', employees int, region text, industry text,
  owner_id text REFERENCES reps(rep_id)
);
CREATE TABLE IF NOT EXISTS leads (
  lead_id text PRIMARY KEY, email text NOT NULL, first_name text, last_name text, company text,
  title text, region text, employees int, source text, created_at timestamptz NOT NULL,
  email_key text, duplicate_of text REFERENCES leads(lead_id), invalid_reason text
);
CREATE TABLE IF NOT EXISTS lead_match (
  lead_id text PRIMARY KEY REFERENCES leads(lead_id), account_id text REFERENCES accounts(account_id),
  method text NOT NULL CHECK (method IN ('domain','name','ambiguous','none'))
);
CREATE TABLE IF NOT EXISTS score_rules (
  rule_id text PRIMARY KEY, kind text NOT NULL CHECK (kind IN ('title','source','employees','match')),
  pattern text, lo int, hi int, points int NOT NULL, label text NOT NULL
);
CREATE TABLE IF NOT EXISTS lead_score (
  lead_id text PRIMARY KEY REFERENCES leads(lead_id), score int NOT NULL, why text NOT NULL
);
CREATE TABLE IF NOT EXISTS lead_route (
  lead_id text PRIMARY KEY REFERENCES leads(lead_id), owner_id text REFERENCES reps(rep_id),
  queue text NOT NULL CHECK (queue IN ('rep','nurture','review')), reason text NOT NULL,
  pool text, assigned_at timestamptz NOT NULL DEFAULT now()
);
-- One row per lead per target (dry-run, hubspot, n8n). payload_hash is what makes a rerun a no-op.
CREATE TABLE IF NOT EXISTS crm_sync (
  lead_id text REFERENCES leads(lead_id), target text, payload_hash text NOT NULL,
  synced_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (lead_id, target)
);
CREATE TABLE IF NOT EXISTS audit_log (
  id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), lead_id text, action text NOT NULL, detail jsonb
);

INSERT INTO score_rules VALUES
  ('t_revops', 'title', '(revops|revenue operations|sales op)', NULL, NULL, 30, 'RevOps title'),
  ('t_exec',   'title', '\m(vp|vice president|chief|cro|head)\M', NULL, NULL, 20, 'senior title'),
  ('t_student','title', '(student|intern|seeking)', NULL, NULL, -40, 'not a buyer'),
  ('s_demo',   'source','^demo_request$', NULL, NULL, 30, 'asked for a demo'),
  ('s_web',    'source','^webinar$', NULL, NULL, 10, 'webinar'),
  ('e_mid',    'employees', NULL, 200, 1999, 20, '200-1,999 employees'),
  ('e_small',  'employees', NULL, 50, 199, 10, '50-199 employees'),
  ('e_big',    'employees', NULL, 2000, NULL, 15, '2,000+ employees'),
  ('m_acct',   'match', '^(domain|name)$', NULL, NULL, 10, 'known account')
ON CONFLICT (rule_id) DO NOTHING;
