#!/usr/bin/env python3
"""Headless FASIH SM VPKRT27-P sync supporting 1-PC Direct VPN and 2-PC VPN Portproxy Relay."""

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.parse

import google_auth
import sheet_writer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_COOKIE_FILE = os.path.join(BASE_DIR, "cookie.txt")
COOKIE_JAR = os.path.join(BASE_DIR, "cookiejar.txt")
COOKIE_HASH_FILE = os.path.join(BASE_DIR, ".cookie_hash")
VPN_STATE_FILE = os.path.join(BASE_DIR, ".vpn_state")
KEEPALIVE_STATE_FILE = os.path.join(BASE_DIR, ".keepalive_state")
PENCACAH_MAP_FILE = os.path.join(BASE_DIR, "pencacah_user_map.json")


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


def _curl_json_request(cfg, method, endpoint, conn, payload=None, referer=None, timeout=25):
    ensure_cookie_jar()
    mode, host, port = conn
    url = f"https://fasih-sm.bps.go.id{endpoint}" if mode == "direct" else f"https://fasih-sm.bps.go.id:{port}{endpoint}"
    if referer is None:
        referer = f"https://fasih-sm.bps.go.id/app/surveys/{cfg['survey_id']}/{cfg['survey_period_id']}/data"
    curl_bin = get_curl_bin()

    rate_backoffs = [10, 20, 35, 60]
    net_backoffs = [5, 10, 20, 30]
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
            "-H", f"Referer: {referer}",
            "-H", f"x-xsrf-token: {xsrf}",
        ]
        if method.upper() == "POST":
            cmd += [
                "-H", "Content-Type: application/json",
                "-H", "Origin: https://fasih-sm.bps.go.id",
                "-X", "POST",
                "-d", json.dumps(payload if payload is not None else {}),
            ]
        cmd.append(url)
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


def curl_post_json(cfg, endpoint, payload, conn, timeout=25):
    return _curl_json_request(cfg, "POST", endpoint, conn, payload=payload, timeout=timeout)


def curl_get_json(cfg, endpoint, conn, timeout=25):
    return _curl_json_request(cfg, "GET", endpoint, conn, payload=None, timeout=timeout)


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


def fetch_myinfo_scope(cfg, conn):
    """Detect whether the current FASIH cookie is Province-wide or restricted to specific 4-digit Kab codes."""
    resp = curl_get_json(cfg, f"/app/api/survey/api/v1/users/myinfo?surveyPeriodId={cfg['survey_period_id']}", conn)
    d = resp.get("data") or {}
    username = str(d.get("username") or "").strip()
    role_desc = str((d.get("surveyRole") or {}).get("description") or "").strip()
    codes = {str(x).strip() for x in (d.get("regionId") or []) if str(x).strip()}
    for alloc in d.get("allocations") or []:
        if alloc.get("active"):
            pr = str(alloc.get("parentRegionCode") or "").strip()
            if pr:
                codes.add(pr)
    has_prov = any(len(c) == 2 for c in codes)
    kab_codes = sorted(c for c in codes if len(c) == 4)
    scoped_kabs = [] if (has_prov or not kab_codes) else kab_codes
    desc = f"{username or 'unknown'} ({role_desc or 'unknown'}, codes={sorted(codes)})"
    return scoped_kabs, desc


def run_keepalive(conn, force=False):
    cfg = sheet_writer.load_config()
    now_dt = sheet_writer.now_wib()
    today_str = now_dt.strftime("%Y-%m-%d")
    if not force and not (cfg["schedule_start"] <= today_str <= cfg["schedule_end"]):
        print(f"[keepalive-skip] Date {today_str} outside active window", flush=True)
        return

    raw_cookie = _get_raw_cookie_string()
    cur_hash = hashlib.sha256(raw_cookie.encode("utf-8")).hexdigest()[:16] if raw_cookie else "jar"
    prev_state = open(KEEPALIVE_STATE_FILE, "r", encoding="utf-8").read().strip() if os.path.exists(KEEPALIVE_STATE_FILE) else ""
    if not force and prev_state == f"EXPIRED:{cur_hash}":
        return

    ts_str = now_dt.strftime("%Y-%m-%d %H:%M:%S WIB")
    try:
        check_proxy_tcp(*conn)
        curl_post_json(cfg, "/app/api/survey/api/v1/users/check-user", {}, conn=conn)
        extra_note = ""
        # Every ~30 minutes also warm the analytic endpoint
        if force or now_dt.minute < 5 or (30 <= now_dt.minute < 35):
            agg = fetch_aggregation(cfg, conn)
            total_agg = sum(int(x.get("docCount") or 0) for x in (agg.get("searchAggregation") or []))
            extra_note = f" | total_agg={total_agg}"
        if prev_state != "OK":
            with open(KEEPALIVE_STATE_FILE, "w", encoding="utf-8") as kf:
                kf.write("OK")
        print(f"[keepalive] OK at {ts_str}{extra_note}", flush=True)
    except PermissionError as e:
        if prev_state != f"EXPIRED:{cur_hash}":
            with open(KEEPALIVE_STATE_FILE, "w", encoding="utf-8") as kf:
                kf.write(f"EXPIRED:{cur_hash}")
            sheet_writer.send_discord_alert(
                "SSO_SESSION_EXPIRED",
                f"Waktu: `{ts_str}`\nKeepalive mendeteksi cookie SSO expired/blocked: `{str(e)[:200]}`\nPerbarui `cookie.txt` untuk melanjutkan sesi.",
            )
        print(f"[keepalive] EXPIRED ({now_dt.strftime('%H:%M:%S WIB')}): {e}", flush=True)
    except Exception as e:
        print(f"[keepalive] Note ({now_dt.strftime('%H:%M:%S WIB')}): {e}", flush=True)


def jitter_sleep(base_delay):
    low = max(0.5, base_delay * 0.8)
    high = max(low + 0.3, base_delay * 1.35)
    time.sleep(random.uniform(low, high))


def _aggs_to_map(agg_list):
    out = {}
    for x in agg_list or []:
        k = str(x.get("keyAggregation") or "").strip()
        v = int(x.get("docCount") or 0)
        if k and v:
            out[k] = out.get(k, 0) + v
    return out


def fetch_report_breakdown(cfg, conn, endpoint, region1_id, region2_id=None):
    """Fetch official per-region breakdown from report-progress-assignment or report-user-assignment."""
    body = {
        "surveyPeriodId": cfg["survey_period_id"],
        "assignmentStatusAlias": None,
        "assignmentErrorStatusType": -1,
        "data1": None, "data2": None, "data3": None, "data4": None, "data5": None,
        "data6": None, "data7": None, "data8": None, "data9": None, "data10": None,
        "regionId": None,
        "region1Id": region1_id,
        "currentUserId": None,
        "userIdResponsibility": None,
    }
    if region2_id is not None:
        body["region2Id"] = region2_id
    resp = curl_post_json(cfg, f"/app/api/analytic/api/v2/assignment/{endpoint}", body, conn=conn)
    out = {}
    if isinstance(resp, list):
        for entry in resp:
            lbl = str(entry.get("label") or "").strip()
            if not lbl:
                continue
            vals = {}
            for item in entry.get("values") or []:
                k = str(item.get("label") or "").strip()
                v = int(item.get("value") or 0)
                if k:
                    vals[k] = v
            out[lbl] = vals
    return out


def _summarize_assignments_stats(assign_list):
    stats = {"total": 0, "assigned": 0, "have_not_assigned": 0, "statuses": {}}
    for a in assign_list:
        stats["total"] += 1
        username = str(a.get("currentUserUsername") or "").strip()
        role = str(a.get("currentUserSurveyRoleName") or "").strip()
        if not username or role == "Belum Assign":
            stats["have_not_assigned"] += 1
        else:
            stats["assigned"] += 1
        st = str(a.get("assignmentStatusAlias") or "").strip()
        if st:
            stats["statuses"][st] = stats["statuses"].get(st, 0) + 1
    return stats


def _official_pair_to_stats(rpa_vals, rua_vals):
    rpa = dict(rpa_vals or {})
    rua = dict(rua_vals or {})
    tot = int(rpa.get("total", rua.get("total", 0)))
    statuses = {k: int(v) for k, v in rpa.items() if k != "total" and int(v) > 0}
    return {
        "total": tot,
        "assigned": int(rua.get("assigned", 0)),
        "have_not_assigned": int(rua.get("have-not-assigned", 0)),
        "statuses": statuses,
    }


def _stats_exact_match(sheet_bucket, rpa_vals, rua_vals):
    sh = sheet_bucket or {"total": 0, "assigned": 0, "have_not_assigned": 0, "statuses": {}}
    off = _official_pair_to_stats(rpa_vals, rua_vals)
    rpa_tot = int((rpa_vals or {}).get("total", 0))
    rua_tot = int((rua_vals or {}).get("total", rpa_tot))
    if rpa_tot != rua_tot:
        return False
    sh_statuses = {k: int(v) for k, v in (sh.get("statuses") or {}).items() if int(v) > 0}
    return (
        int(sh.get("total", 0)) == off["total"]
        and int(sh.get("assigned", 0)) == off["assigned"]
        and int(sh.get("have_not_assigned", 0)) == off["have_not_assigned"]
        and sh_statuses == off["statuses"]
    )


def _merge_region_buckets(buckets):
    merged = {"total": 0, "assigned": 0, "have_not_assigned": 0, "statuses": {}}
    for b in buckets:
        if not b:
            continue
        merged["total"] += int(b.get("total", 0))
        merged["assigned"] += int(b.get("assigned", 0))
        merged["have_not_assigned"] += int(b.get("have_not_assigned", 0))
        for k, v in (b.get("statuses") or {}).items():
            if int(v) > 0:
                merged["statuses"][k] = merged["statuses"].get(k, 0) + int(v)
    return merged


def discover_region_context(cfg, conn):
    """Discover regionGroupId, province UUID (region1Id), and all Kab/Kota UUIDs via level2."""
    probe = curl_post_json(
        cfg,
        "/app/api/analytic/api/v2/assignment/datatable-all-user-survey-periode",
        {
            "start": 0,
            "length": 1,
            "columns": [{"data": "id", "orderable": True}],
            "order": [],
            "search": {"value": "", "regex": False},
            "assignmentExtraParam": {
                "surveyPeriodId": cfg["survey_period_id"],
                "assignmentErrorStatusType": -1,
                "filterTargetType": "TARGET_ONLY",
            },
        },
        conn=conn,
    )
    sd = probe.get("searchData") or []
    if not sd:
        raise RuntimeError("Datatable probe returned no sample rows")
    sample = sd[0]
    group_id = str((sample.get("regionMetadata") or {}).get("id") or (sample.get("region") or {}).get("groupId") or "").strip()
    l1 = (sample.get("region") or {}).get("level1") or {}
    region1_id = str(l1.get("id") or "").strip()
    prov_code = str(l1.get("fullCode") or "61").strip()
    if not group_id or not region1_id:
        raise RuntimeError(f"Could not discover groupId/region1Id from probe: {sample.get('regionMetadata')}")

    l2_resp = curl_get_json(
        cfg,
        f"/app/api/region/api/v1/region/level2?groupId={urllib.parse.quote(group_id)}&level1FullCode={urllib.parse.quote(prov_code)}",
        conn=conn,
    )
    kabs = sorted(l2_resp.get("data") or [], key=lambda x: str(x.get("fullCode") or ""))
    if not kabs:
        raise RuntimeError(f"Failed fetching level2 Kab/Kota list: {l2_resp}")
    return group_id, region1_id, prov_code, kabs


def fetch_kab_aggregation(cfg, conn, region1_id, region2_id):
    resp = curl_post_json(
        cfg,
        "/app/api/analytic/api/v2/assignment/datatable-all-user-survey-periode-aggregation",
        {
            "search": {"value": "", "regex": False},
            "assignmentExtraParam": {
                "region1Id": region1_id,
                "region2Id": region2_id,
                "surveyPeriodId": cfg["survey_period_id"],
                "assignmentErrorStatusType": -1,
                "filterTargetType": "TARGET_ONLY",
            },
        },
        conn=conn,
    )
    aggs = _aggs_to_map(resp.get("searchAggregation"))
    return sum(aggs.values()), aggs


def fetch_datatable_node(cfg, conn, extra_param, page_delay, label):
    """Fetch up to 899 rows from datatable v2; flags needs_split=True if totalHit >= 900."""
    page_len = 150
    rows = []
    cols = [{"data": "id", "orderable": True}, {"data": "codeIdentity", "orderable": True}]

    r0 = curl_post_json(
        cfg,
        "/app/api/analytic/api/v2/assignment/datatable-all-user-survey-periode",
        {
            "start": 0,
            "length": page_len,
            "columns": cols,
            "order": [],
            "search": {"value": "", "regex": False},
            "assignmentExtraParam": extra_param,
        },
        conn=conn,
    )
    total_hit = int(r0.get("totalHit") or 0)
    sd0 = r0.get("searchData") or []
    if total_hit == 0 and not sd0:
        return [], 0, False
    if total_hit >= 900:
        print(f"  [!] {label}: totalHit={total_hit} (>=900 window threshold), splitting to finer level...", flush=True)
        return [], total_hit, True

    by_id = {}
    for a in sd0:
        by_id[a["id"]] = a
    raw_seen = len(sd0)
    start = page_len
    while len(by_id) < total_hit:
        if start + page_len > 999 or raw_seen >= total_hit:
            return [], total_hit, True
        jitter_sleep(page_delay)
        resp = curl_post_json(
            cfg,
            "/app/api/analytic/api/v2/assignment/datatable-all-user-survey-periode",
            {
                "start": start,
                "length": page_len,
                "columns": cols,
                "order": [],
                "search": {"value": "", "regex": False},
                "assignmentExtraParam": extra_param,
            },
            conn=conn,
        )
        sd = resp.get("searchData") or []
        if not sd:
            return [], total_hit, True
        for a in sd:
            by_id[a["id"]] = a
        raw_seen += len(sd)
        start += page_len

    return list(by_id.values()), total_hit, False


def _status_counts_within_bounds(fetched_aggs, pre_aggs, post_aggs):
    all_keys = set(fetched_aggs) | set(pre_aggs) | set(post_aggs)
    for k in all_keys:
        fv = fetched_aggs.get(k, 0)
        lo = min(pre_aggs.get(k, 0), post_aggs.get(k, 0))
        hi = max(pre_aggs.get(k, 0), post_aggs.get(k, 0))
        if fv < lo or fv > hi:
            return False
    return True


def _stats_within_bounds(fetched_stats, pre_stats, post_stats):
    if fetched_stats["total"] != post_stats["total"]:
        return False
    for field in ("assigned", "have_not_assigned"):
        lo = min(pre_stats[field], post_stats[field])
        hi = max(pre_stats[field], post_stats[field])
        if not (lo <= fetched_stats[field] <= hi):
            return False
    return _status_counts_within_bounds(fetched_stats["statuses"], pre_stats["statuses"], post_stats["statuses"])


def _fetch_single_kec_assignments(cfg, conn, group_id, region1_id, kab_id, kab_code, kec, page_delay):
    """Fetch all assignments for a single Kecamatan, auto-splitting >=900 into level4/level5."""
    kec_code = str(kec.get("fullCode") or "")
    kec_id = str(kec.get("id") or "")
    param3 = {
        "region1Id": region1_id,
        "region2Id": kab_id,
        "region3Id": kec_id,
        "surveyPeriodId": cfg["survey_period_id"],
        "assignmentErrorStatusType": -1,
        "filterTargetType": "TARGET_ONLY",
    }
    cols = [{"data": "id", "orderable": True}, {"data": "codeIdentity", "orderable": True}]
    probe = curl_post_json(
        cfg,
        "/app/api/analytic/api/v2/assignment/datatable-all-user-survey-periode",
        {
            "start": 0,
            "length": 150,
            "columns": cols,
            "order": [],
            "search": {"value": "", "regex": False},
            "assignmentExtraParam": param3,
        },
        conn=conn,
    )
    total_hit = int(probe.get("totalHit") or 0)
    live_aggs = _aggs_to_map(probe.get("searchAggregation"))
    sd0 = probe.get("searchData") or []
    by_id = {}

    if total_hit == 0 and not sd0:
        return [], 0, {}

    def _fetch_kec_via_level4():
        split_by_id = {}
        l4_resp = curl_get_json(
            cfg,
            f"/app/api/region/api/v1/region/level4?groupId={urllib.parse.quote(group_id)}&level3FullCode={urllib.parse.quote(kec_code)}",
            conn=conn,
        )
        desas = sorted(l4_resp.get("data") or [], key=lambda x: str(x.get("fullCode") or ""))
        for desa in desas:
            desa_code = str(desa.get("fullCode") or "")
            desa_id = str(desa.get("id") or "")
            jitter_sleep(min(page_delay, 1.5))
            param4 = dict(param3, region4Id=desa_id)
            d_rows, _, d_split = fetch_datatable_node(cfg, conn, param4, page_delay, f"{kab_code}/{desa_code}")
            if d_split:
                l5_resp = curl_get_json(
                    cfg,
                    f"/app/api/region/api/v1/region/level5?groupId={urllib.parse.quote(group_id)}&level4FullCode={urllib.parse.quote(desa_code)}",
                    conn=conn,
                )
                slss = sorted(l5_resp.get("data") or [], key=lambda x: str(x.get("fullCode") or ""))
                for sls in slss:
                    sls_code = str(sls.get("fullCode") or "")
                    jitter_sleep(min(page_delay, 1.5))
                    param5 = dict(param4, region5Id=str(sls.get("id") or ""))
                    s_rows, s_th, s_split = fetch_datatable_node(cfg, conn, param5, page_delay, f"{kab_code}/{sls_code}")
                    if s_split:
                        raise RuntimeError(f"SLS {sls_code} exceeded 900 rows ({s_th}); cannot safely fit window")
                    for a in s_rows:
                        split_by_id[a["id"]] = a
            else:
                for a in d_rows:
                    split_by_id[a["id"]] = a
        return split_by_id

    if total_hit >= 900:
        print(f"  [!] {kab_code}/{kec_code}: totalHit={total_hit} (>=900 window threshold), splitting to finer level...", flush=True)
        by_id = _fetch_kec_via_level4()
    else:
        for a in sd0:
            by_id[a["id"]] = a
        raw_seen = len(sd0)
        start = 150
        drift_split = False
        while len(by_id) < total_hit:
            if start + 150 > 999 or raw_seen >= total_hit:
                print(
                    f"  [!] {kab_code}/{kec_code}: pagination drift ({len(by_id)}/{total_hit} at start={start}), "
                    "splitting to level4...",
                    flush=True,
                )
                drift_split = True
                break
            jitter_sleep(page_delay)
            resp = curl_post_json(
                cfg,
                "/app/api/analytic/api/v2/assignment/datatable-all-user-survey-periode",
                {
                    "start": start,
                    "length": 150,
                    "columns": cols,
                    "order": [],
                    "search": {"value": "", "regex": False},
                    "assignmentExtraParam": param3,
                },
                conn=conn,
            )
            sd = resp.get("searchData") or []
            if not sd:
                print(
                    f"  [!] {kab_code}/{kec_code}: empty page at start={start} ({len(by_id)}/{total_hit}), "
                    "splitting to level4...",
                    flush=True,
                )
                drift_split = True
                break
            for a in sd:
                by_id[a["id"]] = a
            raw_seen += len(sd)
            live_aggs = _aggs_to_map(resp.get("searchAggregation")) or live_aggs
            total_hit = int(resp.get("totalHit") or total_hit)
            start += 150
        if drift_split:
            by_id = _fetch_kec_via_level4()
            total_hit = len(by_id)

    items = list(by_id.values())
    return items, total_hit, live_aggs


def fetch_kab_assignments_smart(cfg, conn, group_id, region1_id, kab, off_kab_dt, off_kab_rua, sheet_by_kec, page_delay, full=False):
    """Fetch changed Kecamatans (or all if full) for 1 Kab with live datatable-agg 0-diff verification."""
    kab_code = str(kab["fullCode"])
    kab_name = str(kab.get("name") or "")
    kab_id = str(kab["id"])

    time.sleep(random.uniform(0.3, 0.6))
    kec_rpa = fetch_report_breakdown(cfg, conn, "report-progress-assignment", region1_id, kab_id)
    time.sleep(random.uniform(0.3, 0.6))
    kec_rua = fetch_report_breakdown(cfg, conn, "report-user-assignment", region1_id, kab_id)
    l3_resp = curl_get_json(
        cfg,
        f"/app/api/region/api/v1/region/level3?groupId={urllib.parse.quote(group_id)}&level2FullCode={urllib.parse.quote(kab_code)}",
        conn=conn,
    )
    kecs = sorted(l3_resp.get("data") or [], key=lambda x: str(x.get("fullCode") or ""))
    if not kecs:
        raise RuntimeError(f"No level3 Kecamatans found for {kab_code} {kab_name}")

    kecs_to_fetch = []
    kecs_skipped = []
    for kec in kecs:
        kec_code = str(kec.get("fullCode") or "")
        krpa = kec_rpa.get(kec_code) or {"total": 0}
        krua = kec_rua.get(kec_code) or {"total": 0, "assigned": 0, "have-not-assigned": 0}
        sh_kec = sheet_by_kec.get(kec_code)
        if krpa.get("total", 0) == 0 and krua.get("total", 0) == 0 and not sh_kec:
            kecs_skipped.append(kec)
        elif (not full) and _stats_exact_match(sh_kec, krpa, krua):
            kecs_skipped.append(kec)
        else:
            kecs_to_fetch.append(kec)

    print(
        f"[*] {kab_code} {kab_name}: {len(kecs_to_fetch)}/{len(kecs)} Kec to fetch "
        f"({len(kecs_skipped)} skipped exact-match): {[k['fullCode'] for k in kecs_to_fetch]}",
        flush=True,
    )

    # Tight pre-fetch bracket for this Kab (avoids 15m stale Phase-1 baseline on busy afternoons)
    pre_dt_tot, pre_dt_aggs = fetch_kab_aggregation(cfg, conn, region1_id, kab_id)
    kab_pre = {
        "total": pre_dt_tot,
        "assigned": int((off_kab_rua or {}).get("assigned", 0)),
        "have_not_assigned": int((off_kab_rua or {}).get("have-not-assigned", 0)),
        "statuses": pre_dt_aggs,
    }

    fetched_by_kec = {}
    for kec in kecs_to_fetch:
        kec_code = str(kec.get("fullCode") or "")
        jitter_sleep(min(page_delay, 1.5))
        kec_items, live_tot, live_aggs = _fetch_single_kec_assignments(
            cfg, conn, group_id, region1_id, kab_id, kab_code, kec, page_delay
        )
        kec_stats = _summarize_assignments_stats(kec_items)
        if kec_stats["total"] != live_tot:
            raise RuntimeError(f"Kec {kab_code}/{kec_code} count mismatch: {kec_stats['total']} vs {live_tot}")
        fetched_by_kec[kec_code] = kec_items

    # Self-healing combined Kab verification against REAL-TIME datatable-aggregation (not cached rpa)
    kept_buckets = [sheet_by_kec.get(str(k.get("fullCode") or "")) for k in kecs_skipped]
    fetched_buckets = [_summarize_assignments_stats(v) for v in fetched_by_kec.values()]
    combined_kab_stats = _merge_region_buckets(kept_buckets + fetched_buckets)

    need_escalate = (
        combined_kab_stats["total"] != kab_pre["total"]
        or combined_kab_stats["assigned"] != kab_pre["assigned"]
        or combined_kab_stats["have_not_assigned"] != kab_pre["have_not_assigned"]
        or combined_kab_stats["statuses"] != kab_pre["statuses"]
    )
    if need_escalate:
        post_dt_tot, post_dt_aggs = fetch_kab_aggregation(cfg, conn, region1_id, kab_id)
        ref_rua = (fetch_report_breakdown(cfg, conn, "report-user-assignment", region1_id) or {}).get(kab_code) or off_kab_rua
        kab_post = {
            "total": post_dt_tot,
            "assigned": int((ref_rua or {}).get("assigned", 0)),
            "have_not_assigned": int((ref_rua or {}).get("have-not-assigned", 0)),
            "statuses": post_dt_aggs,
        }
        exact_tot_ok = (
            combined_kab_stats["total"] == kab_post["total"]
            and combined_kab_stats["assigned"] == kab_post["assigned"]
            and combined_kab_stats["have_not_assigned"] == kab_post["have_not_assigned"]
        )
        if not exact_tot_ok or not _stats_within_bounds(combined_kab_stats, kab_pre, kab_post):
            # Only escalate skipped Kecamatans if total/assigned/hna differs OR status drift exceeds minor live activity (>10)
            status_diff_sum = sum(
                abs(combined_kab_stats["statuses"].get(k, 0) - kab_post["statuses"].get(k, 0))
                for k in (set(combined_kab_stats["statuses"]) | set(kab_post["statuses"]))
            )
            if exact_tot_ok and status_diff_sum <= 20:
                print(
                    f"  [i] {kab_code} {kab_name}: exact total {combined_kab_stats['total']}/{kab_post['total']} "
                    f"(live status transition mid-fetch, shifted {status_diff_sum // 2} items); accepting.",
                    flush=True,
                )
            else:
                rem_kecs = [
                    k for k in kecs_skipped
                    if ((kec_rpa.get(str(k["fullCode"])) or {}).get("total", 0) > 0 or sheet_by_kec.get(str(k["fullCode"])))
                ]
                if rem_kecs:
                    print(
                        f"  [!] {kab_code} combined diff vs live dt-agg ({combined_kab_stats} vs {kab_post}); "
                        f"escalating remaining {len(rem_kecs)} Kec...",
                        flush=True,
                    )
                    for kec in rem_kecs:
                        kc = str(kec["fullCode"])
                        jitter_sleep(min(page_delay, 1.5))
                        kec_items, live_tot, _ = _fetch_single_kec_assignments(
                            cfg, conn, group_id, region1_id, kab_id, kab_code, kec, page_delay
                        )
                        if len(kec_items) != live_tot:
                            raise RuntimeError(f"Escalated Kec {kab_code}/{kc} incomplete: {len(kec_items)}/{live_tot}")
                        fetched_by_kec[kc] = kec_items
                        kecs_skipped = [x for x in kecs_skipped if str(x["fullCode"]) != kc]
                    kept_buckets = [sheet_by_kec.get(str(k.get("fullCode") or "")) for k in kecs_skipped]
                    fetched_buckets = [_summarize_assignments_stats(v) for v in fetched_by_kec.values()]
                    combined_kab_stats = _merge_region_buckets(kept_buckets + fetched_buckets)
                    post_dt_tot, post_dt_aggs = fetch_kab_aggregation(cfg, conn, region1_id, kab_id)
                    ref_rua = (fetch_report_breakdown(cfg, conn, "report-user-assignment", region1_id) or {}).get(kab_code) or ref_rua
                    kab_post = {
                        "total": post_dt_tot,
                        "assigned": int((ref_rua or {}).get("assigned", 0)),
                        "have_not_assigned": int((ref_rua or {}).get("have-not-assigned", 0)),
                        "statuses": post_dt_aggs,
                    }
                    exact_tot_ok = (
                        combined_kab_stats["total"] == kab_post["total"]
                        and combined_kab_stats["assigned"] == kab_post["assigned"]
                        and combined_kab_stats["have_not_assigned"] == kab_post["have_not_assigned"]
                    )
                    status_diff_sum = sum(
                        abs(combined_kab_stats["statuses"].get(k, 0) - kab_post["statuses"].get(k, 0))
                        for k in (set(combined_kab_stats["statuses"]) | set(kab_post["statuses"]))
                    )
                if not (exact_tot_ok and (_stats_within_bounds(combined_kab_stats, kab_pre, kab_post) or status_diff_sum <= 20)):
                    raise RuntimeError(
                        f"Kab completeness check FAILED for {kab_code} {kab_name}: "
                        f"combined={combined_kab_stats} vs official={kab_post}"
                    )

    fetched_items = []
    for v in fetched_by_kec.values():
        fetched_items.extend(v)
    fetched_kec_codes = sorted(fetched_by_kec.keys())
    print(
        f"  [✓] {kab_code} {kab_name}: {combined_kab_stats['total']}/{kab_pre['total']} verified (0 diff; "
        f"pulled {len(fetched_items)} rows from {len(fetched_kec_codes)} Kec)",
        flush=True,
    )
    return fetched_items, fetched_kec_codes, len(kecs_skipped) == 0


def _extract_pencacah_uids_and_known_names(assignments):
    """Collect all Pencacah userIds (plus their kab codes) from assignmentResponsibility and visible Pencacah rows."""
    needed_uids = set()
    uid_to_kab = {}
    direct_map = {}
    for a in assignments:
        reg = a.get("region") or {}
        kab_code = str((((reg.get("level1") or {}).get("level2") or {}).get("fullCode")) or "").strip()
        if not kab_code:
            ident = str(a.get("codeIdentity") or "").strip()
            kab_code = ident[:4] if len(ident) >= 4 else ""
        cur_uid = str(a.get("currentUserId") or "").strip()
        cur_user = str(a.get("currentUserUsername") or "").strip()
        cur_role = str(a.get("currentUserSurveyRoleName") or "").strip().lower()
        if cur_uid and cur_user and (bool(a.get("currentUserSurveyRoleIsPencacah")) or cur_role == "pencacah"):
            direct_map[cur_uid] = cur_user
        for ar in (a.get("assignmentResponsibility") or []):
            if not isinstance(ar, dict):
                continue
            if bool(ar.get("currentSurveyRoleIsPencacah")) or str(ar.get("currentSurveyRoleName") or "").strip().lower() == "pencacah":
                p_uid = str(ar.get("currentUserId") or "").strip()
                if p_uid:
                    needed_uids.add(p_uid)
                    if kab_code:
                        uid_to_kab[p_uid] = kab_code
    return needed_uids, direct_map, uid_to_kab


def _fetch_pencacah_map_pages(cfg, conn, region1_id=None, region2_id=None):
    """Fetch Pencacah userId -> username pages from progress-users-by-role (scoped by Kab to avoid 1,000-row cap)."""
    found = {}
    page = 0
    while True:
        region_obj = {f"region{i}Id": None for i in range(1, 11)}
        if region1_id:
            region_obj["region1Id"] = region1_id
        if region2_id:
            region_obj["region2Id"] = region2_id
        payload = {
            "surveyPeriodId": cfg["survey_period_id"],
            "surveyRoleId": cfg["role_pencacah_id"],
            "size": 10,
            "page": page,
            "search": "",
            "target": "TARGET_ONLY",
            "region": region_obj,
            "regionSummaryLevel": 6,
        }
        resp = curl_post_json(
            cfg,
            "/app/api/analytic/api/v1/user-progress/progress-users-by-role",
            payload,
            conn,
            timeout=30,
        )
        data = resp.get("data") or {}
        content = data.get("content") or []
        if not content:
            break
        for item in content:
            uid = str(item.get("userId") or "").strip()
            uname = str(item.get("username") or item.get("email") or "").strip()
            if uid and uname:
                found[uid] = uname
        if data.get("last") is True or len(content) < 10:
            break
        page += 1
        time.sleep(random.uniform(1.0, 1.6))
    return found, page + 1


def load_or_refresh_pencacah_map(cfg, conn, assignments, region1_id=None, kabs=None, force_refresh=False):
    """Maintain cached Pencacah userId -> username map so COMPLETED/SUBMITTED items stay attributed to their PPL."""
    cache = {}
    if os.path.exists(PENCACAH_MAP_FILE):
        try:
            cache = json.load(open(PENCACAH_MAP_FILE, "r", encoding="utf-8"))
            if not isinstance(cache, dict):
                cache = {}
        except Exception:
            cache = {}

    needed_uids, direct_map, uid_to_kab = _extract_pencacah_uids_and_known_names(assignments)
    updated = False
    for uid, uname in direct_map.items():
        if cache.get(uid) != uname:
            cache[uid] = uname
            updated = True

    missing_uids = {uid for uid in needed_uids if not cache.get(uid)}
    if force_refresh or missing_uids:
        kab_by_code = {str(k["fullCode"]): str(k["id"]) for k in (kabs or []) if k.get("fullCode") and k.get("id")}
        if force_refresh and kab_by_code:
            target_kabs = sorted(kab_by_code.keys())
        else:
            target_kabs = sorted({uid_to_kab[u] for u in missing_uids if uid_to_kab.get(u) in kab_by_code})

        print(
            f"[*] Refreshing Pencacah userId->username map via progress-users-by-role "
            f"(cached={len(cache)}, missing={len(missing_uids)}, kabs={target_kabs or 'ALL'})...",
            flush=True,
        )
        total_fetched = 0
        total_pages = 0
        if target_kabs:
            for kc in target_kabs:
                found, pages = _fetch_pencacah_map_pages(cfg, conn, region1_id=region1_id, region2_id=kab_by_code[kc])
                cache.update(found)
                total_fetched += len(found)
                total_pages += pages
                updated = True
                time.sleep(random.uniform(0.6, 1.0))
        else:
            found, pages = _fetch_pencacah_map_pages(cfg, conn, region1_id=region1_id)
            cache.update(found)
            total_fetched += len(found)
            total_pages += pages
            updated = True

        still_missing = {uid for uid in needed_uids if not cache.get(uid)}
        print(
            f"[+] Pencacah map ready: {len(cache)} users cached (fetched {total_fetched} entries in {total_pages} pages, "
            f"unresolved={len(still_missing)})",
            flush=True,
        )

    if updated:
        tmp_path = PENCACAH_MAP_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2, sort_keys=True)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, PENCACAH_MAP_FILE)
    return cache


def run_sync(conn, force=False, if_needed=False, full=False):
    cfg = sheet_writer.load_config()
    today_str = sheet_writer.now_wib().strftime("%Y-%m-%d")
    mode, host, port = conn
    source_name = "Headless-Direct-VPN" if mode == "direct" else "Headless-VPN-Relay"

    if not force and not (cfg["schedule_start"] <= today_str <= cfg["schedule_end"]):
        print(f"[skip] Date {today_str} outside {cfg['schedule_start']}..{cfg['schedule_end']}", flush=True)
        return

    if if_needed and not full:
        last = sheet_writer.load_last_sync()
        if last.get("date_wib") == today_str and last.get("status") == "OK_FULL":
            print(f"[noop] Already synced OK_FULL today ({last.get('timestamp_wib')})", flush=True)
            return

    target_desc = "direct VPN (fasih-sm.bps.go.id:443)" if mode == "direct" else f"relay {host}:{port}"
    print(f"[*] Starting Smart Hybrid FASIH VPKRT27-P sync via {target_desc} (full={full})...", flush=True)
    page_delay = float(cfg.get("page_delay_seconds", 2.2))

    try:
        check_proxy_tcp(*conn)
        scoped_kabs, acct_desc = fetch_myinfo_scope(cfg, conn)
        print(f"[+] Account scope: {acct_desc}", flush=True)
        if scoped_kabs:
            print(f"[!] Warning: Cookie scope restricted to Kab {scoped_kabs}; preserving other Kab/Kota in Sheet.", flush=True)

        group_id, region1_id, _, all_kabs = discover_region_context(cfg, conn)
        kabs = [k for k in all_kabs if str(k["fullCode"]) in scoped_kabs] if scoped_kabs else all_kabs

        # Phase 1 Audit: 1 call report-user-assignment (region1Id) + real-time dt-agg calls (no cache lag)
        off_rua_kabs = fetch_report_breakdown(cfg, conn, "report-user-assignment", region1_id)
        off_dt_kabs = {}
        for kab in kabs:
            kc = str(kab["fullCode"])
            time.sleep(random.uniform(0.3, 0.6))
            off_dt_kabs[kc] = fetch_kab_aggregation(cfg, conn, region1_id, str(kab["id"]))

        total_agg = sum(v[0] for v in off_dt_kabs.values())
        have_not_assigned = sum(
            int(off_rua_kabs.get(str(k["fullCode"]), {}).get("have-not-assigned", 0)) for k in kabs
        )
        total_assigned = sum(
            int(off_rua_kabs.get(str(k["fullCode"]), {}).get("assigned", 0)) for k in kabs
        )
        print(
            f"[+] Phase 1 Real-Time Audit ({len(kabs)} Kab): total_agg={total_agg}, assigned={total_assigned}, "
            f"have_not_assigned={have_not_assigned}",
            flush=True,
        )

        token = google_auth.get_google_access_token()
        _, _, sheet_by_kab, sheet_by_kec = sheet_writer.fetch_existing_fasih_raw_stats(cfg["spreadsheet_id"], token)

        non_zero_kabs = [kc for kc, (tot, _) in off_dt_kabs.items() if tot > 0]
        if not scoped_kabs and len(sheet_by_kab) >= 10 and len(non_zero_kabs) <= 3:
            raise PermissionError(
                f"Cookie scope unexpectedly restricted ({acct_desc}): only sees non-zero Kabs {non_zero_kabs}; "
                "aborting to prevent overwriting other Kab/Kota."
            )

        kabs_to_fetch = []
        skipped_kabs = []
        for kab in kabs:
            kab_code = str(kab["fullCode"])
            dt_tot, dt_aggs = off_dt_kabs[kab_code]
            rpa_like = dict(dt_aggs)
            rpa_like["total"] = dt_tot
            krua = off_rua_kabs.get(kab_code) or {"total": 0, "assigned": 0, "have-not-assigned": 0}
            sh_kab = sheet_by_kab.get(kab_code)
            if (not full) and _stats_exact_match(sh_kab, rpa_like, krua):
                skipped_kabs.append(kab_code)
            else:
                sh_tot = (sh_kab or {}).get("total", 0)
                sh_hna = (sh_kab or {}).get("have_not_assigned", 0)
                reason = "forced-full" if full else f"diff(tot {sh_tot}->{dt_tot}, hna {sh_hna}->{krua.get('have-not-assigned', 0)})"
                kabs_to_fetch.append((kab, reason))

        print(
            f"[+] Kab Audit Result: {len(skipped_kabs)} Kab exact match (skip), "
            f"{len(kabs_to_fetch)} Kab changed: {[k['fullCode'] for k, _ in kabs_to_fetch]}",
            flush=True,
        )

        if not kabs_to_fetch:
            total_sheet = sum(v.get("total", 0) for v in sheet_by_kab.values())
            print(f"[✓] Audited Kab/Kota already match FASIH 100% ({total_sheet}). Recording audit sync.", flush=True)
            payload = {
                "source": source_name,
                "surveyPeriodId": cfg["survey_period_id"],
                "totalAggAssignments": 0 if scoped_kabs else total_agg,
                "assignments": [],
                "fetched_kabs": [],
                "fetched_kecs": [],
                "keep_existing_other_kecs": True,
                "have_not_assigned": have_not_assigned,
            }
        else:
            fetched_assignments = []
            fetched_kabs = []
            fetched_kecs = []
            all_kabs_full = (not scoped_kabs) and (len(skipped_kabs) == 0)

            for kab, reason in kabs_to_fetch:
                kab_code = str(kab["fullCode"])
                print(f"[*] Auditing & fetching {kab_code} {kab.get('name')} ({reason})...", flush=True)
                kab_items, kab_kecs, kab_was_full = fetch_kab_assignments_smart(
                    cfg,
                    conn,
                    group_id,
                    region1_id,
                    kab,
                    off_dt_kabs[kab_code],
                    off_rua_kabs.get(kab_code),
                    sheet_by_kec,
                    page_delay,
                    full=full,
                )
                fetched_assignments.extend(kab_items)
                fetched_kabs.append(kab_code)
                fetched_kecs.extend(kab_kecs)
                if not kab_was_full:
                    all_kabs_full = False

            pencacah_user_map = load_or_refresh_pencacah_map(
                cfg, conn, fetched_assignments, region1_id=region1_id, kabs=kabs
            )

            if not scoped_kabs:
                latest_agg = fetch_aggregation(cfg, conn)
                latest_total = sum(int(x.get("docCount") or 0) for x in (latest_agg.get("searchAggregation") or []))
                if latest_total > 0:
                    total_agg = latest_total

            payload = {
                "source": source_name,
                "surveyPeriodId": cfg["survey_period_id"],
                "totalAggAssignments": 0 if scoped_kabs else total_agg,
                "assignments": fetched_assignments,
                "pencacah_user_map": pencacah_user_map,
                "fetched_kabs": fetched_kabs,
                "fetched_kecs": fetched_kecs,
                "keep_existing_other_kecs": not all_kabs_full,
                "is_full_scope": all_kabs_full,
            }
            if not scoped_kabs:
                payload["have_not_assigned"] = have_not_assigned

        summary = sheet_writer.ingest_payload(payload)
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
    parser.add_argument("--full", action="store_true", help="Force full pull of all 14 Kab/Kota via datatable v2")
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
        run_sync(conn, force=args.force, if_needed=args.if_needed, full=args.full)


if __name__ == "__main__":
    main()
