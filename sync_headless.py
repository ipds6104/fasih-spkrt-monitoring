#!/usr/bin/env python3
"""Headless FASIH SM VPKRT27-P sync supporting 1-PC Direct VPN and 2-PC VPN Portproxy Relay."""

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time

import google_auth
import sheet_writer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_COOKIE_FILE = os.path.join(BASE_DIR, "cookie.txt")
COOKIE_JAR = os.path.join(BASE_DIR, "cookiejar.txt")
COOKIE_HASH_FILE = os.path.join(BASE_DIR, ".cookie_hash")
VPN_STATE_FILE = os.path.join(BASE_DIR, ".vpn_state")


def _get_raw_cookie_string():
    env_cookie = google_auth.get_env_or_dotenv("FASIH_COOKIE", "").strip()
    if env_cookie:
        return env_cookie
    cookie_file = google_auth.get_env_or_dotenv("FASIH_COOKIE_FILE", "") or DEFAULT_COOKIE_FILE
    if os.path.exists(cookie_file):
        raw = open(cookie_file, "r", encoding="utf-8").read().strip()
        if raw:
            return raw
    return ""


def ensure_cookie_jar():
    raw = _get_raw_cookie_string()
    if raw:
        cur_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        old_hash = open(COOKIE_HASH_FILE, "r", encoding="utf-8").read().strip() if os.path.exists(COOKIE_HASH_FILE) else ""
        if os.path.exists(COOKIE_JAR) and os.path.getsize(COOKIE_JAR) > 0 and cur_hash == old_hash:
            return
        with open(COOKIE_JAR, "w", encoding="utf-8") as jf:
            jf.write("# Netscape HTTP Cookie File\n")
            for part in raw.split(";"):
                part = part.strip()
                if "=" in part:
                    k, v = part.split("=", 1)
                    jf.write(f"fasih-sm.bps.go.id\tFALSE\t/\tTRUE\t2000000000\t{k.strip()}\t{v.strip()}\n")
        with open(COOKIE_HASH_FILE, "w", encoding="utf-8") as hf:
            hf.write(cur_hash)
        try:
            os.chmod(COOKIE_JAR, 0o600)
        except OSError:
            pass
        return

    if os.path.exists(COOKIE_JAR) and os.path.getsize(COOKIE_JAR) > 0:
        return
    raise RuntimeError("FASIH cookie not found. Set FASIH_COOKIE in .env or create cookie.txt.")


def read_xsrf_token():
    if os.path.exists(COOKIE_JAR):
        for line in open(COOKIE_JAR, "r", encoding="utf-8"):
            if line.startswith("#") or not line.strip():
                continue
            cols = line.rstrip("\n").split("\t")
            if len(cols) >= 7 and cols[5] == "XSRF-TOKEN" and cols[6]:
                return cols[6]
    raw = _get_raw_cookie_string()
    if raw:
        m = re.search(r"XSRF-TOKEN=([^;\s]+)", raw)
        if m:
            return m.group(1)
    return ""


def get_curl_bin():
    return shutil.which("curl.exe") or shutil.which("curl") or "curl"


def resolve_connection_target(cfg, cli_direct=False, cli_host=None, cli_port=None):
    """Determine whether to connect directly (1-PC with VPN) or via TCP relay (2-PC)."""
    if cli_direct:
        return "direct", "fasih-sm.bps.go.id", 443
    host = cli_host if cli_host is not None else (cfg.get("proxy_host") or "").strip()
    mode = (cfg.get("mode") or ("relay" if host else "direct")).strip().lower()
    if mode == "direct" or not host or host == "fasih-sm.bps.go.id":
        return "direct", "fasih-sm.bps.go.id", 443
    port = int(cli_port if cli_port is not None else (cfg.get("proxy_port") or 8889))
    return "relay", host, port


def check_proxy_tcp(mode, host, port, timeout=5):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError as e:
        label = "fasih-sm.bps.go.id (VPN)" if mode == "direct" else f"VPN/portproxy at {host}:{port}"
        raise ConnectionError(f"{label} unreachable ({e})")


def check_proxy_tls(mode, host, port, timeout=8):
    """Perform a lightweight TLS handshake through the VPN tunnel without hitting any FASIH API endpoint."""
    ctx = ssl._create_unverified_context()
    try:
        t0 = time.time()
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname="fasih-sm.bps.go.id") as ssock:
                ms = round((time.time() - t0) * 1000)
                return ssock.version() or "TLS", ms
    except OSError as e:
        label = "fasih-sm.bps.go.id (VPN)" if mode == "direct" else f"VPN tunnel via {host}:{port}"
        raise ConnectionError(f"{label} TLS handshake failed ({e})")


def curl_post_json(cfg, endpoint, payload, conn, timeout=25):
    ensure_cookie_jar()
    mode, host, port = conn
    url = f"https://fasih-sm.bps.go.id{endpoint}" if mode == "direct" else f"https://fasih-sm.bps.go.id:{port}{endpoint}"
    referer = f"https://fasih-sm.bps.go.id/app/surveys/{cfg['survey_id']}/{cfg['survey_period_id']}"
    curl_bin = get_curl_bin()

    rate_backoffs = [10, 20, 35, 60]
    net_backoffs = [5, 10]
    rate_idx = 0
    net_idx = 0

    while True:
        xsrf = read_xsrf_token()
        cmd = [
            curl_bin, "-k", "-s",
            "-w", "\n__HTTP_CODE__:%{http_code}",
            "--max-time", str(timeout),
        ]
        if mode == "relay":
            cmd += ["--resolve", f"fasih-sm.bps.go.id:{port}:{host}"]
        cmd += [
            "-b", COOKIE_JAR,
            "-c", COOKIE_JAR,
            "-H", "Host: fasih-sm.bps.go.id",
            "-H", "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36",
            "-H", "Accept: */*",
            "-H", "Accept-Language: en-US,en;q=0.9",
            "-H", "Content-Type: application/json",
            "-H", "Origin: https://fasih-sm.bps.go.id",
            "-H", f"Referer: {referer}",
            "-H", f"x-xsrf-token: {xsrf}",
            "-X", "POST",
            "-d", json.dumps(payload),
            url,
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0:
            if res.returncode in (6, 7, 28, 35, 52, 56):
                if net_idx < len(net_backoffs):
                    wait_s = net_backoffs[net_idx]
                    net_idx += 1
                    print(f"[!] Transient curl error {res.returncode}, retrying in {wait_s}s...", flush=True)
                    time.sleep(wait_s)
                    continue
                raise ConnectionError(f"VPN/Portproxy connection failed (curl exit {res.returncode}): {res.stderr.strip()}")
            raise RuntimeError(f"Curl failed (exit {res.returncode}): {res.stderr.strip()}")

        out = res.stdout
        if "\n__HTTP_CODE__:" not in out:
            raise RuntimeError("Unexpected curl response without HTTP status")

        body_str, code_part = out.rsplit("\n__HTTP_CODE__:", 1)
        http_code = int(code_part.strip() or "0")

        if http_code == 429:
            if rate_idx < len(rate_backoffs):
                wait_s = rate_backoffs[rate_idx]
                rate_idx += 1
                print(f"[!] HTTP 429 rate limited, waiting {wait_s}s before retry...", flush=True)
                time.sleep(wait_s)
                continue
            raise RuntimeError("Rate limit 429 persisted after retries")

        if http_code in (401, 403):
            raise PermissionError(f"HTTP {http_code} (SSO expired or access denied): {body_str[:200]}")

        if "Bot Detected" in body_str or "/TSPD/" in body_str:
            raise PermissionError(f"Blocked by F5 TSPD anti-bot: {body_str[:200]}")

        if http_code < 200 or http_code >= 300:
            raise RuntimeError(f"HTTP {http_code}: {body_str[:200]}")

        try:
            return json.loads(body_str)
        except json.JSONDecodeError as e:
            raise RuntimeError(f"Invalid JSON (HTTP {http_code}): {e} | {body_str[:180]}")


def fetch_aggregation(cfg, conn):
    return curl_post_json(
        cfg,
        "/app/api/analytic/api/v2/assignment/datatable-all-user-survey-periode-aggregation",
        {
            "search": {"value": "", "regex": False},
            "assignmentExtraParam": {
                "surveyPeriodId": cfg["survey_period_id"],
                "assignmentErrorStatusType": -1,
                "filterTargetType": "TARGET_ONLY",
            },
        },
        conn=conn,
    )


def run_vpn_ping(conn, force=False):
    """Send 1 lightweight TLS handshake through GlobalProtect/VPN every ~10m to prevent tunnel inactivity logout."""
    cfg = sheet_writer.load_config()
    today_str = sheet_writer.now_wib().strftime("%Y-%m-%d")
    if not force and not (cfg["schedule_start"] <= today_str <= cfg["schedule_end"]):
        return
    prev_state = open(VPN_STATE_FILE, "r", encoding="utf-8").read().strip() if os.path.exists(VPN_STATE_FILE) else ""
    ts_str = sheet_writer.now_wib().strftime("%Y-%m-%d %H:%M:%S WIB")
    try:
        proto, ms = check_proxy_tls(*conn)
        if prev_state != "UP":
            with open(VPN_STATE_FILE, "w", encoding="utf-8") as vf:
                vf.write("UP")
            print(f"[vpn-ping] {ts_str} | UP ({proto}, {ms}ms)", flush=True)
            if prev_state == "DOWN":
                sheet_writer.send_discord_alert("VPN_TUNNEL_RECOVERED", f"Waktu: `{ts_str}`\nKoneksi VPN (`{proto}`, `{ms}ms`) sudah kembali aktif.")
        else:
            print(f"[vpn-ping] {ts_str} | OK ({proto}, {ms}ms)", flush=True)
    except Exception as e:
        if prev_state != "DOWN":
            with open(VPN_STATE_FILE, "w", encoding="utf-8") as vf:
                vf.write("DOWN")
            sheet_writer.send_discord_alert("VPN_TUNNEL_DOWN", f"Waktu: `{ts_str}`\nDetail: `{str(e)[:250]}`\nPeriksa GlobalProtect/Tailscale di PC Windows.")
        print(f"[vpn-ping] {ts_str} | DOWN ({e})", flush=True)


def run_keepalive(conn, force=False):
    cfg = sheet_writer.load_config()
    today_str = sheet_writer.now_wib().strftime("%Y-%m-%d")
    if not force and not (cfg["schedule_start"] <= today_str <= cfg["schedule_end"]):
        print(f"[keepalive-skip] Date {today_str} outside active window", flush=True)
        return
    try:
        check_proxy_tcp(*conn)
        agg = fetch_aggregation(cfg, conn)
        total_agg = sum(int(x.get("docCount") or 0) for x in (agg.get("searchAggregation") or []))
        print(f"[keepalive] OK at {sheet_writer.now_wib().strftime('%Y-%m-%d %H:%M:%S WIB')} | total_agg={total_agg}", flush=True)
    except Exception as e:
        print(f"[keepalive] Note ({sheet_writer.now_wib().strftime('%H:%M:%S WIB')}): {e}", flush=True)


def fetch_role_query(cfg, conn, page_delay, search_str="", by_uid=None, target_total=None):
    """Fetch up to 1,000 users (pages 0..99) for a given search filter."""
    page_size = 10
    collected = []
    r0 = curl_post_json(
        cfg,
        "/app/api/analytic/api/v1/user-progress/progress-users-by-role",
        {
            "surveyPeriodId": cfg["survey_period_id"],
            "surveyRoleId": cfg["role_pencacah_id"],
            "size": page_size,
            "page": 0,
            "search": search_str,
            "target": "TARGET_ONLY",
            "region": {f"region{i}Id": None for i in range(1, 11)},
            "regionSummaryLevel": 6,
        },
        conn=conn,
    )
    first_resp = r0.get("data") or {}
    if not r0.get("success") or not isinstance(first_resp, dict):
        raise RuntimeError(f"Failed fetching page 0 (search={search_str!r}): {r0}")

    c0 = first_resp.get("content") or []
    query_total = int(first_resp.get("totalElements") or len(c0))
    is_last = bool(first_resp.get("last"))
    collected.extend(c0)
    if by_uid is not None:
        for u in c0:
            by_uid[u["userId"]] = u

    label = f"search={search_str!r}" if search_str else "all"
    print(f"[+] Page 0 ({label}): {len(collected)}/{query_total}", flush=True)

    hit_window_cap = False
    page = 1
    while not is_last and len(collected) < query_total:
        if target_total and by_uid is not None and len(by_uid) >= target_total:
            break
        time.sleep(page_delay)
        resp = curl_post_json(
            cfg,
            "/app/api/analytic/api/v1/user-progress/progress-users-by-role",
            {
                "surveyPeriodId": cfg["survey_period_id"],
                "surveyRoleId": cfg["role_pencacah_id"],
                "size": page_size,
                "page": page,
                "search": search_str,
                "target": "TARGET_ONLY",
                "region": {f"region{i}Id": None for i in range(1, 11)},
                "regionSummaryLevel": 6,
            },
            conn=conn,
        )
        d = resp.get("data") or {}
        content = d.get("content") or []
        if not content:
            if page >= 100 and query_total > 1000:
                hit_window_cap = True
                print(f"[!] API 1,000-row window cap reached at page {page} ({len(collected)}/{query_total}); switching to search partition...", flush=True)
                break
            raise RuntimeError(f"Empty page {page} (search={search_str!r}) before reaching totalElements ({len(collected)}/{query_total})")
        collected.extend(content)
        if by_uid is not None:
            for u in content:
                by_uid[u["userId"]] = u
        is_last = bool(d.get("last"))
        if page % 10 == 0 or is_last or len(collected) >= query_total:
            total_now = len(by_uid) if by_uid is not None else len(collected)
            print(f"[+] Page {page} ({label}): {len(collected)}/{query_total} (unique={total_now})", flush=True)
        page += 1

    return collected, query_total, hit_window_cap


def run_sync(conn, force=False, if_needed=False):
    cfg = sheet_writer.load_config()
    today_str = sheet_writer.now_wib().strftime("%Y-%m-%d")
    mode, host, port = conn
    source_name = "Headless-Direct-VPN" if mode == "direct" else "Headless-VPN-Relay"

    if not force and not (cfg["schedule_start"] <= today_str <= cfg["schedule_end"]):
        print(f"[skip] Date {today_str} outside {cfg['schedule_start']}..{cfg['schedule_end']}", flush=True)
        return

    if if_needed:
        last = sheet_writer.load_last_sync()
        if last.get("date_wib") == today_str and last.get("status") == "OK_FULL":
            print(f"[noop] Already synced OK_FULL today ({last.get('timestamp_wib')})", flush=True)
            return

    target_desc = "direct VPN (fasih-sm.bps.go.id:443)" if mode == "direct" else f"relay {host}:{port}"
    print(f"[*] Starting headless FASIH VPKRT27-P sync via {target_desc}...", flush=True)
    page_delay = float(cfg.get("page_delay_seconds", 2.8))
    try:
        check_proxy_tcp(*conn)
        agg = fetch_aggregation(cfg, conn)
        total_agg = sum(int(x.get("docCount") or 0) for x in (agg.get("searchAggregation") or []))
        print(f"[+] Aggregation OK: total_agg={total_agg} ({agg.get('searchAggregation')})", flush=True)

        by_uid = {}
        first_users, total_elements, hit_cap = fetch_role_query(cfg, conn, page_delay, search_str="", by_uid=by_uid)

        if hit_cap or len(by_uid) < total_elements:
            last_u = (first_users[-1].get("username") or "a").strip().lower() if first_users else "a"
            start_ch = last_u[0] if "a" <= last_u[0] <= "z" else "a"
            tail_chars = [chr(c) for c in range(ord(start_ch), ord("z") + 1)]
            for ch in tail_chars:
                if len(by_uid) >= total_elements:
                    break
                time.sleep(page_delay)
                _, sub_total, sub_cap = fetch_role_query(cfg, conn, page_delay, search_str=ch, by_uid=by_uid, target_total=total_elements)
                if sub_cap:
                    for c2 in "abcdefghijklmnopqrstuvwxyz0123456789":
                        if len(by_uid) >= total_elements:
                            break
                        time.sleep(page_delay)
                        fetch_role_query(cfg, conn, page_delay, search_str=ch + c2, by_uid=by_uid, target_total=total_elements)

        users = list(by_uid.values())
        if len(users) < total_elements:
            raise RuntimeError(f"Incomplete pagination guard triggered: {len(users)}/{total_elements}")

        summary = sheet_writer.ingest_payload({
            "source": source_name,
            "surveyPeriodId": cfg["survey_period_id"],
            "totalElements": total_elements,
            "totalAggAssignments": total_agg,
            "users": users,
        })
        print(f"[✓] Sync complete: {json.dumps(summary)}", flush=True)
    except PermissionError as e:
        print(f"[✗] Auth/AntiBot error: {e}", flush=True)
        sheet_writer.log_error(source_name, "ERROR_SSO_OR_ANTIBOT", str(e))
        sys.exit(2)
    except ConnectionError as e:
        print(f"[✗] Network/VPN error: {e}", flush=True)
        sheet_writer.log_error(source_name, "ERROR_VPN_PROXY_UNREACHABLE", str(e))
        sys.exit(3)
    except Exception as e:
        print(f"[✗] Sync error: {e}", flush=True)
        sheet_writer.log_error(source_name, "ERROR_SYNC_FAILED", str(e))
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(description="FASIH SM VPKRT27-P Headless Sync")
    parser.add_argument("--force", action="store_true", help="Run even outside schedule window")
    parser.add_argument("--if-needed", action="store_true", help="Skip if already synced OK_FULL today (WIB)")
    parser.add_argument("--keepalive", action="store_true", help="Send 1 lightweight ping to refresh session cookies")
    parser.add_argument("--vpn-ping", action="store_true", help="Send 1 lightweight TLS handshake to keep VPN tunnel active (0 API quota)")
    parser.add_argument("--direct", action="store_true", help="Connect directly to fasih-sm.bps.go.id (1-PC mode with VPN)")
    parser.add_argument("--proxy-host", default=None, help="Override portproxy IP (2-PC relay mode)")
    parser.add_argument("--proxy-port", type=int, default=None, help="Override portproxy port (default 8889)")
    args = parser.parse_args()

    cfg = sheet_writer.load_config()
    conn = resolve_connection_target(cfg, cli_direct=args.direct, cli_host=args.proxy_host, cli_port=args.proxy_port)

    if args.vpn_ping:
        run_vpn_ping(conn, force=args.force)
    elif args.keepalive:
        run_keepalive(conn, force=args.force)
    else:
        run_sync(conn, force=args.force, if_needed=args.if_needed)


if __name__ == "__main__":
    main()
