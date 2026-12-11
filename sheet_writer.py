#!/usr/bin/env python3
"""Google Sheets writer and smart-merge engine for VPKRT27-P (SPKRT) monitoring."""

import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import google_auth

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
LAST_SYNC_PATH = os.path.join(BASE_DIR, "last_sync.json")

WIB = timezone(timedelta(hours=7))

FASIH_RAW_BASE_HEADERS = [
    "Kode Sub-SLS (16 Digit)",
    "Username / Email Pencacah",
    "User ID",
    "Role",
    "Total Assignment",
    "OPEN",
    "DRAFT",
    "SUBMITTED BY Pencacah",
    "APPROVED BY Pengawas",
    "REJECTED BY Pengawas",
    "REVOKED BY Pengawas",
    "EDITED BY Pengawas",
    "SUBMITTED RESPONDENT",
    "Status Lainnya",
    "Detail Status Lain",
    "Last Sync (WIB)",
]

KNOWN_STATUS_KEYS = [
    "OPEN",
    "DRAFT",
    "SUBMITTED BY Pencacah",
    "APPROVED BY Pengawas",
    "REJECTED BY Pengawas",
    "REVOKED BY Pengawas",
    "EDITED BY Pengawas",
    "SUBMITTED RESPONDENT",
]


def col_index_to_letter(idx_zero_based):
    """Convert 0-based column index to A1 column letters (0 -> A, 16 -> Q, 18 -> S)."""
    n = idx_zero_based + 1
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def load_config():
    """Load config from config.json (if present) and override any field via environment/.env variables."""
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)

    env_str_map = {
        "SPREADSHEET_ID": "spreadsheet_id",
        "ALOKASI_SPREADSHEET_ID": "alokasi_spreadsheet_id",
        "ALOKASI_RANGE": "alokasi_range",
        "FASIH_SURVEY_ID": "survey_id",
        "FASIH_SURVEY_PERIOD_ID": "survey_period_id",
        "FASIH_ROLE_PENCACAH_ID": "role_pencacah_id",
        "FASIH_ROLE_PENGAWAS_ID": "role_pengawas_id",
        "FASIH_MODE": "mode",
        "FASIH_PROXY_HOST": "proxy_host",
        "FASIH_SCHEDULE_START": "schedule_start",
        "FASIH_SCHEDULE_END": "schedule_end",
        "TARGET_DATE_START": "target_date_start",
        "TARGET_DATE_END": "target_date_end",
        "TOTAL_REGION_CODE": "total_region_code",
        "TOTAL_REGION_LABEL": "total_region_label",
        "MONITORING_TITLE": "monitoring_title",
    }
    for env_key, cfg_key in env_str_map.items():
        val = google_auth.get_env_or_dotenv(env_key, "")
        if val != "":
            cfg[cfg_key] = val

    tabs_env = google_auth.get_env_or_dotenv("ALOKASI_KAB_TABS", "")
    if tabs_env:
        cfg["alokasi_kab_tabs"] = [t.strip() for t in tabs_env.split(",") if t.strip()]

    port_env = google_auth.get_env_or_dotenv("FASIH_PROXY_PORT", "")
    if port_env:
        cfg["proxy_port"] = int(port_env)

    delay_env = google_auth.get_env_or_dotenv("FASIH_PAGE_DELAY_SECONDS", "")
    if delay_env:
        cfg["page_delay_seconds"] = float(delay_env)

    cfg.setdefault("alokasi_range", "A2:V150")
    cfg.setdefault("mode", "relay" if cfg.get("proxy_host") else "direct")
    cfg.setdefault("proxy_host", "")
    cfg.setdefault("proxy_port", 8889 if cfg["mode"] == "relay" else 443)
    cfg.setdefault("page_delay_seconds", 2.8)
    cfg.setdefault("schedule_start", "2026-12-05")
    cfg.setdefault("schedule_end", "2026-12-14")
    cfg.setdefault("target_date_start", "2026-12-05")
    cfg.setdefault("target_date_end", "2026-12-12")
    cfg.setdefault("total_region_code", "ALL")
    cfg.setdefault("total_region_label", "TOTAL SEMUA WILAYAH")
    cfg.setdefault("monitoring_title", "MONITORING PROGRES FASIH-SM - LEVEL PETUGAS & SUB-SLS")
    return cfg


def now_wib():
    return datetime.now(WIB)


def load_last_sync():
    if not os.path.exists(LAST_SYNC_PATH):
        return {}
    try:
        with open(LAST_SYNC_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_last_sync(info):
    with open(LAST_SYNC_PATH, "w", encoding="utf-8") as f:
        json.dump(info, f, indent=2)


def get_discord_webhook_url():
    return google_auth.get_env_or_dotenv("DISCORD_WEBHOOK_URL", "")


def send_discord_alert(title, message):
    webhook = get_discord_webhook_url()
    if not webhook:
        return False
    try:
        payload = json.dumps({"content": f"**[FASIH VPKRT27-P Sync] {title}**\n{message}"}).encode("utf-8")
        req = urllib.request.Request(
            webhook,
            data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "fasih-spkrt-sync/1.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10):
            return True
    except Exception as e:
        print(f"[!] Warning: Discord alert failed: {e}", flush=True)
        return False


def sheets_request(method, url, token, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Authorization": f"Bearer {token}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def _resolve_assignment_actor(a, pencacah_user_map=None):
    """Resolve the original Pencacah (username, uid, role) even after submission/approval shifts currentUser to Pengawas."""
    cur_username = str(a.get("currentUserUsername") or "").strip()
    cur_uid = str(a.get("currentUserId") or "").strip()
    cur_role = str(a.get("currentUserSurveyRoleName") or "").strip()
    is_cur_pencacah = bool(a.get("currentUserSurveyRoleIsPencacah")) or cur_role.lower() == "pencacah"

    # 1. Inspect assignmentResponsibility to preserve the Pencacah identity across SUBMITTED / COMPLETED states
    resp_list = a.get("assignmentResponsibility") or []
    pencacah_entries = [
        ar for ar in resp_list
        if isinstance(ar, dict)
        and (
            bool(ar.get("currentSurveyRoleIsPencacah"))
            or str(ar.get("currentSurveyRoleName") or "").strip().lower() == "pencacah"
        )
    ]
    if pencacah_entries:
        active_entries = [ar for ar in pencacah_entries if ar.get("isActive", True)]
        chosen = (active_entries or pencacah_entries)[-1]
        p_uid = str(chosen.get("currentUserId") or "").strip()
        if p_uid:
            if is_cur_pencacah and cur_uid == p_uid and cur_username:
                return cur_username, p_uid, "Pencacah"
            mapped = str((pencacah_user_map or {}).get(p_uid) or "").strip()
            if mapped:
                return mapped, p_uid, "Pencacah"

    # 2. Fallback to currentUser fields (e.g., unassigned or Pencacah UID not yet in map)
    if not cur_username:
        return "(Belum Assign)", cur_uid, (cur_role or "Belum Assign")
    return cur_username, cur_uid, (cur_role or "Pencacah")


def parse_assignments_to_records(assignments, pencacah_user_map=None):
    """Aggregate raw datatable assignment objects into (Sub-SLS, Pencacah, role) records + extra statuses."""
    grouped = {}
    extra_statuses = set()
    for a in assignments:
        reg = a.get("region") or {}
        l6 = (((reg.get("level1") or {}).get("level2") or {}).get("level3") or {}).get("level4") or {}
        l5 = l6.get("level5") or {}
        subsls = l5.get("level6") or {}
        code = str(subsls.get("fullCode") or l5.get("fullCode") or "").strip()
        if not code:
            ident = str(a.get("codeIdentity") or "").strip()
            code = ident.split(" - ", 1)[0].strip()
        if not code:
            continue

        username, uid, role = _resolve_assignment_actor(a, pencacah_user_map)

        status = str(a.get("assignmentStatusAlias") or "").strip()
        key = (code, username, uid, role)
        rec = grouped.get(key)
        if rec is None:
            rec = {
                "code": code,
                "username": username,
                "uid": uid,
                "role": role,
                "total": 0,
                "counts": {k: 0 for k in KNOWN_STATUS_KEYS},
                "other_total": 0,
                "others": {},
            }
            grouped[key] = rec

        rec["total"] += 1
        if status in rec["counts"]:
            rec["counts"][status] += 1
        elif status:
            rec["others"][status] = rec["others"].get(status, 0) + 1
            rec["other_total"] += 1
            extra_statuses.add(status)

    records = list(grouped.values())
    return records, sorted(extra_statuses)


def compute_region_stats(rows, extra_cols, prefix_len=4):
    """Aggregate total, assigned, have_not_assigned, and per-status counts keyed by region code prefix."""
    stats = {}
    for row in rows:
        code = str(row[0]).strip()
        if len(code) < prefix_len:
            continue
        key = code[:prefix_len]
        bucket = stats.setdefault(key, {"total": 0, "assigned": 0, "have_not_assigned": 0, "statuses": {}})
        tot = int(row[4])
        bucket["total"] += tot
        is_unassigned = (str(row[1]).strip() == "(Belum Assign)" or str(row[3]).strip() == "Belum Assign")
        if is_unassigned:
            bucket["have_not_assigned"] += tot
        else:
            bucket["assigned"] += tot
        for i, k in enumerate(KNOWN_STATUS_KEYS):
            val = int(row[5 + i])
            if val:
                bucket["statuses"][k] = bucket["statuses"].get(k, 0) + val
        for j, st in enumerate(extra_cols):
            val = int(row[16 + j])
            if val:
                bucket["statuses"][st] = bucket["statuses"].get(st, 0) + val
    return stats


def fetch_existing_fasih_raw_stats(spreadsheet_id, token):
    """Read current FASIH_Raw sheet and return (extra_cols, rows, by_kab, by_kec)."""
    read_rng = urllib.parse.quote("FASIH_Raw!A1:ZZ")
    read_url = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{read_rng}"
    existing_resp = sheets_request("GET", read_url, token)
    all_existing = existing_resp.get("values", [])
    existing_header = all_existing[0] if all_existing else []
    extra_cols = [str(h).strip() for h in existing_header[16:] if str(h).strip()]
    existing_rows = [normalize_existing_row(r, extra_cols) for r in all_existing[1:] if r and str(r[0]).strip()]
    return (
        extra_cols,
        existing_rows,
        compute_region_stats(existing_rows, extra_cols, prefix_len=4),
        compute_region_stats(existing_rows, extra_cols, prefix_len=7),
    )


def fetch_existing_fasih_raw_by_kab(spreadsheet_id, token):
    """Backward-compatible wrapper returning per-Kab FASIH_Raw stats."""
    extra_cols, existing_rows, per_kab, _ = fetch_existing_fasih_raw_stats(spreadsheet_id, token)
    return extra_cols, existing_rows, per_kab


def parse_users_to_records(users):
    """Flatten progress-users-by-role entries into structured dicts + discovered extra status names."""
    records = []
    extra_statuses = set()
    for u in users:
        uid = str(u.get("userId") or "")
        username = str(u.get("username") or u.get("email") or "").strip()
        role = str(u.get("roleName") or "Pencacah").strip()
        for reg in u.get("regionSummary") or []:
            code = str(reg.get("regionCode") or "").strip()
            if not code:
                continue
            counts = {k: 0 for k in KNOWN_STATUS_KEYS}
            others = {}
            for sb in reg.get("statusBreakdown") or []:
                st = str(sb.get("status") or "").strip()
                cnt = int(sb.get("count") or 0)
                if st in counts:
                    counts[st] += cnt
                elif st:
                    others[st] = others.get(st, 0) + cnt
                    extra_statuses.add(st)
            other_total = sum(others.values())
            total = int(reg.get("total") or (sum(counts.values()) + other_total))
            records.append({
                "code": code,
                "username": username,
                "uid": uid,
                "role": role,
                "total": total,
                "counts": counts,
                "other_total": other_total,
                "others": others,
            })
    return records, sorted(extra_statuses)


def records_to_rows(records, extra_cols, ts_str):
    rows = []
    for rec in records:
        detail = "; ".join(f"{k}: {v}" for k, v in sorted(rec["others"].items()) if v)
        row = [
            rec["code"],
            rec["username"],
            rec["uid"],
            rec["role"],
            rec["total"],
            rec["counts"]["OPEN"],
            rec["counts"]["DRAFT"],
            rec["counts"]["SUBMITTED BY Pencacah"],
            rec["counts"]["APPROVED BY Pengawas"],
            rec["counts"]["REJECTED BY Pengawas"],
            rec["counts"]["REVOKED BY Pengawas"],
            rec["counts"]["EDITED BY Pengawas"],
            rec["counts"]["SUBMITTED RESPONDENT"],
            rec["other_total"],
            detail,
            ts_str,
        ]
        for st in extra_cols:
            row.append(int(rec["others"].get(st, 0)))
        rows.append(row)
    return rows


def parse_users_to_rows(users, ts_str=""):
    records, extra_cols = parse_users_to_records(users)
    return records_to_rows(records, extra_cols, ts_str)


def normalize_existing_row(row, extra_cols):
    needed = 16 + len(extra_cols)
    padded = list(row) + [""] * max(0, needed - len(row))
    out = [
        str(padded[0]).strip(),
        str(padded[1]).strip(),
        str(padded[2]).strip(),
        str(padded[3]).strip() or "Pencacah",
    ]
    for idx in range(4, 14):
        try:
            out.append(int(float(padded[idx])) if str(padded[idx]).strip() != "" else 0)
        except Exception:
            out.append(0)
    out.append(str(padded[14]).strip())
    out.append(str(padded[15]).strip())
    for idx in range(16, needed):
        try:
            out.append(int(float(padded[idx])) if str(padded[idx]).strip() != "" else 0)
        except Exception:
            out.append(0)
    return out


def ensure_dynamic_status_columns_all_tabs(spreadsheet_id, token, extra_cols):
    """Append newly discovered assignment statuses to Rekap_KabKota (S+), Monitoring_SubSLS (AB+), and Rekap_Petugas (T+)."""
    if not extra_cols:
        return
    meta = sheets_request(
        "GET",
        f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}?fields=sheets.properties",
        token,
    )
    sheet_ids = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta.get("sheets", []) if "properties" in s}
    navy = {"red": 0.12941177, "green": 0.30980393, "blue": 0.54901963}
    fmt_reqs = []

    def add_header_and_num_fmt(sid, header_row_idx, start_idx, end_idx, max_row_idx):
        fmt_reqs.extend([
            {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": header_row_idx, "endRowIndex": header_row_idx + 1, "startColumnIndex": start_idx, "endColumnIndex": end_idx}, "cell": {"userEnteredFormat": {"backgroundColor": navy, "textFormat": {"foregroundColor": {"red": 1, "green": 1, "blue": 1}, "bold": True}, "horizontalAlignment": "CENTER", "wrapStrategy": "WRAP"}}, "fields": "userEnteredFormat(backgroundColor,textFormat,horizontalAlignment,wrapStrategy)"}},
            {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": header_row_idx + 1, "endRowIndex": max_row_idx, "startColumnIndex": start_idx, "endColumnIndex": end_idx}, "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}}}, "fields": "userEnteredFormat.numberFormat"}},
        ])

    # 1. Rekap_KabKota: extra statuses start at U (idx 20), rows 4..19
    if "Rekap_KabKota" in sheet_ids:
        sid = sheet_ids["Rekap_KabKota"]
        start_idx = 20
        end_idx = start_idx + len(extra_cols)
        s_col, e_col = col_index_to_letter(start_idx), col_index_to_letter(end_idx - 1)
        grid_rows = [list(extra_cols)]
        for row_num in range(5, 19):
            grid_rows.append([
                f'=IFERROR(SUM(FILTER(FASIH_Raw!{col_index_to_letter(16 + i)}$2:{col_index_to_letter(16 + i)},MID(FASIH_Raw!$A$2:$A,3,2)=A{row_num})),0)'
                for i in range(len(extra_cols))
            ])
        grid_rows.append([f"=SUM({col_index_to_letter(start_idx + i)}5:{col_index_to_letter(start_idx + i)}18)" for i in range(len(extra_cols))])
        rng = urllib.parse.quote(f"Rekap_KabKota!{s_col}4:{e_col}19")
        sheets_request("PUT", f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{rng}?valueInputOption=USER_ENTERED", token, {"values": grid_rows})
        add_header_and_num_fmt(sid, 3, start_idx, end_idx, 19)
        fmt_reqs.append({"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 18, "endRowIndex": 19, "startColumnIndex": start_idx, "endColumnIndex": end_idx}, "cell": {"userEnteredFormat": {"textFormat": {"bold": True}, "backgroundColor": {"red": 0.95, "green": 0.95, "blue": 0.95}}}, "fields": "userEnteredFormat(textFormat,backgroundColor)"}})

    # 2. Monitoring_SubSLS: extra statuses start at AC (idx 28), rows 1..2
    if "Monitoring_SubSLS" in sheet_ids:
        sid = sheet_ids["Monitoring_SubSLS"]
        start_idx = 28
        end_idx = start_idx + len(extra_cols)
        s_col, e_col = col_index_to_letter(start_idx), col_index_to_letter(end_idx - 1)
        mon_rows = [
            list(extra_cols),
            [f'=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$A$2:$A,A2:A,FASIH_Raw!${col_index_to_letter(16 + i)}$2:${col_index_to_letter(16 + i)})))' for i in range(len(extra_cols))],
        ]
        rng = urllib.parse.quote(f"Monitoring_SubSLS!{s_col}1:{e_col}2")
        sheets_request("PUT", f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{rng}?valueInputOption=USER_ENTERED", token, {"values": mon_rows})
        add_header_and_num_fmt(sid, 0, start_idx, end_idx, 1500)

    # 3. Rekap_Petugas: extra statuses start at V (idx 21), rows 1..2
    if "Rekap_Petugas" in sheet_ids:
        sid = sheet_ids["Rekap_Petugas"]
        start_idx = 21
        end_idx = start_idx + len(extra_cols)
        s_col, e_col = col_index_to_letter(start_idx), col_index_to_letter(end_idx - 1)
        pet_rows = [
            list(extra_cols),
            [f'=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$B$2:$B,A2:A,FASIH_Raw!${col_index_to_letter(16 + i)}$2:${col_index_to_letter(16 + i)})))' for i in range(len(extra_cols))],
        ]
        rng = urllib.parse.quote(f"Rekap_Petugas!{s_col}1:{e_col}2")
        sheets_request("PUT", f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{rng}?valueInputOption=USER_ENTERED", token, {"values": pet_rows})
        add_header_and_num_fmt(sid, 0, start_idx, end_idx, 1500)

    if fmt_reqs:
        sheets_request("POST", f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}:batchUpdate", token, {"requests": fmt_reqs})

    # If "COMPLETED BY Pengawas" appeared dynamically, ensure "% Approved Pengawas" counts APPROVED + COMPLETED BY Pengawas
    if "COMPLETED BY Pengawas" in extra_cols:
        comp_offset = extra_cols.index("COMPLETED BY Pengawas")
        mon_comp_col = col_index_to_letter(28 + comp_offset)
        kab_comp_col = col_index_to_letter(20 + comp_offset)
        pet_comp_col = col_index_to_letter(21 + comp_offset)
        if "Monitoring_SubSLS" in sheet_ids:
            sheets_request(
                "PUT",
                f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{urllib.parse.quote('Monitoring_SubSLS!S2')}?valueInputOption=USER_ENTERED",
                token,
                {"values": [[f'=ARRAYFORMULA(IF(A2:A="","",IFERROR((W2:W+{mon_comp_col}2:{mon_comp_col})/O2:O,0)))']]},
            )
        if "Rekap_KabKota" in sheet_ids:
            sheets_request(
                "PUT",
                f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{urllib.parse.quote('Rekap_KabKota!K5')}?valueInputOption=USER_ENTERED",
                token,
                {"values": [[f'=ARRAYFORMULA(IF(A5:A18="","",IFERROR((SUMIF(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$W$2:$W)+SUMIF(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!${mon_comp_col}$2:${mon_comp_col}))/G5:G18,0)))']]},
            )
            sheets_request(
                "PUT",
                f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{urllib.parse.quote('Rekap_KabKota!K19')}?valueInputOption=USER_ENTERED",
                token,
                {"values": [[f'=IFERROR((O19+{kab_comp_col}19)/G19,0)']]},
            )
        if "Rekap_Petugas" in sheet_ids:
            sheets_request(
                "PUT",
                f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{urllib.parse.quote('Rekap_Petugas!L2')}?valueInputOption=USER_ENTERED",
                token,
                {"values": [[f'=ARRAYFORMULA(IF(A2:A="","",IFERROR((P2:P+{pet_comp_col}2:{pet_comp_col})/G2:G,0)))']]},
            )


def write_sync_log(spreadsheet_id, token, timestamp_str, source, total_users, total_rows, total_agg, status):
    rng = urllib.parse.quote("Sync_Log!A:F")
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{rng}:append?valueInputOption=RAW&insertDataOption=INSERT_ROWS"
    sheets_request(
        "POST",
        url,
        token,
        {"values": [[timestamp_str, source, int(total_users), int(total_rows), int(total_agg), status]]},
    )


def ingest_payload(payload):
    cfg = load_config()
    spreadsheet_id = cfg["spreadsheet_id"]
    token = google_auth.get_google_access_token()

    source = str(payload.get("source") or "ThinkStation-Headless-VPN-Relay")
    assignments = payload.get("assignments")
    users = payload.get("users") or []

    if assignments is not None:
        pencacah_user_map = payload.get("pencacah_user_map") or {}
        records, new_extra_cols = parse_assignments_to_records(assignments, pencacah_user_map=pencacah_user_map)
        unique_users_count = len({r["username"] for r in records if r["username"] and r["username"] != "(Belum Assign)"})
        total_elements = int(payload.get("totalElements") or unique_users_count)
    else:
        records, new_extra_cols = parse_users_to_records(users)
        unique_users_count = len(users)
        total_elements = int(payload.get("totalElements") or len(users))

    total_agg = int(payload.get("totalAggAssignments") or 0)
    keep_other_kecs = bool(payload.get("keep_existing_other_kecs"))
    keep_other_kabs = bool(payload.get("keep_existing_other_kabs"))
    if not records and not keep_other_kabs and not keep_other_kecs:
        raise ValueError("Payload does not contain any records")

    ts_wib = now_wib()
    ts_str = ts_wib.strftime("%Y-%m-%d %H:%M:%S WIB")

    read_rng = urllib.parse.quote("FASIH_Raw!A1:ZZ")
    read_url = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{read_rng}"
    existing_resp = sheets_request("GET", read_url, token)
    all_existing = existing_resp.get("values", [])
    existing_header = all_existing[0] if all_existing else []
    existing_extra_cols = [str(h).strip() for h in existing_header[16:] if str(h).strip()]
    extra_cols = list(dict.fromkeys(existing_extra_cols + new_extra_cols))

    incoming_rows = records_to_rows(records, extra_cols, ts_str)
    fetched_kabs = sorted(payload.get("fetched_kabs") or {r[0][:4] for r in incoming_rows if len(r[0]) >= 4})
    fetched_kecs = sorted(payload.get("fetched_kecs") or {r[0][:7] for r in incoming_rows if len(r[0]) >= 7})
    is_full_scope = bool(payload.get("is_full_scope")) or (
        not keep_other_kabs and not keep_other_kecs and (len(fetched_kabs) >= 5 or total_elements >= 350)
    )

    existing_rows = [normalize_existing_row(r, extra_cols) for r in all_existing[1:] if r and str(r[0]).strip()]
    prev_row_count = len(existing_rows)

    if keep_other_kecs:
        fetched_kec_set = set(fetched_kecs)
        kept_rows = [r for r in existing_rows if (r[0][:7] if len(r[0]) >= 7 else r[0]) not in fetched_kec_set]
        final_rows = kept_rows + incoming_rows
        total_user_count = len({r[1] for r in final_rows if r[1] and r[1] != "(Belum Assign)"})
        sum_final = sum(int(r[4]) for r in final_rows)
        if total_agg > 0 and sum_final == total_agg:
            scope_status = "OK_FULL"
        else:
            scope_status = f"OK_HYBRID_KEC_{len(fetched_kec_set)}"
    elif keep_other_kabs:
        fetched_set = set(fetched_kabs)
        kept_rows = [r for r in existing_rows if r[0][:4] not in fetched_set]
        final_rows = kept_rows + incoming_rows
        total_user_count = len({r[1] for r in final_rows if r[1] and r[1] != "(Belum Assign)"})
        sum_final = sum(int(r[4]) for r in final_rows)
        if total_agg > 0 and sum_final == total_agg:
            scope_status = "OK_FULL"
        else:
            scope_status = f"OK_HYBRID_KAB_{len(fetched_kabs)}"
    elif is_full_scope:
        final_rows = incoming_rows
        total_user_count = unique_users_count
        sum_final = sum(int(r[4]) for r in final_rows)
        if assignments is not None:
            scope_status = "OK_FULL" if (total_agg <= 0 or sum_final == total_agg) else f"OK_PARTIAL_AGG_{sum_final}of{total_agg}"
        else:
            scope_status = "OK_FULL" if len(users) >= total_elements else f"OK_PARTIAL_{len(users)}of{total_elements}"
    else:
        kept_rows = [r for r in existing_rows if r[0][:4] not in fetched_kabs]
        final_rows = kept_rows + incoming_rows
        total_user_count = len({r[1] for r in final_rows if r[1] and r[1] != "(Belum Assign)"})
        scope_status = f"OK_UPSERT_KAB_{','.join(fetched_kabs)}"

    final_rows.sort(key=lambda r: (r[0], 0 if r[3] == "Pencacah" else 1, r[1]))

    headers = FASIH_RAW_BASE_HEADERS + extra_cols
    end_col_letter = col_index_to_letter(len(headers) - 1)
    write_rng = urllib.parse.quote(f"FASIH_Raw!A1:{end_col_letter}{len(final_rows) + 1}")
    sheets_request(
        "PUT",
        f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{write_rng}?valueInputOption=RAW",
        token,
        {"values": [headers] + final_rows},
    )

    if prev_row_count > len(final_rows):
        trim_rng = urllib.parse.quote(f"FASIH_Raw!A{len(final_rows) + 2}:{end_col_letter}{prev_row_count + 1}")
        sheets_request(
            "POST",
            f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{trim_rng}:clear",
            token,
            {},
        )

    ensure_dynamic_status_columns_all_tabs(spreadsheet_id, token, extra_cols)

    sum_total_sheet = sum(int(r[4]) for r in final_rows)
    effective_agg = total_agg if total_agg > 0 else sum_total_sheet
    log_user_count = total_user_count if total_user_count > 0 else total_elements
    scope_desc = f"{len(fetched_kabs)} Kab/{len(fetched_kecs)} Kec" if keep_other_kecs else f"{len(fetched_kabs)} Kab"

    write_sync_log(
        spreadsheet_id,
        token,
        ts_str,
        f"{source} ({log_user_count} PCL, {scope_desc})",
        log_user_count,
        len(final_rows),
        effective_agg,
        scope_status,
    )

    summary = {
        "date_wib": ts_wib.strftime("%Y-%m-%d"),
        "timestamp_wib": ts_str,
        "source": source,
        "incoming_users": log_user_count,
        "total_elements": total_elements,
        "incoming_rows": len(incoming_rows),
        "sheet_rows": len(final_rows),
        "sheet_total_assignments": sum_total_sheet,
        "fetched_kabs": fetched_kabs,
        "fetched_kecs": fetched_kecs,
        "incoming_kabs": sorted({r[0][:4] for r in final_rows if len(r[0]) >= 4}),
        "extra_statuses": extra_cols,
        "total_agg": effective_agg,
        "status": scope_status,
    }
    if "have_not_assigned" in payload:
        summary["have_not_assigned"] = int(payload["have_not_assigned"])
    save_last_sync(summary)
    return summary


def log_error(source, status_code, detail, notify=True):
    ts_wib = now_wib()
    ts_str = ts_wib.strftime("%Y-%m-%d %H:%M:%S WIB")
    info = {
        "date_wib": ts_wib.strftime("%Y-%m-%d"),
        "timestamp_wib": ts_str,
        "source": source,
        "status": status_code,
        "detail": detail,
    }
    try:
        save_last_sync(info)
    except Exception as e:
        print(f"[!] Warning: Could not save last_sync.json: {e}", flush=True)

    try:
        cfg = load_config()
        token = google_auth.get_google_access_token()
        write_sync_log(cfg["spreadsheet_id"], token, ts_str, f"{source}: {detail[:120]}", 0, 0, 0, status_code)
    except Exception as e:
        print(f"[!] Warning: Could not write error to Sync_Log: {e}", flush=True)

    if notify:
        send_discord_alert(status_code, f"Waktu: `{ts_str}`\nSumber: `{source}`\nDetail: `{detail[:300]}`")
    return info
