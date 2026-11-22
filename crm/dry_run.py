"""Writes nothing anywhere. Prints what would have been sent."""

NAME = "dry-run"


def upsert(payloads):
    for p in payloads[:5]:
        print(f"  would upsert {p['email']:<34} owner={p['lead_owner'] or '-':<8} queue={p['lead_queue']:<8} score={p['lead_score']}")
    if len(payloads) > 5:
        print(f"  ... and {len(payloads) - 5} more")
    return {p["email"] for p in payloads}
