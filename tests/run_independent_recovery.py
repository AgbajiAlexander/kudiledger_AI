"""Operator entry points for public retention, quorum checking and synthetic reporting."""

import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from tests.admission_crypto import canonical, sha
from tests.conversation_archive_restoration import RestorationAudit, candidate_state
from tests.conversation_cross_host_drill import publish
from tests.conversation_cross_host_recovery import ExternalArchive
from tests.conversation_custody import database
from tests.conversation_cross_host_trust import (
    APPROVAL, TRANSITION, archive_states, require_quorum, root_claim, validated_anchor,
)
from tests.conversation_identity import MAX_DOCUMENT, ZERO, VerificationError, checked_wire, parse, public_key, require, wire
from tests.conversation_independent_retention import RETAIN, RetentionJournal
from tests.conversation_trust_envelope import digest


def path(value):
    result = Path(value)
    require(".." not in result.parts and not any(item.is_symlink() for item in (result, *result.parents)),
            "UNSAFE_PATH")
    return result


def read(value):
    target = path(value)
    require(target.is_file(), "EVIDENCE_UNAVAILABLE")
    with target.open("rb") as stream:
        data = stream.read(MAX_DOCUMENT + 1)
    require(len(data) <= MAX_DOCUMENT, "EVIDENCE_TAMPERED")
    return data


def inputs(args):
    raw = read(args.anchor)
    require(digest(raw) == args.anchor_sha256, "UNTRUSTED_SIGNER")
    anchor = parse(raw)
    validated_anchor(anchor)
    archive = parse(read(args.archive))
    require(set(archive) == {"version", "records"} and archive["version"] == 1, "EVIDENCE_TAMPERED")
    return anchor, archive["records"], archive_states(archive["records"], anchor)[-1]


def retain(args):
    output = path(args.output)
    anchor, records, current = inputs(args)
    owner = public_key(read(args.retainer_public).hex())
    require(digest(owner) == args.retainer_sha256, "UNTRUSTED_SIGNER")
    journal = RetentionJournal(path(args.store), anchor, args.identity, owner, path(args.own_signing_key))
    if not journal.path.exists():
        require(args.expected == ZERO, "EXTERNAL_WITNESS_UNAVAILABLE")
        journal.initialize()
    restoration = None
    if args.restoration_audit:
        restoration = RestorationAudit(path(args.restoration_audit), anchor, None, None)
    event = journal.retain(records, current.head, args.expected,
                           restoration=restoration, audit_head=args.audit_head)
    publish(output, canonical(event))
    return {"status": "RETAINED", "head": sha(event), "domain": anchor["domain"]}


def restoration(args):
    anchor, _, current = inputs(args)
    candidate = ExternalArchive(path(args.candidate), anchor, None, None)
    backed_up, snapshot = candidate_state(candidate, current.head)
    own_key = path(args.own_signing_key) if args.command == "record-restoration" else None
    audit = RestorationAudit(path(args.audit_store), anchor, own_key, lambda: datetime.now(timezone.utc))
    approval = parse(read(args.approval))
    claim = audit._verify_approval(approval)
    require(claim["trusted"] == current.head and claim["backup"] == snapshot
            and claim["epoch"] == len(backed_up.epochs)
            and all(claim[item] == current.vector[item] for item in ("registry", "witness", "custody", "audit")),
            "TRUST_RECOVERY_REQUIRED")
    if args.command == "record-restoration":
        output = path(args.output)
        if not audit.path.exists():
            require(args.expected == ZERO, "AUDIT_HEAD_CONFLICT")
            audit.initialize()
        event = audit.append(approval, args.expected)
        publish(output, canonical(event))
        return {"status": "RESTORATION_RETAINED", "head": sha(event), "domain": anchor["domain"]}
    public = public_key(read(args.retainer_public).hex())
    raw = read(args.retention)
    require(public not in validated_anchor(anchor)
            and digest(public) == args.retainer_sha256 and digest(raw) == args.retention_sha256,
            "UNTRUSTED_SIGNER")
    # The independently pinned receipt, not the writable audit database, supplies the current head.
    retained = checked_wire(parse(raw), public, RETAIN)
    vector = retained["commitments"]
    require(retained["version"] == 1 and retained["result"] == "EXTERNALLY_ACCEPTED"
            and retained["retainer"] == args.retainer_identity and retained["signer"] == digest(public)
            and retained["domain"] == anchor["domain"] and retained["sources"] == anchor["sources"]
            and vector["archive"] == current.head and vector["epoch"] == len(current.epochs)
            and all(vector[item] == value for item, value in current.vector.items()),
            "TRUST_HEAD_STALE")
    with database(audit.path) as db:
        head, records = audit._history(db)
        require(head == vector["restoration"] and head != ZERO
                and any(event["body"]["approval"] == approval for event in records), "AUDIT_HEAD_CONFLICT")
    return {"status": "STAGED_RESTORATION_VERIFIED", "head": head, "domain": anchor["domain"]}


def quorum(args):
    anchor, _, current = inputs(args)
    require(current.phase == "declared", TRANSITION)
    if args.command == "request-root":
        claim = root_claim(current, anchor, current.incident, public_key(read(args.replacement_public).hex()))
        publish(path(args.output), canonical(claim))
        return {"status": "REQUESTED", "head": current.head, "request": sha(claim), "domain": anchor["domain"]}
    claim = parse(read(args.claim))
    require(claim == root_claim(current, anchor, current.incident, public_key(claim["replacement"])), TRANSITION)
    if args.command == "approve-root":
        require(args.identity in anchor["approvers"] and args.identity not in current.disabled,
                "RECOVERY_QUORUM_UNAVAILABLE")
        signed = wire(path(args.own_signing_key), APPROVAL, claim)
        checked_wire(signed, public_key(anchor["approvers"][args.identity]), APPROVAL)
        publish(path(args.output), canonical({"identity": args.identity, "signature": signed["signature"]}))
        return {"status": "APPROVAL_SIGNED", "request": sha(claim), "domain": anchor["domain"]}
    require(len(args.approval) <= 3, "RECOVERY_QUORUM_UNAVAILABLE")
    approvals = [parse(read(item)) for item in args.approval]
    require_quorum(approvals, claim, anchor, current.disabled, APPROVAL)
    return {"status": "QUORUM_VERIFIED", "request": sha(claim), "approvals": len(approvals),
            "domain": anchor["domain"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    output = commands.add_parser("report")
    output.add_argument("--output", required=True)
    signoff = commands.add_parser("review-signoff")
    for field in ("report", "trust", "trust-sha256"):
        signoff.add_argument("--" + field, required=True)
    signoff.add_argument("--signoffs")
    signoff.add_argument("--signoff-head")
    builder = commands.add_parser("build-manifest", help="Assemble a public exercise inventory")
    for field in ("report", "trust", "observations", "signoff-head", "output"):
        builder.add_argument("--" + field, required=True)
    manifest = commands.add_parser("review-manifest", help="Verify an externally pinned exercise inventory")
    for field in ("manifest", "manifest-sha256", "report", "trust", "trust-sha256", "signoff-head"):
        manifest.add_argument("--" + field, required=True)
    manifest.add_argument("--signoffs")
    manifest.add_argument("--execution-records", help="Check 19 stage and 10 probe record commitments. Audit files and provenance require separate review.")
    for name in ("retain", "request-root", "approve-root", "verify-quorum", "record-restoration", "check-restoration"):
        command = commands.add_parser(name)
        for item in ("archive", "anchor", "anchor-sha256"):
            command.add_argument("--" + item, required=True)
        if name in {"record-restoration", "check-restoration"}:
            for field in ("candidate", "audit-store", "approval"):
                command.add_argument("--" + field, required=True)
            fields = (("expected", "own-signing-key", "output") if name == "record-restoration" else
                      ("retainer-public", "retainer-sha256", "retainer-identity", "retention", "retention-sha256"))
            for field in fields:
                command.add_argument("--" + field, required=True)
            continue
        if name in {"retain", "approve-root"}:
            for item in ("identity", "own-signing-key", "output"):
                command.add_argument("--" + item, required=True)
        if name == "retain":
            for item in ("store", "retainer-public", "retainer-sha256", "expected"):
                command.add_argument("--" + item, required=True)
            command.add_argument("--restoration-audit")
            command.add_argument("--audit-head", default=ZERO)
        elif name == "request-root":
            command.add_argument("--replacement-public", required=True)
            command.add_argument("--output", required=True)
        else:
            command.add_argument("--claim", required=True)
            if name == "verify-quorum":
                command.add_argument("--approval", action="append", default=[])
    args = parser.parse_args()
    try:
        if args.command == "report":
            from tests.conversation_recovery_exercise import exercise

            target = path(args.output)
            require(not target.exists(), "CONFLICTING_OUTPUT")
            result = exercise()
            raw = canonical(result)
            require(len(raw) <= MAX_DOCUMENT, "EVIDENCE_TAMPERED")
            publish(target, raw)
            result = {"status": "EXERCISE_COMPLETE", "report": digest(raw),
                      "cross_host": "NOT_VERIFIED", "domain": result["report"]["domain"]}
        elif args.command == "build-manifest":
            from tests.conversation_exercise_manifest import build

            target = path(args.output)
            require(not target.exists(), "CONFLICTING_OUTPUT")
            inventory = build(read(args.report), read(args.trust), parse(read(args.observations)), args.signoff_head)
            raw = canonical(inventory)
            require(len(raw) <= MAX_DOCUMENT, "MANIFEST_INVALID")
            publish(target, raw)
            result = {"status": "INVENTORY_WRITTEN", "manifest": digest(raw),
                      "observation_head": sha({key: value for key, value in inventory.items()
                                               if key != "signoff_head"})}
        elif args.command in {"review-signoff", "review-manifest"}:
            from tests.conversation_admin_signoff import review

            entries = parse(read(args.signoffs)) if args.signoffs else {"version": 1, "records": []}
            require(set(entries) == {"version", "records"} and entries["version"] == 1, "SIGNOFF_CONFLICT")
            if args.command == "review-manifest":
                from tests.conversation_exercise_manifest import accept

                manifest_raw, report_raw = read(args.manifest), read(args.report)
                result = accept(manifest_raw, args.manifest_sha256, report_raw, read(args.trust),
                                args.trust_sha256, entries["records"], args.signoff_head)
                if args.execution_records:
                    from tests.conversation_execution_records import verify_records

                    result.update(verify_records(parse(manifest_raw), parse(report_raw),
                                                 parse(read(args.execution_records))))
                else:
                    result["observation_records"] = "NOT_VERIFIED"
            else:
                result = review(read(args.report), read(args.trust), args.trust_sha256,
                                records=entries["records"], signoff_head=args.signoff_head)
        elif args.command in {"record-restoration", "check-restoration"}:
            result = restoration(args)
        else:
            result = retain(args) if args.command == "retain" else quorum(args)
    except VerificationError as error:
        print(json.dumps({"status": str(error)}))
        return 1
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, IndexError):
        print(json.dumps({"status": "EXERCISE_UNAVAILABLE"}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
