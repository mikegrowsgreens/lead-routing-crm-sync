-- A lead that already has a rep keeps that rep, unless the rep has gone inactive.
DELETE FROM lead_route r USING leads l WHERE l.lead_id = r.lead_id AND (l.duplicate_of IS NOT NULL OR l.invalid_reason IS NOT NULL);
DELETE FROM lead_route r USING reps p WHERE p.rep_id = r.owner_id AND NOT p.active;
DELETE FROM lead_route WHERE queue <> 'rep';

-- 1. Two accounts share the name or domain: a person decides.
INSERT INTO lead_route (lead_id, queue, reason)
SELECT lead_id, 'review', 'matches more than one account' FROM lead_match WHERE method = 'ambiguous'
ON CONFLICT DO NOTHING;

-- 2. Below the line: nurture. Nobody gets pinged.
INSERT INTO lead_route (lead_id, queue, reason)
SELECT lead_id, 'nurture', 'score ' || score || ' is under 30' FROM lead_score WHERE score < 30
ON CONFLICT DO NOTHING;

-- 3. Known account with an active owner: owner gets it.
INSERT INTO lead_route (lead_id, owner_id, queue, reason)
SELECT m.lead_id, a.owner_id, 'rep', 'owns ' || a.name
FROM lead_match m JOIN accounts a USING (account_id) JOIN reps p ON p.rep_id = a.owner_id AND p.active
ON CONFLICT DO NOTHING;

-- 4. Everyone else: round robin inside territory + segment, continuing from where the pool left off.
WITH pend AS (
  SELECT l.lead_id, l.created_at, s.score,
         coalesce(a.region, l.region) || '/' ||
         CASE WHEN coalesce(a.employees, l.employees, 0) >= 200 THEN 'mid' ELSE 'smb' END AS pool
  FROM lead_score s JOIN leads l USING (lead_id) JOIN lead_match m USING (lead_id)
  LEFT JOIN accounts a ON a.account_id = m.account_id
  WHERE NOT EXISTS (SELECT 1 FROM lead_route r WHERE r.lead_id = l.lead_id)
), members AS (
  SELECT rep_id, territory || '/' || segment AS pool,
         row_number() OVER (PARTITION BY territory, segment ORDER BY rep_id) - 1 AS slot,
         count(*) OVER (PARTITION BY territory, segment) AS size
  FROM reps WHERE active
), used AS (
  SELECT pool, count(*) AS n FROM lead_route WHERE pool IS NOT NULL GROUP BY pool
), queued AS (
  SELECT p.*, row_number() OVER (PARTITION BY p.pool ORDER BY p.score DESC, p.created_at, p.lead_id) - 1 + coalesce(u.n, 0) AS pos
  FROM pend p LEFT JOIN used u USING (pool)
)
INSERT INTO lead_route (lead_id, owner_id, queue, reason, pool)
SELECT q.lead_id, m.rep_id, 'rep', 'round robin in ' || q.pool, q.pool
FROM queued q JOIN members m ON m.pool = q.pool AND m.slot = q.pos % m.size;

-- 5. No pool covers it: review, never dropped.
INSERT INTO lead_route (lead_id, queue, reason)
SELECT s.lead_id, 'review', 'no active rep covers this territory and segment' FROM lead_score s
ON CONFLICT DO NOTHING;
