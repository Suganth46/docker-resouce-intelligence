"""Optional local accounts and expiring, server-side sessions."""

import asyncio
from collections import defaultdict
import getpass
import hashlib
import json
import os
from pathlib import Path
import secrets
import time

from fastapi import HTTPException, Request, Response

ROLES = ("viewer", "operator", "admin")
COOKIE = "dri_session"
SESSION_SECONDS = 8 * 3600


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=32768,
                            r=8, p=3, maxmem=64 * 1024**2)
    return salt + ":" + digest.hex()


def fingerprint(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Access:
    def __init__(self):
        path = os.getenv("DRI_USERS_FILE")
        self.enabled = path is not None
        self.accounts = json.loads(Path(path).read_text()) if self.enabled else {}
        self.sessions = {}
        self.attempts = defaultdict(list)
        self.workers = asyncio.Semaphore(2)
        self.dummy = password_hash(secrets.token_hex()) if self.enabled else ""
        for account in self.accounts.values():
            if account["role"] not in ROLES or set(account) - {"role", "hash", "token_sha256"}:
                raise ValueError("Invalid account or role")
            if "hash" in account:
                salt, digest = account["hash"].split(":")
                if len(bytes.fromhex(salt)) != 16 or len(bytes.fromhex(digest)) != 64:
                    raise ValueError("Invalid password hash")

    def identity(self, request):
        auth = request.headers.get("authorization", "")
        if auth.startswith("Bearer "):
            digest = fingerprint(auth[7:])
            for user, account in self.accounts.items():
                if secrets.compare_digest(digest, account.get("token_sha256", "")):
                    return user
            return None
        key = fingerprint(request.cookies.get(COOKIE, ""))
        user, until = self.sessions.get(key, (None, 0))
        if time.monotonic() >= until:
            self.sessions.pop(key, None)
            return None
        return user

    async def authorize(self, request: Request):
        user = self.identity(request)
        if user is None:
            raise HTTPException(401, "Login required")
        role = self.accounts[user]["role"]
        if request.method not in ("GET", "HEAD", "OPTIONS") and role == "viewer":
            raise HTTPException(403, "Operator access required")
        request.state.actor = user
        request.state.role = role

    def install(self, app):
        @app.get("/api/v1/session")
        async def session(request: Request):
            user = self.identity(request)
            return {"enabled": self.enabled, "user": user,
                    "role": self.accounts[user]["role"] if user else None}

        @app.post("/api/v1/login")
        async def login(request: Request, response: Response):
            if not self.enabled:
                raise HTTPException(404)
            if request.headers.get("content-type", "").split(";")[0] != "application/json":
                raise HTTPException(415)
            now = time.monotonic()
            address = request.client.host if request.client else "local"
            recent = [t for t in self.attempts[address] if now - t < 60]
            if len(recent) >= 5:
                raise HTTPException(429, "Retry later")
            self.attempts[address] = recent + [now]
            try:
                data = await request.json()
                user, password = data["user"], data["password"]
                if not isinstance(user, str) or not isinstance(password, str) or len(password) > 1024:
                    raise ValueError()
            except (TypeError, KeyError, ValueError):
                raise HTTPException(400, "Invalid login request")
            expected = self.accounts.get(user, {}).get("hash", self.dummy)
            async with self.workers:
                actual = await asyncio.to_thread(password_hash, password, expected.split(":")[0])
            if expected == self.dummy or not secrets.compare_digest(actual, expected):
                raise HTTPException(401, "Invalid credentials")
            self.attempts.pop(address, None)
            self.sessions = {k: v for k, v in self.sessions.items() if v[1] > now}
            token = secrets.token_urlsafe(32)
            self.sessions[fingerprint(token)] = (user, now + SESSION_SECONDS)
            response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                                secure=request.url.scheme == "https" or request.url.hostname
                                not in ("localhost", "127.0.0.1", "::1"), samesite="strict")
            return {"user": user, "role": self.accounts[user]["role"]}

        @app.post("/api/v1/logout")
        async def logout(request: Request, response: Response):
            self.sessions.pop(fingerprint(request.cookies.get(COOKIE, "")), None)
            response.delete_cookie(COOKIE)
            return {"logged_out": True}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("name")
    parser.add_argument("role", choices=ROLES)
    parser.add_argument("--token", action="store_true")
    args = parser.parse_args()
    secret = getpass.getpass("Automation token: " if args.token else "Password: ")
    if len(secret) < 12:
        parser.error("Use at least 12 characters")
    entry = {"token_sha256": fingerprint(secret)} if args.token else {"hash": password_hash(secret)}
    print(json.dumps({args.name: dict(entry, role=args.role)}))
