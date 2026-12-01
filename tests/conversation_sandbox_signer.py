"""Portable credential-capability drill. The trusted launcher supplies the sole key handle."""

import json
import subprocess
import sys

from tests.admission_crypto import canonical
from tests.conversation_identity import RegistryView, VerificationError, parse, public_key, require, service_sign


def operation(configuration, request):
    require(set(request) == {"operation", "payload"} and type(request["payload"]) is dict,
            "UNTRUSTED_SIGNER")
    view = RegistryView(configuration["records"], public_key(configuration["root"]),
                        public_key(configuration["recovery"]), configuration["expected"])
    return service_sign(configuration["private"], configuration["key"], view, request["operation"],
                        request["payload"], configuration["expected"])


def launch(configuration, request):
    return subprocess.run([sys.executable, "-m", "tests.conversation_sandbox_signer"],
                          input=canonical(configuration) + b"\n" + canonical(request) + b"\n",
                          capture_output=True, timeout=25, check=False)


def main():
    try:
        configuration = parse(sys.stdin.buffer.readline(1_048_577).removesuffix(b"\n"))
        request = parse(sys.stdin.buffer.readline(1_048_577).removesuffix(b"\n"))
        result = operation(configuration, request)
        print(canonical(result).decode("ascii"))
        return 0
    except (VerificationError, KeyError, TypeError, ValueError, OSError):
        # Never surface external arguments or key paths to callers.
        print(json.dumps({"status": "UNTRUSTED_SIGNER"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
