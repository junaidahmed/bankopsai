"""Send the synthetic errors to Sentry:  SENTRY_DSN=... python -m scripts.seed_sentry"""
import json
import os
from pathlib import Path

import sentry_sdk

from bankops.masking import mask


def main():
    dsn = os.environ.get("SENTRY_DSN")
    if not dsn:
        raise SystemExit("Set SENTRY_DSN to your project's DSN")
    sentry_sdk.init(dsn=dsn, default_integrations=False)
    count = 0
    for path in sorted(Path("data/scenarios").glob("*/sentry.json")):
        for event in json.loads(path.read_text()):
            with sentry_sdk.new_scope() as scope:
                scope.set_tag("service", event["service"])
                scope.set_tag("scenario", path.parent.name)
                sentry_sdk.capture_message(mask(event["message"]), level="error")
                count += 1
    sentry_sdk.flush(timeout=20)
    print(f"Sent {count} events")


if __name__ == "__main__":
    main()
