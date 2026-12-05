#!/usr/bin/env python3
"""Portable Google Sheets OAuth2 / Service Account / Infisical token provider (stdlib-only)."""

import base64
import json
import os
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"


def _load_dotenv_file(path):
    env = {}
    if not os.path.exists(path):
        return env
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            val = v.strip()
            if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                val = val[1:-1]
            env[k.strip()] = val
    return env


def get_env_or_dotenv(key, default=""):
    if os.environ.get(key):
        return os.environ[key]
    for env_path in (os.path.join(BASE_DIR, ".env"), "/home/server/.env.secrets"):
        vals = _load_dotenv_file(env_path)
        if vals.get(key):
            return vals[key]
    return default


def _token_from_oauth_refresh(client_id, client_secret, refresh_token):
    payload = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }).encode("utf-8")
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=payload, method="POST")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))["access_token"]


def _b64url(data_bytes):
    return base64.urlsafe_b64encode(data_bytes).rstrip(b"=").decode("ascii")


def _token_from_service_account_info(sa):
    try:
        from google.oauth2 import service_account
        from google.auth.transport.requests import Request
        creds = service_account.Credentials.from_service_account_info(sa, scopes=[SHEETS_SCOPE])
        creds.refresh(Request())
        return creds.token
    except ImportError:
        pass

    now = int(time.time())
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode("utf-8"))
    claims = _b64url(json.dumps({
        "iss": sa["client_email"],
        "scope": SHEETS_SCOPE,
        "aud": sa.get("token_uri", "https://oauth2.googleapis.com/token"),
        "exp": now + 3600,
        "iat": now,
    }).encode("utf-8"))
    signing_input = f"{header}.{claims}".encode("ascii")

    private_key = sa["private_key"].replace("\\n", "\n")
    with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as kf:
        kf.write(private_key)
        key_path = kf.name
    try:
        proc = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", key_path],
            input=signing_input,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        sig = _b64url(proc.stdout)
    finally:
        try:
            os.remove(key_path)
        except OSError:
            pass

    assertion = f"{header}.{claims}.{sig}"
    payload = urllib.parse.urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": assertion,
    }).encode("utf-8")
    req = urllib.request.Request(sa.get("token_uri", "https://oauth2.googleapis.com/token"), data=payload, method="POST")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))["access_token"]


def _token_from_service_account(sa_path):
    with open(sa_path, "r", encoding="utf-8") as f:
        return _token_from_service_account_info(json.load(f))


def get_google_access_token():
    """Resolve Google Sheets access token from env/.env, JSON files, or Infisical."""
    # 1. Explicit OAuth2 env / .env
    cid = get_env_or_dotenv("GOOGLE_CLIENT_ID")
    csec = get_env_or_dotenv("GOOGLE_CLIENT_SECRET")
    rtok = get_env_or_dotenv("GOOGLE_REFRESH_TOKEN")
    if cid and csec and rtok:
        return _token_from_oauth_refresh(cid, csec, rtok)

    # 2. Inline Service Account JSON via env / .env
    sa_inline = get_env_or_dotenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    if sa_inline:
        return _token_from_service_account_info(json.loads(sa_inline))

    # 3. Service Account JSON file path via env / .env / default path
    sa_path = get_env_or_dotenv("GOOGLE_APPLICATION_CREDENTIALS") or os.path.join(BASE_DIR, "service_account.json")
    if sa_path and os.path.exists(sa_path):
        return _token_from_service_account(sa_path)

    # 4. Local oauth_credentials.json
    oauth_file = os.path.join(BASE_DIR, "oauth_credentials.json")
    if os.path.exists(oauth_file):
        with open(oauth_file, "r", encoding="utf-8") as f:
            o = json.load(f)
        return _token_from_oauth_refresh(o["client_id"], o["client_secret"], o["refresh_token"])

    # 5. Optional Infisical CLI / local server helper
    if os.path.exists("/home/server/projects/progres-ntp/sync_spdt.py"):
        import sys
        if "/home/server/projects/progres-ntp" not in sys.path:
            sys.path.append("/home/server/projects/progres-ntp")
        import sync_spdt
        return sync_spdt.get_google_access_token()

    raise RuntimeError(
        "Google Sheets credentials not found. Set GOOGLE_CLIENT_ID/SECRET/REFRESH_TOKEN, "
        "GOOGLE_APPLICATION_CREDENTIALS (service_account.json), or GOOGLE_SERVICE_ACCOUNT_JSON in .env."
    )
