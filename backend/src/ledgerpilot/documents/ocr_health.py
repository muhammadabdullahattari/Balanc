"""Container health check for the OCR service, over IPv4 or IPv6.

The service binds IPv4 or IPv6 depending on where it runs, so the check tries both
loopback addresses and succeeds if either answers.
"""

import os
import sys
import urllib.request


def healthy(port: str) -> bool:
    for host in ("127.0.0.1", "[::1]"):
        try:
            with urllib.request.urlopen(f"http://{host}:{port}/health", timeout=3):
                return True
        except OSError:
            continue
    return False


if __name__ == "__main__":
    sys.exit(0 if healthy(os.environ.get("PORT", "8071")) else 1)
