CREATE OR REPLACE FUNCTION company_key(t text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT trim(regexp_replace(regexp_replace(lower(coalesce(t, '')), '[^a-z0-9 ]', '', 'g'),
                             '\m(inc|llc|ltd|corp|corporation|co|company|gmbh)\M', '', 'g'))
$$;

DELETE FROM lead_match;

WITH live AS (
  SELECT lead_id, split_part(email_key, '@', 2) AS domain, company_key(company) AS ckey
  FROM leads WHERE duplicate_of IS NULL AND invalid_reason IS NULL
), domains AS (
  SELECT account_id, domain FROM accounts
  UNION SELECT account_id, trim(d) FROM accounts, unnest(string_to_array(alt_domains, '|')) d WHERE trim(d) <> ''
), by_domain AS (
  -- Free mail never matches an account, whatever domain someone typed on the account record.
  SELECT l.lead_id, min(d.account_id) AS account_id, count(*) AS n FROM live l JOIN domains d USING (domain)
  WHERE l.domain NOT IN ('gmail.com', 'outlook.com', 'yahoo.com', 'hotmail.com', 'icloud.com', 'freemail.example')
  GROUP BY l.lead_id
), by_name AS (
  SELECT l.lead_id, min(a.account_id) AS account_id, count(*) AS n
  FROM live l JOIN accounts a ON company_key(a.name) = l.ckey
  WHERE l.ckey <> '' GROUP BY l.lead_id
)
INSERT INTO lead_match
SELECT l.lead_id,
       CASE WHEN d.n = 1 THEN d.account_id WHEN d.n IS NULL AND n.n = 1 THEN n.account_id END,
       CASE WHEN d.n = 1 THEN 'domain' WHEN d.n > 1 THEN 'ambiguous' WHEN n.n = 1 THEN 'name' WHEN n.n > 1 THEN 'ambiguous' ELSE 'none' END
FROM live l LEFT JOIN by_domain d USING (lead_id) LEFT JOIN by_name n USING (lead_id);
