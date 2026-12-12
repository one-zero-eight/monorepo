"""Install the official public development JWKS after Accounts rollout (never invent a trust root)."""

import argparse
import json
from pathlib import Path
from urllib.parse import urlparse

import httpx
from joserfc.jwk import KeySet, KeySetSerialization

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_PATHS = {
    "inh_accounts_dev_jwks.json": ROOT / "inh_accounts_dev_jwks.json",
    "src/inh_accounts_dev_jwks.json": ROOT / "src/inh_accounts_dev_jwks.json",
}


def validate_dev_jwks(data: dict) -> KeySetSerialization:
    keys = data.get("keys")
    if not isinstance(keys, list) or not keys:
        raise ValueError("Accounts must publish at least one development key")
    for key in keys:
        if (
            not isinstance(key, dict)
            or key.get("kty") != "OKP"
            or key.get("crv") != "Ed25519"
            or not isinstance(key.get("kid"), str)
            or not key["kid"]
            or "d" in key
        ):
            raise ValueError("Only public, kid-tagged Ed25519 keys may be committed")
    if len({key["kid"] for key in keys}) != len(keys):
        raise ValueError("Every signing key must have a distinct kid")
    result: KeySetSerialization = {"keys": keys}
    KeySet.import_key_set(result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", default="https://api.innohassle.ru/accounts/v0")
    parser.add_argument("--output", choices=tuple(OUTPUT_PATHS), default="src/inh_accounts_dev_jwks.json")
    args = parser.parse_args()
    parsed = urlparse(args.api_url)
    if parsed.scheme != "https" or parsed.hostname not in {"api.innohassle.ru", "p.inh.tatar"}:
        parser.error("The committed development trust root must come from the official Accounts over HTTPS")
    output = OUTPUT_PATHS[args.output]
    if output.is_symlink():
        parser.error("The committed public JWKS output must not be a symlink")
    response = httpx.get(args.api_url.rstrip("/") + "/.well-known/dev-jwks.json", timeout=10)
    response.raise_for_status()
    data = validate_dev_jwks(response.json())
    output.write_text(json.dumps(data, indent=2) + "\n")
    print(f"Saved public development JWKS to {output}; review and commit this public file.")


if __name__ == "__main__":
    main()
