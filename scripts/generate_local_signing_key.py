"""Print a fresh development-only Ed25519 PEM key for root local_signing_key."""

from joserfc.jwk import OKPKey

if __name__ == "__main__":
    print(OKPKey.generate_key("Ed25519", {"kid": "local"}).as_pem(private=True).decode(), end="")
