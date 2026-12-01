"""Verify a redacted synthetic evidence package offline."""

import argparse
import json
from pathlib import Path

from tests.conversation_identity import MAX_DOCUMENT
from tests.conversation_offline_evidence import verify


def bounded_read(path):
    with Path(path).open("rb") as source:
        return source.read(MAX_DOCUMENT + 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package")
    parser.add_argument("--trust", required=True)
    parser.add_argument("--trust-sha256", required=True)
    args = parser.parse_args()
    try:
        result = verify(bounded_read(args.package), bounded_read(args.trust), args.trust_sha256)
        print(json.dumps(result.document(), sort_keys=True))
        return 0 if result.status == "VERIFIED" else 1
    except OSError:
        print(json.dumps({"status": "EVIDENCE_UNAVAILABLE"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
