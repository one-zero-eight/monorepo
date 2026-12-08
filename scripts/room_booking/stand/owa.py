"""Signed-in Outlook Web App sessions for a browser, without typing passwords into it.

Logs in through the OWA form with credentials from settings.yaml and writes a Playwright storage
state (cookies only). Load it into any Playwright browser, e.g. `playwright-cli state-load`.
"""

import json
import os
from pathlib import Path
from typing import Any, Literal

import httpx

OWA_URL = "https://mail.innopolis.ru/owa/"
OWA_LOGIN_URL = "https://mail.innopolis.ru/owa/auth.owa"
# OWA picks the full or the light version from the browser that signed in.
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)

type OwaAccount = Literal["bmp", "observer"]


def credentials(account: OwaAccount) -> tuple[str, str]:
    from src.room_booking.config import settings

    exchange = settings.exchange
    if account == "bmp":
        return exchange.bmp.username, exchange.bmp.password.get_secret_value()
    return exchange.username, exchange.password.get_secret_value()


def sign_in(account: OwaAccount) -> tuple[str, dict[str, Any]]:
    """Sign in through the OWA form. Returns the mailbox address and a Playwright storage state."""
    username, password = credentials(account)
    with httpx.Client(follow_redirects=False, timeout=30, headers={"User-Agent": BROWSER_USER_AGENT}) as client:
        response = client.post(
            OWA_LOGIN_URL,
            data={
                "destination": OWA_URL,
                "flags": "4",
                "forcedownlevel": "0",
                "username": username,
                "password": password,
                "passwordText": "",
                "isUtf8": "1",
            },
        )
        # A failed login also redirects, but back to logon.aspx with a `reason`.
        if response.status_code != 302 or "reason=" in response.headers.get("location", ""):
            raise RuntimeError(f"OWA login failed for {username}: {response.status_code}")
        cookies = [
            {
                "name": cookie.name,
                "value": cookie.value,
                "domain": cookie.domain,
                "path": cookie.path,
                "expires": cookie.expires if cookie.expires is not None else -1,
                "httpOnly": cookie.has_nonstandard_attr("HttpOnly"),
                "secure": cookie.secure,
                "sameSite": "Lax",
            }
            for cookie in client.cookies.jar
        ]
    if not any(cookie["name"] == "cadata" for cookie in cookies):
        raise RuntimeError(f"OWA login for {username} returned no session cookie")
    return username, {"cookies": cookies, "origins": []}


def write_storage_state(account: OwaAccount, output: Path) -> str:
    """Sign in and save the session cookies to a private file. Returns the mailbox address."""
    username, state = sign_in(account)
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        json.dump(state, file, indent=2)
    return username
