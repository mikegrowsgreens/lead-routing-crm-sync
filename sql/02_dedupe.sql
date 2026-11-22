-- email_key: lowercased, trimmed, plus-tags removed. ana+demo@x.example and ANA@x.example are one person.
UPDATE leads SET
  email_key = regexp_replace(lower(trim(email)), '\+[^@]*@', '@'),
  invalid_reason = CASE WHEN trim(email) !~* '^[^@\s]+@[^@\s]+\.[^@\s]+$' THEN 'bad email' END,
  duplicate_of = NULL;

-- Keep the earliest lead in each group. First touch wins, so a rerun with newer duplicates never moves the survivor.
WITH ranked AS (
  SELECT lead_id, first_value(lead_id) OVER (PARTITION BY email_key ORDER BY created_at, lead_id) AS keep
  FROM leads WHERE invalid_reason IS NULL
)
UPDATE leads l SET duplicate_of = r.keep FROM ranked r WHERE r.lead_id = l.lead_id AND r.keep <> l.lead_id;
