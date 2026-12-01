"""Verify a redacted synthetic evidence package offline."""

import argparse
import json
from pathlib import Path

from tests.conversation_identity import MAX_DOCUMENT, VerificationError
from tests.conversation_offline_evidence import verify
from tests.conversation_trust_envelope import authenticated_policy


def bounded_read(path):
    with Path(path).open("rb") as source:
        return source.read(MAX_DOCUMENT + 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package")
    parser.add_argument("--trust", required=True)
    parser.add_argument("--trust-sha256")
    parser.add_argument("--trust-envelope")
    parser.add_argument("--trust-anchor")
    parser.add_argument("--trust-anchor-sha256")
    args = parser.parse_args()
    try:
        policy = bounded_read(args.trust)
        envelope = (args.trust_envelope, args.trust_anchor, args.trust_anchor_sha256)
        if any(envelope):
            if not all(envelope) or args.trust_sha256:
                parser.error("Supply one complete trust method")
            pin = authenticated_policy(policy, bounded_read(envelope[0]), bounded_read(envelope[1]), envelope[2])
        elif args.trust_sha256:
            pin = args.trust_sha256
        else:
            parser.error("Independent trust is required")
        result = verify(bounded_read(args.package), policy, pin)
        print(json.dumps(result.document(), sort_keys=True))
        return 0 if result.status == "VERIFIED" else 1
    except VerificationError as error:
        print(json.dumps({"status": str(error)}))
        return 1
    except (ValueError, TypeError, KeyError, AttributeError):
        print(json.dumps({"status": "UNTRUSTED_ENVELOPE"}))
        return 1
    except OSError:
        print(json.dumps({"status": "EVIDENCE_UNAVAILABLE"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
