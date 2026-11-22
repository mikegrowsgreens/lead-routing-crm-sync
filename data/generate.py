"""Made-up accounts, reps and leads. Same seed, same files. Every domain is .example."""
import csv
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

random.seed(7)
D = Path(__file__).parent
A = ["Alder", "Basalt", "Cobalt", "Driftwood", "Ember", "Fathom", "Granite", "Harbor", "Indigo", "Juniper",
     "Kestrel", "Larch", "Mesa", "Nimbus", "Oxbow", "Pinyon", "Quarry", "Ridge", "Slate", "Tamarack"]
B = ["Labs", "Systems", "Logistics", "Analytics"]
FIRST = ["Ana", "Ben", "Cleo", "Dev", "Edie", "Finn", "Gus", "Hana", "Ivo", "June", "Kofi", "Lena", "Milo", "Nia", "Omar", "Pia"]
LAST = ["Abbott", "Brandt", "Castro", "Diaz", "Eriksen", "Fox", "Grant", "Hale", "Ito", "Jones", "Kaur", "Lund"]
TITLES = ["VP Revenue Operations", "RevOps Manager", "Head of Sales", "Sales Operations Analyst", "Account Executive",
          "Marketing Manager", "Data Engineer", "Student", "CRO", "Founder"]


def write(name, rows):
    with open(D / f"{name}.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, rows[0].keys(), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


reps = [dict(rep_id=f"rep_{i:02}", name=f"{FIRST[i]} {LAST[i % 12]}", territory=t, segment=s, active=act)
        for i, (t, s, act) in enumerate([("NA", "mid", True), ("NA", "mid", True), ("NA", "mid", True), ("NA", "smb", True),
                                         ("NA", "smb", True), ("EMEA", "mid", True), ("EMEA", "smb", True), ("NA", "mid", False)])]
accts = []
for i in range(40):
    name = f"{A[i % 20]} {B[(i // 20 + i) % 4]}"
    slug = name.lower().replace(" ", "")
    accts.append(dict(account_id=f"acc_{i:03}", name=name + random.choice(["", " Inc", ", LLC"]), domain=f"{slug}.example",
                      alt_domains=f"{slug}-eu.example" if i % 9 == 0 else "", employees=random.choice([30, 90, 240, 700, 1500, 4000]),
                      region=random.choice(["NA", "NA", "EMEA"]), industry=random.choice(["software", "logistics", "fintech"]),
                      owner_id=random.choice(["rep_00", "rep_01", "rep_03", "rep_05", "rep_07", "", "", ""])))
# Two real-life headaches: same company name on two records, and a subsidiary.
accts.append(dict(accts[4], account_id="acc_900", name=accts[4]["name"], domain="ember-west.example", alt_domains="", owner_id=""))
leads, t0 = [], datetime(2026, 11, 1, tzinfo=timezone.utc)
for i in range(110):
    a, f, l = random.choice(accts), random.choice(FIRST), random.choice(LAST)
    kind = random.random()
    dom = a["domain"] if kind < .6 else (a["alt_domains"] or "freemail.example") if kind < .75 else "freemail.example" if kind < .85 else f"newco{i}.example"
    leads.append(dict(lead_id=f"L{i:04}", email=f"{f}.{l}{i}@{dom}".lower(), first_name=f, last_name=l,
                      company=a["name"] if kind < .85 else f"Newco {i}", title=random.choice(TITLES),
                      region=random.choice(["NA", "NA", "NA", "EMEA", "APAC"]), employees=random.choice([20, 80, 300, 900, ""]),
                      source=random.choice(["demo_request", "webinar", "content", "content"]), created_at=(t0 + timedelta(hours=i)).isoformat()))
for j, src in enumerate(random.sample(leads, 10)):
    user, dom = src["email"].split("@")
    leads.append(dict(src, lead_id=f"L{200 + j:04}", email=random.choice([f"{user}+demo@{dom}", src["email"].upper(), f" {src['email']}"]),
                      created_at=(t0 + timedelta(days=9, hours=j)).isoformat()))
leads += [dict(leads[0], lead_id="L0300", email="not-an-email"), dict(leads[1], lead_id="L0301", email="missing@domain")]
write("reps", reps); write("accounts", accts); write("leads", leads)
