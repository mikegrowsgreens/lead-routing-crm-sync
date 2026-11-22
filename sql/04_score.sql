DELETE FROM lead_score;

WITH f AS (
  SELECT l.lead_id, lower(coalesce(l.title, '')) AS title, coalesce(l.source, '') AS source,
         coalesce(a.employees, l.employees) AS employees, m.method
  FROM leads l JOIN lead_match m USING (lead_id) LEFT JOIN accounts a ON a.account_id = m.account_id
), hits AS (
  SELECT f.lead_id, r.points, r.label FROM f JOIN score_rules r ON
       (r.kind = 'title'     AND f.title  ~ r.pattern)
    OR (r.kind = 'source'    AND f.source ~ r.pattern)
    OR (r.kind = 'match'     AND f.method ~ r.pattern)
    OR (r.kind = 'employees' AND f.employees >= r.lo AND (r.hi IS NULL OR f.employees <= r.hi))
)
INSERT INTO lead_score
SELECT f.lead_id, greatest(0, least(100, coalesce(sum(h.points), 0))),
       coalesce(string_agg(h.label || ' (' || to_char(h.points, 'FMSG990') || ')', '; ' ORDER BY h.points DESC, h.label), 'no signals')
FROM f LEFT JOIN hits h USING (lead_id) GROUP BY f.lead_id;
