"""One writer interface for every CRM.

A writer has a NAME (the crm_sync target) and upsert(payloads) -> the emails the CRM confirmed.
Only confirmed emails get marked as synced; everything else retries next run.
A writer may also fill `errors` (email -> reason) so the audit log says why a row failed.
"""
import os
from typing import Protocol


class Writer(Protocol):
    NAME: str

    def upsert(self, payloads: list[dict]) -> set[str]: ...


CHOICES = ("dry-run", "hubspot", "salesforce")


def get(name: str | None = None) -> Writer:
    """Pick a writer by name, else the CRM env var, else dry-run. Nothing is written unless you ask."""
    name = name or os.environ.get("CRM") or "dry-run"
    if name == "dry-run":
        from crm import dry_run
        return dry_run
    if name == "hubspot":
        from crm import hubspot
        return hubspot
    if name == "salesforce":
        from crm.salesforce import Salesforce
        return Salesforce()
    raise SystemExit(f"unknown CRM {name!r}; pick one of {', '.join(CHOICES)}")
