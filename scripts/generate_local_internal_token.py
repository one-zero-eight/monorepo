"""Sign a local internal credential; never usable by a production service."""

import argparse
import datetime as dtm
import re

from joserfc import jwt
from joserfc.jwk import OKPKey

from src.auth.scopes import ADMIN_ROLE, ServiceScope
from src.config_root_schema import load_root_settings


def user_claims(
    *,
    uid: str,
    email: str = "",
    name: str | None = None,
    telegram_id: int | None = None,
    telegram_username: str | None = None,
    roles: list[str] | None = None,
) -> dict:
    return {
        "typ": "user",
        "sub": uid,
        "uid": uid,
        "email": email,
        "name": name,
        "telegram_id": telegram_id,
        "telegram_username": telegram_username,
        "roles": roles or [],
    }


def service_claims(*, sub: str, scope: str, act_sub: str, **actor) -> dict:
    return {"typ": "service", "sub": sub, "scope": scope, "act_sub": act_sub, **actor}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("aud")
    parser.add_argument("--uid")
    parser.add_argument("--email", default="")
    parser.add_argument("--name")
    parser.add_argument("--telegram-id", type=int)
    parser.add_argument("--telegram-username")
    parser.add_argument("--role", action="append", choices=(ADMIN_ROLE, "staff", "student"), default=[])
    parser.add_argument("--scope", action="append", default=[])
    parser.add_argument("--act-sub")
    parser.add_argument("--sub")
    parser.add_argument("--ttl", type=int, default=86400, help="Lifetime in seconds (default: one day)")
    args = parser.parse_args()
    root = load_root_settings()
    if root.environment == "production" or not root.local_signing_key:
        parser.error("Set local_signing_key in development settings first")
    if args.ttl <= 0:
        parser.error("--ttl must be positive")
    actor = {
        "email": args.email,
        "name": args.name,
        "telegram_id": args.telegram_id,
        "telegram_username": args.telegram_username,
        "roles": args.role,
    }
    if args.scope:
        if args.uid or not args.sub or not args.act_sub:
            parser.error("Service tokens require --sub and --act-sub, and cannot use --uid")
        if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,64}", args.sub) or re.fullmatch(r"[0-9A-Fa-f]{24}", args.sub):
            parser.error("--sub must be an audit label, not a user ID")
        if args.act_sub != "all" and not re.fullmatch(r"[0-9a-f]{24}", args.act_sub):
            parser.error("--act-sub must be all or a canonical Accounts ID")
        for scope in args.scope:
            if scope not in ServiceScope or not scope.startswith(args.aud + "/"):
                parser.error("Every --scope must be registered for the requested audience")
        claims = service_claims(
            sub=args.sub, scope=" ".join(args.scope), act_sub=args.act_sub, **(actor if args.act_sub != "all" else {})
        )
    else:
        if not args.uid or not re.fullmatch(r"[0-9a-f]{24}", args.uid) or args.sub or args.act_sub:
            parser.error("User tokens require a canonical --uid and cannot use --sub/--act-sub")
        claims = user_claims(uid=args.uid, **actor)
    now = dtm.datetime.now(dtm.UTC)
    key = OKPKey.import_key(root.local_signing_key.get_secret_value(), {"kid": "local"})
    token = jwt.encode(
        {"alg": "Ed25519", "kid": "local"},
        {
            **claims,
            "aud": args.aud,
            "iss": "innohassle-internal-local",
            "iat": now,
            "exp": now + dtm.timedelta(seconds=args.ttl),
        },
        key,
        algorithms=["Ed25519"],
    )
    print(token)


if __name__ == "__main__":
    main()
