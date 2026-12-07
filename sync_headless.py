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


def fetch_user_assignment_summary(cfg, conn):
    resp = curl_post_json(
        cfg,
        "/app/api/analytic/api/v2/assignment/report-user-assignment",
        {
            "surveyPeriodId": cfg["survey_period_id"],
            "assignmentStatusAlias": None,
            "assignmentErrorStatusType": -1,
            "data1": None, "data2": None, "data3": None, "data4": None, "data5": None,
            "data6": None, "data7": None, "data8": None, "data9": None, "data10": None,
            "regionId": None, "currentUserId": None, "userIdResponsibility": None,
        },
        conn=conn,
    )
    out = {}
    if isinstance(resp, list) and resp:
        for item in resp[0].get("values") or []:
            lbl = str(item.get("label") or "").strip()
            if lbl:
                out[lbl] = int(item.get("value") or 0)
    return out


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

    rows.extend(sd0)
    start = page_len
    while len(rows) < total_hit:
        if start + page_len > 999:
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
            raise RuntimeError(f"Empty datatable page at start={start} for {label} ({len(rows)}/{total_hit})")
        rows.extend(sd)
        start += page_len

    return rows, total_hit, False


def _status_counts_within_bounds(fetched_aggs, pre_aggs, post_aggs):
    all_keys = set(fetched_aggs) | set(pre_aggs) | set(post_aggs)
    for k in all_keys:
        fv = fetched_aggs.get(k, 0)
        lo = min(pre_aggs.get(k, 0), post_aggs.get(k, 0))
        hi = max(pre_aggs.get(k, 0), post_aggs.get(k, 0))
        if fv < lo or fv > hi:
            return False
    return True


def fetch_kab_assignments(cfg, conn, group_id, region1_id, kab, official_total, official_aggs, page_delay):
    """Fetch all assignments for one Kab/Kota using region3Id/region4Id/region5Id with strict 0-diff verification."""
    kab_code = str(kab["fullCode"])
    kab_name = str(kab.get("name") or "")
    kab_id = str(kab["id"])

    l3_resp = curl_get_json(
        cfg,
        f"/app/api/region/api/v1/region/level3?groupId={urllib.parse.quote(group_id)}&level2FullCode={urllib.parse.quote(kab_code)}",
        conn=conn,
    )
    kecs = sorted(l3_resp.get("data") or [], key=lambda x: str(x.get("fullCode") or ""))
    if not kecs:
        raise RuntimeError(f"No level3 Kecamatans found for {kab_code} {kab_name}")

    by_id = {}
    for kec in kecs:
        kec_code = str(kec.get("fullCode") or "")
        kec_id = str(kec.get("id") or "")
        jitter_sleep(min(page_delay, 1.8))
        param3 = {
            "region1Id": region1_id,
            "region2Id": kab_id,
            "region3Id": kec_id,
            "surveyPeriodId": cfg["survey_period_id"],
            "assignmentErrorStatusType": -1,
            "filterTargetType": "TARGET_ONLY",
        }
        rows, th, needs_split = fetch_datatable_node(cfg, conn, param3, page_delay, f"{kab_code}/{kec_code}")
        if needs_split:
            l4_resp = curl_get_json(
                cfg,
                f"/app/api/region/api/v1/region/level4?groupId={urllib.parse.quote(group_id)}&level3FullCode={urllib.parse.quote(kec_code)}",
                conn=conn,
            )
            desas = sorted(l4_resp.get("data") or [], key=lambda x: str(x.get("fullCode") or ""))
            for desa in desas:
                desa_code = str(desa.get("fullCode") or "")
                desa_id = str(desa.get("id") or "")
                jitter_sleep(min(page_delay, 1.8))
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
                        jitter_sleep(min(page_delay, 1.8))
                        param5 = dict(param4, region5Id=str(sls.get("id") or ""))
                        s_rows, s_th, s_split = fetch_datatable_node(cfg, conn, param5, page_delay, f"{kab_code}/{sls_code}")
                        if s_split:
                            raise RuntimeError(f"SLS {sls_code} exceeded 900 rows ({s_th}); cannot safely fit window")
                        for a in s_rows:
                            by_id[a["id"]] = a
                else:
                    for a in d_rows:
                        by_id[a["id"]] = a
        else:
            for a in rows:
                by_id[a["id"]] = a

    fetched_list = list(by_id.values())
    fetched_total = len(fetched_list)
    fetched_aggs = {}
    for a in fetched_list:
        st = str(a.get("assignmentStatusAlias") or "").strip()
        if st:
            fetched_aggs[st] = fetched_aggs.get(st, 0) + 1

    if fetched_total != official_total or fetched_aggs != official_aggs:
        post_total, post_aggs = fetch_kab_aggregation(cfg, conn, region1_id, kab_id)
        if fetched_total != post_total or not _status_counts_within_bounds(fetched_aggs, official_aggs, post_aggs):
            raise RuntimeError(
                f"Completeness check FAILED for {kab_code} {kab_name}: "
                f"fetched={fetched_total} ({fetched_aggs}) vs official={post_total} ({post_aggs})"
            )

    print(f"  [✓] {kab_code} {kab_name}: {fetched_total}/{official_total} verified (0 diff)", flush=True)
    return fetched_list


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
        agg = fetch_aggregation(cfg, conn)
        total_agg = sum(int(x.get("docCount") or 0) for x in (agg.get("searchAggregation") or []))
        user_assign = fetch_user_assignment_summary(cfg, conn)
        have_not_assigned = user_assign.get("have-not-assigned")
        print(f"[+] Province Aggregation: total_agg={total_agg}, user_assign={user_assign}", flush=True)

        last_sync = sheet_writer.load_last_sync()
        prev_hna = last_sync.get("have_not_assigned")
        reassign_changed = (prev_hna is not None and have_not_assigned is not None and int(prev_hna) != int(have_not_assigned))
        if reassign_changed:
            print(f"[!] Assignment count changed ({prev_hna} -> {have_not_assigned} unassigned); forcing full Kab refresh.", flush=True)

        token = google_auth.get_google_access_token()
        _, _, sheet_by_kab = sheet_writer.fetch_existing_fasih_raw_by_kab(cfg["spreadsheet_id"], token)

        group_id, region1_id, _, kabs = discover_region_context(cfg, conn)
        kab_official = {}
        kabs_to_fetch = []
        skipped_kabs = []

        for kab in kabs:
            kab_code = str(kab["fullCode"])
            time.sleep(random.uniform(0.35, 0.75))
            off_tot, off_aggs = fetch_kab_aggregation(cfg, conn, region1_id, str(kab["id"]))
            kab_official[kab_code] = (off_tot, off_aggs)

            sh = sheet_by_kab.get(kab_code) or {"total": 0, "statuses": {}}
            sh_statuses = {k: v for k, v in (sh.get("statuses") or {}).items() if v}
            exact_match = (sh.get("total") == off_tot and sh_statuses == off_aggs)

            if full or reassign_changed or not exact_match:
                reason = "forced-full" if (full or reassign_changed) else f"diff(sheet={sh.get('total')}, official={off_tot})"
                kabs_to_fetch.append((kab, reason))
            else:
                skipped_kabs.append(kab_code)

        print(f"[+] Phase 1 Audit: {len(skipped_kabs)} Kab exact match (skip), {len(kabs_to_fetch)} Kab to fetch: {[k['fullCode'] for k, _ in kabs_to_fetch]}", flush=True)

        if not kabs_to_fetch:
            total_sheet = sum(v.get("total", 0) for v in sheet_by_kab.values())
            print(f"[✓] All 14 Kab/Kota already match FASIH 100% ({total_sheet}/{total_agg}). Rewriting audit sync.", flush=True)
            payload = {
                "source": source_name,
                "surveyPeriodId": cfg["survey_period_id"],
                "totalAggAssignments": total_agg,
                "assignments": [],
                "fetched_kabs": [],
                "keep_existing_other_kabs": True,
            }
        else:
            fetched_assignments = []
            fetched_kabs = []
            for kab, reason in kabs_to_fetch:
                kab_code = str(kab["fullCode"])
                off_tot, off_aggs = kab_official[kab_code]
                print(f"[*] Fetching {kab_code} {kab.get('name')} ({reason})...", flush=True)
                kab_rows = fetch_kab_assignments(cfg, conn, group_id, region1_id, kab, off_tot, off_aggs, page_delay)
                fetched_assignments.extend(kab_rows)
                fetched_kabs.append(kab_code)

            payload = {
                "source": source_name,
                "surveyPeriodId": cfg["survey_period_id"],
                "totalAggAssignments": total_agg,
                "assignments": fetched_assignments,
                "fetched_kabs": fetched_kabs,
                "keep_existing_other_kabs": len(skipped_kabs) > 0,
                "is_full_scope": len(skipped_kabs) == 0,
            }

        if have_not_assigned is not None:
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
