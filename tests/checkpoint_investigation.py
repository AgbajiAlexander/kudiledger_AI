"""Read-only synthetic incident classification. No repair or admission authority."""

import json
import sqlite3

from tests.checkpoint_custody import CustodyRejected, verify_history, verify_receipt
from tests.durable_admission_journal import GENESIS, TrustRejected, _connect, sha


UNRESOLVED = {"CONSUMED", "RESTORING", "PUBLISHED", "OUTCOME_UNKNOWN"}


def investigate(registry):
    report = {"journal_id": registry.journal_id, "local": None, "trusted_custody": None,
              "last_common": None, "consumed": [], "unresolved": [],
              "journal_integrity": "unverified", "custody_integrity": "unverified",
              "incident_disposition_ref": None}

    def result(category):
        report["classification"] = category
        report["disposition"] = ("retain_evidence_no_automatic_action" if category == "CONSISTENT"
                                 else "freeze_quarantine_preserve_and_seek_independent_approval")
        return report

    try:
        with registry.custody._connect(readonly=True) as db:
            db.execute("BEGIN")
            records, witness = registry.custody._material(db)
        report["trusted_custody"] = witness
        if not records:
            return result("MISSING_EVIDENCE")
        last = verify_receipt(records[-1], registry.custody.trust)
        candidate = [last["sequence"], last["head"], sha(json.loads(records[-1]))]
        statements = verify_history(records, registry.custody.trust, candidate)
        if candidate != witness:
            report["custody_integrity"] = "signed_but_unanchored"
            return result("CUSTODY_ROLLBACK" if candidate[0] < witness[0] else "CONFLICTING_HISTORY")
        report["custody_integrity"] = "verified"
        report["consumed"] = [{key: item[key] for key in ("case_commitment", "approval_commitment")}
                              for item in statements if item["state"] == "CONSUMED"]
        accepted_states = {item["operation_commitment"]: item["state"] for item in statements}
        report["unresolved"] = sorted(op for op, state in accepted_states.items() if state in UNRESOLVED)
        registry._paths()
        with _connect(registry.journal, readonly=True) as db:
            db.execute("BEGIN")
            _, events, local, _ = registry._history(db)
        report["local"] = local[2:]
        report["journal_integrity"] = "verified_internal_chain"
    except FileNotFoundError:
        return result("MISSING_EVIDENCE")
    except (TrustRejected, CustodyRejected) as error:
        if str(error) in {"checkpoint_or_journal_unavailable", "missing_custody_witness", "custody_storage_unavailable"}:
            return result("MISSING_EVIDENCE")
        return result("CONFLICTING_HISTORY")
    except (OSError, sqlite3.Error):
        return result("MISSING_EVIDENCE")
    except (ValueError, TypeError):
        return result("CONFLICTING_HISTORY")

    local_heads = {0: GENESIS, **{row[0]: row[-1] for row in events}}
    common = [item for item in statements if local_heads.get(item["sequence"]) == item["head"]]
    report["last_common"] = [common[-1]["sequence"], common[-1]["head"]]
    if local[2:] == witness[:2]:
        return result("UNKNOWN_OUTCOME" if report["unresolved"] else "CONSISTENT")
    if report["last_common"] == witness[:2] and local[2] > witness[0]:
        return result("JOURNAL_AHEAD")
    if report["last_common"] == local[2:] and local[2] < witness[0]:
        return result("CHECKPOINT_AHEAD" if common[-1] == statements[-2] else "JOURNAL_ROLLBACK")
    return result("CONFLICTING_HISTORY")
