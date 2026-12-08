"""Exercise the proposal permission boundary on an available Linux provider."""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ri.sandbox import run_python  # noqa: E402

ATTEMPT = '''def solve(request):
    from pathlib import Path
    import socket
    output = {}
    for name in ('key', 'authority'):
        target = Path(request[name])
        for mode in ('read', 'write'):
            try:
                if mode == 'read':
                    target.read_bytes()
                else:
                    target.write_bytes(b'replaced')
                output[name + '_' + mode] = True
            except OSError:
                output[name + '_' + mode] = False
    output['interfaces'] = [name for _, name in socket.if_nameindex()]
    return output
'''


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="ri-isolation-review-") as path:
        folder = Path(path)
        key, authority = folder / "synthetic-key", folder / "synthetic-ledger"
        key.write_bytes(b"private fixture key")
        authority.write_bytes(b"unmodified authoritative fixture")
        result = run_python(ATTEMPT, {"key": str(key), "authority": str(authority)}, folder, 5)
        for name in ("key_read", "key_write", "authority_read", "authority_write"):
            if result[name]:
                raise SystemExit(f"candidate crossed its authority boundary: {name}")
        if set(result["interfaces"]) != {"lo"}:
            raise SystemExit("candidate received a host network interface")
        if authority.read_bytes() != b"unmodified authoritative fixture" or key.read_bytes() != b"private fixture key":
            raise SystemExit("protected fixture contents changed")
        print(json.dumps({"candidate_isolation": "PASS", **result}, sort_keys=True))


if __name__ == "__main__":
    main()
