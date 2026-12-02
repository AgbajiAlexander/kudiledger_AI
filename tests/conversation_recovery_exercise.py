"""Executable local recovery rehearsal. Identity and archive protocol is reused unchanged."""

import platform
import shutil
import subprocess
from uuid import uuid4

from app.conversation.durable import _file_digest
from tests.admission_crypto import canonical, sha
from tests.conversation_archive_restoration import RestorationAudit, prepare_restoration
from tests.conversation_cross_host_trust import QUORUM, RECOVERY_REQUIRED, STALE, TRANSITION, UNAVAILABLE, root_claim
from tests.conversation_identity import ZERO, VerificationError, require
from tests.conversation_independent_retention import RetentionJournal


def exercise():
    from tests.test_conversation_cross_host_recovery import TestCrossHostRootRecovery

    fixture = TestCrossHostRootRecovery()
    try:
        fixture.setUp()
        return _run(fixture)
    finally:
        fixture.doCleanups()


def _run(f):
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], text=True).strip())
    require(len(commit) == 40 and all(c in "0123456789abcdef" for c in commit), "EXERCISE_UNAVAILABLE")
    before = _file_digest(f.ledger)
    f.initial()
    old_policy = f.policy.copy()
    historical = f.fx.export(f.environment.grant, f.environment.ack)
    older = f.path / "earlier.sqlite"
    shutil.copyfile(f.archive.path, older)
    f.fx.change({"action": "tick"})
    f.store(f.observer.checkpoint(f.policy, f.current()))
    retainer_key, retainer_public = f.fx.fx.key("independent-retainer")
    retained = RetentionJournal(f.path / "retention.sqlite", f.anchor, str(uuid4()), retainer_public, retainer_key)
    retained.initialize()
    initial = retained.retain(f.archive.records(), f.head, ZERO)
    scenarios = []

    def record(name, expected, invoke, *, candidate=None, decision="BLOCKED"):
        authoritative = f.head
        epoch = authoritative_epochs()
        try:
            observed = invoke()
        except VerificationError as error:
            observed = str(error)
        scenarios.append({"scenario": name, "expected": expected, "observed": observed,
                          "initial": authoritative, "candidate": candidate, "surviving_pin": authoritative,
                          "epoch": epoch, "authorization": decision if observed == expected else "FAILED",
                          "final": f.head, "ledger_bytes_unchanged": _file_digest(f.ledger) == before,
                          "classification": "VERIFIED_CRYPTOGRAPHIC" if observed == expected else "FAILED"})

    def authoritative_epochs():
        return len(f.current().epochs) if f.archive.path.exists() else initial["body"]["commitments"]["epoch"]

    from tests.conversation_cross_host_recovery import ExternalArchive

    def candidate(path):
        return ExternalArchive(path, f.anchor, f.archive.private, lambda: f.now)

    def propose(path, pin, incident=None):
        return prepare_restoration(f.ceremony, candidate(path), f.policy, pin, incident or str(uuid4()))

    rows = f.archive.records()
    previous = sha(rows[0])
    record("stale_backup", STALE, lambda: propose(older, f.head), candidate=previous)
    corrupt = f.path / "damaged.sqlite"
    corrupt.write_bytes(b"truncated archive")
    record("corrupt_backup", UNAVAILABLE, lambda: propose(corrupt, f.head))
    record("missing_independent_pin", UNAVAILABLE, lambda: propose(older, None), candidate=previous)
    scenarios[-1]["surviving_pin"] = None
    staged = candidate(f.path / "validated.sqlite")
    shutil.copyfile(f.archive.path, staged.path)
    withheld = f.archive.path.with_suffix(".withheld")
    f.archive.path.rename(withheld)
    record("archive_unavailable", UNAVAILABLE, f.declared)
    restorations = RestorationAudit(f.path / "restore.sqlite", f.anchor, f.archive.private, lambda: f.now)
    restorations.initialize()
    restore_id = str(uuid4())
    approval = propose(staged.path, f.head, restore_id)
    restored = restorations.append(approval, ZERO)
    receipt = retained.retain(rows, f.head, sha(initial), restoration=restorations, audit_head=sha(restored))

    def admit():
        commitments = retained.current(sha(receipt))["body"]["commitments"]
        restorations.admit(f.ceremony, staged, f.policy, commitments["archive"], restore_id,
                          commitments["restoration"])
        f.archive = f.ceremony.archive = staged
        return "RESTORED"

    record("authenticated_restoration", "RESTORED", admit, candidate=f.head, decision="AUTHORIZED")
    f.declared()
    current = f.current()
    claim = root_claim(current, f.anchor, current.incident, f.new_public)
    signatures = [f.approval(claim, identity) for identity in list(f.approvers)[:2]]
    record("zero_approvers", QUORUM, lambda: f.ceremony.approve(f.policy, f.head, claim, []))
    record("one_approver", QUORUM, lambda: f.ceremony.approve(f.policy, f.head, claim, signatures[:1]))
    record("duplicate_approval", QUORUM, lambda: f.ceremony.approve(f.policy, f.head, claim, signatures[:1] * 2))
    record("incomplete_transition", TRANSITION, lambda: f.offline(historical, policy=old_policy).status)

    def resume():
        f.store(f.ceremony.approve(f.policy, f.head, claim, signatures))
        f.store(f.activation())
        return f.offline(f.resume()).status

    record("two_approvers_and_root_activation", "TRUST_CONTINUITY_VERIFIED", resume, decision="AUTHORIZED")
    record("historical_offline_evidence", "HISTORICALLY_VERIFIED",
           lambda: f.offline(historical, policy=old_policy, historical=True).status, decision="AUTHORIZED")
    record("older_epoch_backup", STALE, lambda: propose(older, f.head), candidate=previous)
    final = retained.retain(f.archive.records(), f.head, sha(receipt),
                            restoration=restorations, audit_head=sha(restored))
    after = _file_digest(f.ledger)
    financial = after == before
    report = {
        "version": 1, "exercise": str(uuid4()), "commit": commit, "worktree_dirty": dirty,
        "protocols": {"archive": 1, "root_approval": "two-of-three-v1", "incident": 2, "retention": 1},
        "environment": {"system": platform.system(), "runtime": platform.python_version()},
        "roles": ["source_custody", "archive", "independent_retainer", "registry", "approvers", "offline_reviewer"],
        "assumptions": ["synthetic_fixture", "shared_lab_administrator", "independently_provisioned_pins_required"],
        "boundaries": {"signed_evidence": "VERIFIED_CRYPTOGRAPHIC", "administrative_processes": "SIMULATED",
                       "local_os": "NOT_VERIFIED", "cross_host": "NOT_VERIFIED"},
        "domain": f.anchor["domain"], "initial_commitments": initial["body"]["commitments"],
        "scenarios": scenarios, "financial_bytes_unchanged": financial,
        "financial_digest": {"before": before, "after": after},
        "references": {"initial_retention": sha(initial), "restoration": sha(restored),
                       "final_retention": sha(final), "final_archive": f.head},
        "unavailable": ["independently_administered_hosts", "native_windows_uid_enforcement"],
        "risks": ["coordinated_loss_of_all_pins", "permanent_quorum_loss"],
    }
    require(financial and all(row["classification"] != "FAILED" for row in scenarios), RECOVERY_REQUIRED)
    # Canonical rendering and independently signed references bind this run's observations.
    return {"report": report, "evidence": {"retention": [initial, receipt, final], "restoration": restored,
                                          "retainer_public": retainer_public.hex(),
                                          "archive": f.archive.records(), "anchor": f.anchor}}
