"""Linux-only synthetic file permission drill with distinct unprivileged numeric UIDs."""

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


ROLES = ("producer", "custodian", "witness", "root", "recovery", "approver-a", "approver-b", "approver-c", "archive", "reviewer", "verifier")
CHILD = """
import json, os, sqlite3, subprocess, sys
from contextlib import closing
from pathlib import Path
d = json.loads(sys.stdin.read())
assert os.geteuid() == d['uid'] and os.getegid() == d['uid'] and os.getgroups() == []
def denied(action):
    try:
        action()
    except PermissionError:
        return 1
    raise RuntimeError('cross-role file access was permitted')
own = Path(d['own'])
if d['role'] != 'verifier':
    message = own / 'message'
    message.write_bytes(b'KLD synthetic UID permission check')
    signature = subprocess.run([d['openssl'], 'pkeyutl', '-sign', '-rawin', '-inkey', own / 'private.pem',
                                '-in', message], capture_output=True, check=False, timeout=10)
    assert signature.returncode == 0 and len(signature.stdout) == 64
    with (own / 'journal').open('a') as journal:
        journal.write(d['role'])
else:
    assert not (own / 'private.pem').exists()
count = 0
for foreign in d['others']:
    directory = Path(foreign)
    if directory.name != 'verifier':
        count += denied(lambda: (directory / 'private.pem').read_bytes())
    count += denied(lambda: (directory / 'journal').open('ab'))
with closing(sqlite3.connect(Path(d['ledger']).as_uri() + '?mode=ro', uri=True)) as db:
    assert db.execute('SELECT amount_kobo FROM synthetic_ledger').fetchone()[0] == 1234
try:
    with closing(sqlite3.connect(d['ledger'])) as db, db:
        db.execute('UPDATE synthetic_ledger SET amount_kobo=0')
except sqlite3.OperationalError as error:
    assert 'readonly' in str(error).lower()
else:
    raise RuntimeError('financial mutation was permitted')
print(json.dumps({'denied': count + 1}))
"""


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_drill(openssl):
    import grp
    import pwd

    allocated = {entry.pw_uid for entry in pwd.getpwall()} | {entry.gr_gid for entry in grp.getgrall()}
    ids = iter(number for number in range(45000, 45100) if number not in allocated)
    with TemporaryDirectory(prefix="kld-administered-", dir="/tmp") as folder:
        root = Path(folder)
        root.chmod(0o711)
        ledger = root / "synthetic.sqlite"
        with closing(sqlite3.connect(ledger)) as db, db:
            db.execute("CREATE TABLE synthetic_ledger(amount_kobo INTEGER NOT NULL)")
            db.execute("INSERT INTO synthetic_ledger VALUES (1234)")
        ledger.chmod(0o444)
        before = sha(ledger)
        processes = []
        for role in ROLES:
            uid, directory = next(ids), root / role
            directory.mkdir(mode=0o700)
            if role != "verifier":
                key = directory / "private.pem"
                key.touch(mode=0o600, exist_ok=False)
                subprocess.run([openssl, "genpkey", "-algorithm", "ED25519", "-out", key],
                               capture_output=True, check=True, timeout=10)
                key.chmod(0o600)
                os.chown(key, uid, uid)
            os.chown(directory, uid, uid)
            processes.append((role, uid, directory))
        denied = 0
        for role, uid, own in processes:
            record = {"role": role, "uid": uid, "own": str(own), "openssl": openssl, "ledger": str(ledger),
                      "others": [str(item[2]) for item in processes if item[0] != role]}
            child = subprocess.run([sys.executable, "-I", "-c", CHILD], input=json.dumps(record), text=True,
                                   user=uid, group=uid, extra_groups=[], cwd=own,
                                   env={"PATH": "/usr/bin:/bin", "LANG": "C", "HOME": str(own)},
                                   capture_output=True, timeout=20, check=False)
            if child.returncode:
                raise RuntimeError("Permission probe failed for " + role)
            denied += json.loads(child.stdout)["denied"]
        if sha(ledger) != before:
            raise RuntimeError("Synthetic ledger bytes changed")
        return {"status": "PASS", "distinct_uids": len(processes), "denied_access_attempts": denied,
                "financial_bytes_unchanged": True}


def main():
    openssl = shutil.which("openssl")
    if sys.platform != "linux" or os.geteuid() != 0 or not openssl:
        print(json.dumps({"status": "NOT VERIFIED", "reason": "Requires Linux UID/GID switching and OpenSSL"}))
        return 77
    try:
        print(json.dumps(run_drill(openssl), sort_keys=True))
        return 0
    except PermissionError:
        print(json.dumps({"status": "NOT VERIFIED", "reason": "Host prevented UID/GID switching or provisioning"}))
        return 77
    except (RuntimeError, subprocess.SubprocessError) as error:
        print(json.dumps({"status": "FAIL", "reason": str(error) if isinstance(error, RuntimeError) else "subprocess"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
