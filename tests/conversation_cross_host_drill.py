"""Optional manual transfer drill. Each command runs on its own disposable host."""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from tests.admission_crypto import canonical
from tests.conversation_cross_host_recovery import ExternalArchive, Observer
from tests.conversation_cross_host_trust import validated_anchor
from tests.conversation_identity import ZERO, VerificationError, parse, public_key, require
from tests.conversation_trust_envelope import digest
from tests.verify_conversation_evidence import bounded_read


def publish(path, raw):
    try:
        with path.open("xb") as output:
            output.write(raw)
    except FileExistsError:
        require(bounded_read(path) == raw, "CONFLICTING_OUTPUT")


def prepare(archive_key, output, approvers=()):
    # The producer fixture holds no private key corresponding to the supplied archive key.
    from tests.test_conversation_cross_host_recovery import TestCrossHostRootRecovery

    fixture = TestCrossHostRootRecovery()
    try:
        fixture.setUp()
        anchor = {**fixture.anchor, "archive": public_key(bounded_read(archive_key).hex()).hex(), "head": ZERO}
        if approvers:
            require(len(approvers) == 3, "RECOVERY_QUORUM_UNAVAILABLE")
            anchors = {identity: public_key(bounded_read(path).hex()).hex() for identity, path in approvers}
            anchor = {**anchor, "approvers": anchors}
        validated_anchor(anchor)
        observer = Observer(fixture.observer.private, anchor, fixture.environment.continuity,
                            fixture.environment.emergency, lambda: fixture.now)
        observation = observer.checkpoint(fixture.policy)
        package = fixture.fx.export(fixture.environment.grant, fixture.environment.ack)
        output.mkdir(exist_ok=True)
        for name, raw in (("bootstrap.json", canonical(anchor)), ("observation.json", canonical(observation)),
                          ("policy.json", canonical(fixture.policy)), ("package.json", package)):
            publish(output / name, raw)
        return {"status": "PREPARED", "bootstrap_sha256": digest(canonical(anchor))}
    finally:
        fixture.doCleanups()


def receive(store, anchor_input, pin, observation_input, private, output):
    raw = bounded_read(anchor_input)
    require(digest(raw) == pin, "UNTRUSTED_SIGNER")
    anchor = parse(raw)
    validated_anchor(anchor)
    observation = parse(bounded_read(observation_input))
    archive = ExternalArchive(store, anchor, private, lambda: datetime.now(timezone.utc))
    if not store.exists():
        require(anchor["head"] == ZERO, "EXTERNAL_WITNESS_UNAVAILABLE")
        archive.initialize()
    record = archive.append(observation, anchor["head"])
    latest = {**anchor, "head": digest(canonical(record))}
    archive.current(latest["head"])
    output.mkdir(exist_ok=True)
    publish(output / "archive.json", canonical({"version": 1, "records": archive.records()}))
    publish(output / "anchor.json", canonical(latest))
    return {"status": "ACCEPTED", "anchor_sha256": digest(canonical(latest))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    producer = commands.add_parser("prepare")
    producer.add_argument("--archive-public", type=Path, required=True)
    producer.add_argument("--output", type=Path, required=True)
    producer.add_argument("--approver", action="append", nargs=2, default=[], metavar=("IDENTITY", "PUBLIC_DER"))
    custodian = commands.add_parser("receive")
    for name in ("store", "anchor", "observation", "archive-private", "output"):
        custodian.add_argument("--" + name, type=Path, required=True)
    custodian.add_argument("--anchor-sha256", required=True)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            result = prepare(args.archive_public, args.output, args.approver)
        else:
            result = receive(args.store, args.anchor, args.anchor_sha256, args.observation,
                             args.archive_private, args.output)
    except VerificationError as error:
        print(json.dumps({"status": str(error)}))
        return 1
    except (OSError, TypeError, KeyError, ValueError, IndexError):
        print(json.dumps({"status": "TRANSFER_REJECTED"}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
