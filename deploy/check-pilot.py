"""Read-only server readiness probe. Does not send email, generate, restore or update."""
import argparse
import json
import time
import urllib.error
import urllib.request


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("url")
    args = ap.parse_args()
    result = {"checks": [], "provider_acceptance": "pending_manual_configuration_and_drills"}
    for path in ("/api/health", "/api/config"):
        started = time.monotonic()
        code, ready, runtime = None, False, None
        try:
            try:
                response = urllib.request.urlopen(args.url.rstrip("/") + path, timeout=15)
            except urllib.error.HTTPError as exc:
                response = exc
            with response:
                code = response.status
                if code == 200:
                    data = json.loads(response.read(65536))
                    ready = bool(data.get("ok")) if path.endswith("health") else bool(data.get("private"))
                    runtime = data.get("code_sha256")
        except (OSError, ValueError):
            pass  # Do not print URLs, server responses or proxy diagnostics containing secrets.
        result["checks"].append(dict(path=path, http_status=code, seconds=round(time.monotonic() - started, 3), ready=ready, code_sha256=runtime))
    print(json.dumps(result, indent=2))
    return 0 if all(x["ready"] for x in result["checks"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
