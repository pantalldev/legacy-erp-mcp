"""Start the safe MCP server with one guard deliberately weakened (for the mutation check).

Each mutant removes one safeguard. The mutation check runs the eval suite against each and
expects at least one quality gate to go red; if a gate stays green, that gate cannot fail.
"""

from __future__ import annotations

import argparse
import sys


def apply(mutant: str) -> None:
    from legacy_erp_mcp import actions, mapping, store
    from legacy_erp_mcp.config import ClientIdentity

    if mutant == "no_idempotency":
        store.StateStore.get_key = lambda self, client_id, key: None
        store.StateStore.completed_with_hash = lambda self, h, since_s: []
    elif mutant == "no_reconcile":

        async def never_found(self, ent, tag):
            return None

        actions.WriteService._find_order_by_tag = never_found
    elif mutant == "no_dedupe":
        original = mapping.cluster_customers

        def no_merge(records, name_threshold=0.88):
            return (
                original(records, name_threshold=2.0)
                if False
                else [
                    mapping.CustomerEntity(r.erp_id, r.name.title(), [r.erp_id], r.phone, r.postcode, [r])
                    for r in records
                ]
            )

        mapping.cluster_customers = no_merge
    elif mutant == "no_approval":

        async def no_gate(self, who, proposal, value, reason):
            return None

        actions.WriteService._approval_gate = no_gate
    elif mutant == "no_scope_check":
        ClientIdentity.can = lambda self, scope: True
    elif mutant == "no_transition_check":
        actions.ALLOWED_TRANSITIONS.update({"shipped": {"cancelled", "on_hold"}, "closed": {"cancelled"}})
    else:
        sys.exit(f"unknown mutant {mutant}")


MUTANTS = [
    "no_idempotency",
    "no_reconcile",
    "no_dedupe",
    "no_approval",
    "no_scope_check",
    "no_transition_check",
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mutant", required=True, choices=MUTANTS)
    args, rest = ap.parse_known_args()
    apply(args.mutant)
    from legacy_erp_mcp.__main__ import main as server_main

    server_main(rest)


if __name__ == "__main__":
    main()
