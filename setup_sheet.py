#!/usr/bin/env python3
"""Bootstrap or repair all 6 tabs, live formulas, and dynamic target-time conditional formatting on Google Sheets."""

import argparse
from datetime import datetime, timedelta
import urllib.parse

import google_auth
import sheet_writer

RED_BG = {"red": 0.988, "green": 0.910, "blue": 0.902}
YELLOW_BG = {"red": 0.996, "green": 0.953, "blue": 0.780}
GREEN_BG = {"red": 0.863, "green": 0.988, "blue": 0.906}
WARN_ORANGE_BG = {"red": 0.996, "green": 0.843, "blue": 0.667}
WARN_ORANGE_FG = {"red": 0.604, "green": 0.204, "blue": 0.071}
WARN_AMBER_BG = {"red": 0.996, "green": 0.910, "blue": 0.680}
WARN_AMBER_FG = {"red": 0.573, "green": 0.251, "blue": 0.055}

TAB_ORDER = [
    ("Rekap_KabKota", 4),
    ("Monitoring_SubSLS", 1),
    ("Rekap_Petugas", 1),
    ("Alokasi_Live", 1),
    ("FASIH_Raw", 1),
    ("Sync_Log", 1),
]

ALOKASI_HEADERS = [
    "KODE PROVINSI", "PROVINSI", "KODE KAB/KOTA", "KABUPATEN / KOTA",
    "KODE KECAMATAN", "KECAMATAN", "KODE DESA/KELURAHAN", "DESA / KELURAHAN",
    "KODE KLASIFIKASI", "NKS", "KODE SLS", "NAMA SLS",
    "JML PENDUDUK", "JML KK", "JML BTT", "JML BKU", "JML NON BTT",
    "KODE PML", "NAMA PML", "KODE PPL", "NAMA PPL", "TARGET IDENTIFIKASI",
    "KODE SUB-SLS (16 DIGIT)",
]


def build_target_expressions(start_str, end_str):
    start_dt = datetime.strptime(start_str, "%Y-%m-%d").date()
    end_dt = datetime.strptime(end_str, "%Y-%m-%d").date()
    base_dt = start_dt - timedelta(days=1)
    total_days = max(1, (end_dt - start_dt).days + 1)
    target_expr = f"MAX(0,MIN(1,(TODAY()-DATE({base_dt.year},{base_dt.month},{base_dt.day}))/{total_days}))"
    rem_expr = f"MAX(0,DATE({end_dt.year},{end_dt.month},{end_dt.day})-TODAY())"
    label = f"Target Waktu ({start_dt.day}-{end_dt.day} {end_dt.strftime('%b')})"
    sisa_label = f"Sisa Hari s.d {end_dt.day} {end_dt.strftime('%b')}"
    return target_expr, rem_expr, label, sisa_label


def build_alokasi_import_formula(alokasi_spreadsheet_id, kab_tabs, cell_range="A2:V150"):
    ranges = ";".join(
        f'IMPORTRANGE("https://docs.google.com/spreadsheets/d/{alokasi_spreadsheet_id}/edit","\'{t}\'!{cell_range}")'
        for t in kab_tabs
    )
    return f'=QUERY({{{ranges}}},"SELECT * WHERE Col1 IS NOT NULL",0)'


def make_cf_rules(sheet_id, start_row, end_row, end_col, row_ref, col_pcl, col_pml, target_expr):
    rng = {
        "sheetId": sheet_id,
        "startRowIndex": start_row,
        "endRowIndex": end_row,
        "startColumnIndex": 0,
        "endColumnIndex": end_col,
    }
    return [
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": [rng],
                    "booleanRule": {
                        "condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": f'=AND($A{row_ref}<>"",{target_expr}>0,${col_pcl}{row_ref}<{target_expr})'}]},
                        "format": {"backgroundColor": RED_BG},
                    },
                },
                "index": 0,
            }
        },
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": [rng],
                    "booleanRule": {
                        "condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": f'=AND($A{row_ref}<>"",{target_expr}>0,${col_pml}{row_ref}<{target_expr})'}]},
                        "format": {"backgroundColor": YELLOW_BG},
                    },
                },
                "index": 1,
            }
        },
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": [rng],
                    "booleanRule": {
                        "condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": f'=AND($A{row_ref}<>"",{target_expr}>0,${col_pcl}{row_ref}>={target_expr},${col_pml}{row_ref}>={target_expr})'}]},
                        "format": {"backgroundColor": GREEN_BG},
                    },
                },
                "index": 2,
            }
        },
    ]


def setup_spreadsheet(create_title=None, reset_cf=True):
    cfg = sheet_writer.load_config()
    token = google_auth.get_google_access_token()

    if create_title:
        created = sheet_writer.sheets_request(
            "POST",
            "https://sheets.googleapis.com/v4/spreadsheets",
            token,
            {"properties": {"title": create_title}},
        )
        sid = created["spreadsheetId"]
        print(f"[+] Created spreadsheet: https://docs.google.com/spreadsheets/d/{sid}/edit", flush=True)
    else:
        sid = cfg.get("spreadsheet_id", "").strip()
        if not sid or sid.startswith("YOUR_"):
            raise RuntimeError("SPREADSHEET_ID is not configured. Set SPREADSHEET_ID in .env/config.json or run with --create.")

    meta = sheet_writer.sheets_request(
        "GET",
        f"https://sheets.googleapis.com/v4/spreadsheets/{sid}?fields=sheets(properties,conditionalFormats)",
        token,
    )
    existing_sheets = {s["properties"]["title"]: s for s in meta.get("sheets", [])}

    add_reqs = []
    for idx, (title, frozen) in enumerate(TAB_ORDER):
        if title not in existing_sheets:
            add_reqs.append({
                "addSheet": {
                    "properties": {
                        "title": title,
                        "index": idx,
                        "gridProperties": {"rowCount": 1500, "columnCount": 30, "frozenRowCount": frozen},
                    }
                }
            })
    if add_reqs:
        sheet_writer.sheets_request("POST", f"https://sheets.googleapis.com/v4/spreadsheets/{sid}:batchUpdate", token, {"requests": add_reqs})
        meta = sheet_writer.sheets_request(
            "GET",
            f"https://sheets.googleapis.com/v4/spreadsheets/{sid}?fields=sheets(properties,conditionalFormats)",
            token,
        )
        existing_sheets = {s["properties"]["title"]: s for s in meta.get("sheets", [])}

    rekap_kab_id = existing_sheets["Rekap_KabKota"]["properties"]["sheetId"]
    mon_sls_id = existing_sheets["Monitoring_SubSLS"]["properties"]["sheetId"]
    rekap_pet_id = existing_sheets["Rekap_Petugas"]["properties"]["sheetId"]

    alokasi_id = (cfg.get("alokasi_spreadsheet_id") or "").strip()
    kab_tabs = cfg.get("alokasi_kab_tabs") or []
    alokasi_range = cfg.get("alokasi_range", "A2:V150")

    alokasi_row2 = [""] * 23
    if alokasi_id and not alokasi_id.startswith("YOUR_") and kab_tabs:
        alokasi_row2[0] = build_alokasi_import_formula(alokasi_id, kab_tabs, alokasi_range)
    alokasi_row2[22] = '=ARRAYFORMULA(IF(A2:A="","",RIGHT("00"&A2:A,2)&RIGHT("00"&C2:C,2)&RIGHT("000"&E2:E,3)&RIGHT("000"&G2:G,3)&RIGHT("000000"&K2:K,6)))'

    # Alokasi_Live (only set A2 formula if external source configured, always preserve W2 formula)
    if alokasi_row2[0]:
        sheet_writer.sheets_request(
            "PUT",
            f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{urllib.parse.quote('Alokasi_Live!A1:W2')}?valueInputOption=USER_ENTERED",
            token,
            {"values": [ALOKASI_HEADERS, alokasi_row2]},
        )
    else:
        sheet_writer.sheets_request(
            "PUT",
            f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{urllib.parse.quote('Alokasi_Live!A1:W1')}?valueInputOption=RAW",
            token,
            {"values": [ALOKASI_HEADERS]},
        )
        sheet_writer.sheets_request(
            "PUT",
            f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{urllib.parse.quote('Alokasi_Live!W2')}?valueInputOption=USER_ENTERED",
            token,
            {"values": [[alokasi_row2[22]]]},
        )

    raw_chk = sheet_writer.sheets_request("GET", f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{urllib.parse.quote('FASIH_Raw!A1:P1')}", token)
    if not raw_chk.get("values"):
        sheet_writer.sheets_request(
            "PUT",
            f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{urllib.parse.quote('FASIH_Raw!A1:P1')}?valueInputOption=RAW",
            token,
            {"values": [sheet_writer.FASIH_RAW_BASE_HEADERS]},
        )
    log_chk = sheet_writer.sheets_request("GET", f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{urllib.parse.quote('Sync_Log!A1:F1')}", token)
    if not log_chk.get("values"):
        sheet_writer.sheets_request(
            "PUT",
            f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{urllib.parse.quote('Sync_Log!A1:F1')}?valueInputOption=RAW",
            token,
            {"values": [["Timestamp (WIB)", "Sumber", "Total Petugas PCL", "Total Baris Sub-SLS", "Total Assignment (Agg)", "Status"]]},
        )

    # Monitoring_SubSLS
    mon_headers = [
        "Kode Sub-SLS (16 Digit)", "Kode Kab", "Kabupaten / Kota", "Kecamatan", "Desa / Kelurahan",
        "NKS", "Kode SLS", "Nama SLS", "Kode PML (GSheet Alokasi)", "Nama PML (GSheet Alokasi)",
        "Kode PPL (GSheet Alokasi)", "Nama PPL (GSheet Alokasi)", "Target Identifikasi (GSheet Alokasi)",
        "Username FASIH (Pencacah)", "Total Assignment (FASIH)", "Belum Assign PPL (FASIH)",
        "Progress Pencacah (Selain OPEN & DRAFT)", "% Progress Pencacah", "% Approved Pengawas",
        "OPEN", "DRAFT", "SUBMITTED BY Pencacah", "APPROVED BY Pengawas", "REJECTED BY Pengawas",
        "REVOKED BY Pengawas", "EDITED BY Pengawas", "SUBMITTED RESPONDENT", "Status Lainnya",
    ]
    mon_formulas = [
        '=LET(alo,FILTER(Alokasi_Live!W2:W,Alokasi_Live!W2:W<>""),fas,UNIQUE(FILTER(FASIH_Raw!A2:A,FASIH_Raw!A2:A<>"")),extra,FILTER(fas,ISNA(MATCH(fas,alo,0))),IFERROR(VSTACK(alo,extra),alo))',
        '=ARRAYFORMULA(IF(A2:A="","",MID(A2:A,3,2)))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(XLOOKUP(A2:A,Alokasi_Live!$W$2:$W,Alokasi_Live!$D$2:$D),IFERROR(XLOOKUP(LEFT(A2:A,4),LEFT(Alokasi_Live!$W$2:$W,4),Alokasi_Live!$D$2:$D,""),""))))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(XLOOKUP(A2:A,Alokasi_Live!$W$2:$W,Alokasi_Live!$F$2:$F),IFERROR(XLOOKUP(LEFT(A2:A,7),LEFT(Alokasi_Live!$W$2:$W,7),Alokasi_Live!$F$2:$F,""),""))))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(XLOOKUP(A2:A,Alokasi_Live!$W$2:$W,Alokasi_Live!$H$2:$H),IFERROR(XLOOKUP(LEFT(A2:A,10),LEFT(Alokasi_Live!$W$2:$W,10),Alokasi_Live!$H$2:$H,"(Tambahan FASIH)"),"(Tambahan FASIH)"))))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(XLOOKUP(A2:A,Alokasi_Live!$W$2:$W,Alokasi_Live!$J$2:$J,""),"")))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(XLOOKUP(A2:A,Alokasi_Live!$W$2:$W,RIGHT("000000"&Alokasi_Live!$K$2:$K,6)),RIGHT(A2:A,6))))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(XLOOKUP(A2:A,Alokasi_Live!$W$2:$W,Alokasi_Live!$L$2:$L),"(Tambahan FASIH)")))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(XLOOKUP(A2:A,Alokasi_Live!$W$2:$W,Alokasi_Live!$R$2:$R,""),"")))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(XLOOKUP(A2:A,Alokasi_Live!$W$2:$W,Alokasi_Live!$S$2:$S,""),"")))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(XLOOKUP(A2:A,Alokasi_Live!$W$2:$W,Alokasi_Live!$T$2:$T,""),"")))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(XLOOKUP(A2:A,Alokasi_Live!$W$2:$W,Alokasi_Live!$U$2:$U,""),"")))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(XLOOKUP(A2:A,Alokasi_Live!$W$2:$W,Alokasi_Live!$V$2:$V,""),"")))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(XLOOKUP(A2:A,FASIH_Raw!$A$2:$A,FASIH_Raw!$B$2:$B,""),"")))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$A$2:$A,A2:A,FASIH_Raw!$E$2:$E)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(IF(FASIH_Raw!$B$2:$B="(Belum Assign)",FASIH_Raw!$A$2:$A,""),A2:A,FASIH_Raw!$E$2:$E)))',
        '=ARRAYFORMULA(IF(A2:A="","",O2:O-T2:T-U2:U))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(Q2:Q/O2:O,0)))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(W2:W/O2:O,0)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$A$2:$A,A2:A,FASIH_Raw!$F$2:$F)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$A$2:$A,A2:A,FASIH_Raw!$G$2:$G)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$A$2:$A,A2:A,FASIH_Raw!$H$2:$H)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$A$2:$A,A2:A,FASIH_Raw!$I$2:$I)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$A$2:$A,A2:A,FASIH_Raw!$J$2:$J)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$A$2:$A,A2:A,FASIH_Raw!$K$2:$K)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$A$2:$A,A2:A,FASIH_Raw!$L$2:$L)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$A$2:$A,A2:A,FASIH_Raw!$M$2:$M)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$A$2:$A,A2:A,FASIH_Raw!$N$2:$N)))',
    ]
    sheet_writer.sheets_request(
        "PUT",
        f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{urllib.parse.quote('Monitoring_SubSLS!A1:AB2')}?valueInputOption=USER_ENTERED",
        token,
        {"values": [mon_headers, mon_formulas]},
    )

    # Rekap_KabKota
    target_expr, rem_expr, target_label, sisa_label = build_target_expressions(
        cfg.get("target_date_start", "2026-12-05"),
        cfg.get("target_date_end", "2026-12-12"),
    )
    kab_row1 = [cfg.get("monitoring_title", "MONITORING PROGRES FASIH-SM - LEVEL PETUGAS & SUB-SLS")]
    kab_row2 = [
        "Last Sync FASIH",
        '=IFERROR(INDEX(Sync_Log!A2:A,COUNTA(Sync_Log!A2:A)),"Belum ada")',
        "Total Baris FASIH_Raw", "=COUNTA(FASIH_Raw!A2:A)",
        "Total Assignment FASIH_Raw", "=SUM(FASIH_Raw!E2:E)",
        "Total Progress Pencacah", "=SUM(FASIH_Raw!E2:E)-SUM(FASIH_Raw!F2:F)-SUM(FASIH_Raw!G2:G)",
        target_label, f"={target_expr}",
        sisa_label, f"={rem_expr}",
    ]
    kab_headers = [
        "Kode Kab", "Kabupaten / Kota", "Total SLS",
        "SLS Ada PPL (GSheet Alokasi)", "SLS Belum Ada PPL (GSheet Alokasi)",
        "SLS Terisi di FASIH", "Total Assignment (FASIH)", "Belum Assign PPL (FASIH)",
        "Progress Pencacah", "% Progress Pencacah", "% Approved Pengawas",
        "OPEN", "DRAFT", "SUBMITTED BY Pencacah", "APPROVED BY Pengawas", "REJECTED BY Pengawas",
        "REVOKED BY Pengawas", "EDITED BY Pengawas", "SUBMITTED RESPONDENT", "Status Lainnya",
    ]
    kab_formulas = [
        '=SORT(UNIQUE(FILTER(Monitoring_SubSLS!B2:C,Monitoring_SubSLS!B2:B<>"")),1,TRUE)', "",
        '=ARRAYFORMULA(IF(A5:A18="","",COUNTIF(Monitoring_SubSLS!$B$2:$B,A5:A18)))',
        '=ARRAYFORMULA(IF(A5:A18="","",COUNTIFS(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$L$2:$L,"<>")))',
        '=ARRAYFORMULA(IF(A5:A18="","",C5:C18-D5:D18))',
        '=ARRAYFORMULA(IF(A5:A18="","",COUNTIFS(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$O$2:$O,">0")))',
        '=ARRAYFORMULA(IF(A5:A18="","",SUMIF(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$O$2:$O)))',
        '=ARRAYFORMULA(IF(A5:A18="","",SUMIF(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$P$2:$P)))',
        '=ARRAYFORMULA(IF(A5:A18="","",SUMIF(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$Q$2:$Q)))',
        '=ARRAYFORMULA(IF(A5:A18="","",IFERROR(I5:I18/G5:G18,0)))',
        '=ARRAYFORMULA(IF(A5:A18="","",IFERROR(SUMIF(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$W$2:$W)/G5:G18,0)))',
        '=ARRAYFORMULA(IF(A5:A18="","",SUMIF(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$T$2:$T)))',
        '=ARRAYFORMULA(IF(A5:A18="","",SUMIF(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$U$2:$U)))',
        '=ARRAYFORMULA(IF(A5:A18="","",SUMIF(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$V$2:$V)))',
        '=ARRAYFORMULA(IF(A5:A18="","",SUMIF(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$W$2:$W)))',
        '=ARRAYFORMULA(IF(A5:A18="","",SUMIF(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$X$2:$X)))',
        '=ARRAYFORMULA(IF(A5:A18="","",SUMIF(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$Y$2:$Y)))',
        '=ARRAYFORMULA(IF(A5:A18="","",SUMIF(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$Z$2:$Z)))',
        '=ARRAYFORMULA(IF(A5:A18="","",SUMIF(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$AA$2:$AA)))',
        '=ARRAYFORMULA(IF(A5:A18="","",SUMIF(Monitoring_SubSLS!$B$2:$B,A5:A18,Monitoring_SubSLS!$AB$2:$AB)))',
    ]
    kab_total = [
        cfg.get("total_region_code", "ALL"), cfg.get("total_region_label", "TOTAL SEMUA WILAYAH"),
        "=SUM(C5:C18)", "=SUM(D5:D18)", "=SUM(E5:E18)", "=SUM(F5:F18)", "=SUM(G5:G18)",
        "=SUM(H5:H18)", "=SUM(I5:I18)", "=IFERROR(I19/G19,0)", "=IFERROR(O19/G19,0)",
        "=SUM(L5:L18)", "=SUM(M5:M18)", "=SUM(N5:N18)", "=SUM(O5:O18)", "=SUM(P5:P18)",
        "=SUM(Q5:Q18)", "=SUM(R5:R18)", "=SUM(S5:S18)", "=SUM(T5:T18)",
    ]
    sheet_writer.sheets_request(
        "POST",
        f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{urllib.parse.quote('Rekap_KabKota!A5:Z19')}:clear",
        token,
        {},
    )
    sheet_writer.sheets_request(
        "PUT",
        f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{urllib.parse.quote('Rekap_KabKota!A1:T5')}?valueInputOption=USER_ENTERED",
        token,
        {"values": [kab_row1 + [""] * 19, kab_row2 + [""] * 8, [""] * 20, kab_headers, kab_formulas]},
    )
    sheet_writer.sheets_request(
        "PUT",
        f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{urllib.parse.quote('Rekap_KabKota!A19:T19')}?valueInputOption=USER_ENTERED",
        token,
        {"values": [kab_total]},
    )

    # Rekap_Petugas
    pet_headers = [
        "Username / Email Pencacah (FASIH)", "Jumlah Sub-SLS", "Daftar Kode Sub-SLS",
        "Nama PPL (GSheet Alokasi)", "Nama PML (GSheet Alokasi)", "Kabupaten / Kota", "Total Assignment",
        "Progress Pencacah",
        f'="Target Harian (Sisa "&{rem_expr}&" Hari)"',
        "% Progress Pencacah",
        "Target % Hari Ini",
        "% Approved Pengawas",
        "OPEN", "DRAFT", "SUBMITTED BY Pencacah", "APPROVED BY Pengawas",
        "REJECTED BY Pengawas", "REVOKED BY Pengawas", "EDITED BY Pengawas",
        "SUBMITTED RESPONDENT", "Status Lainnya",
    ]
    pet_sort = '=LET(u,UNIQUE(FILTER(FASIH_Raw!B2:B,FASIH_Raw!B2:B<>"")),tot,BYROW(u,LAMBDA(r,SUMIF(FASIH_Raw!B2:B,r,FASIH_Raw!E2:E))),opn,BYROW(u,LAMBDA(r,SUMIF(FASIH_Raw!B2:B,r,FASIH_Raw!F2:F))),drf,BYROW(u,LAMBDA(r,SUMIF(FASIH_Raw!B2:B,r,FASIH_Raw!G2:G))),app,BYROW(u,LAMBDA(r,SUMIF(FASIH_Raw!B2:B,r,FASIH_Raw!I2:I))),pct_pcl,ARRAYFORMULA(IFERROR((tot-opn-drf)/tot,0)),pct_pml,ARRAYFORMULA(IFERROR(app/tot,0)),INDEX(SORT(HSTACK(u,pct_pcl,pct_pml),2,TRUE,3,TRUE,1,TRUE),,1))'
    pet_formulas = [
        pet_sort,
        '=ARRAYFORMULA(IF(A2:A="","",COUNTIF(FASIH_Raw!$B$2:$B,A2:A)))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(XLOOKUP(A2:A,FASIH_Raw!$B$2:$B,FASIH_Raw!$A$2:$A,""),"")))',
        '=ARRAYFORMULA(IF(C2:C="","",IFERROR(XLOOKUP(C2:C,Monitoring_SubSLS!$A$2:$A,Monitoring_SubSLS!$L$2:$L,""),"")))',
        '=ARRAYFORMULA(IF(C2:C="","",IFERROR(XLOOKUP(C2:C,Monitoring_SubSLS!$A$2:$A,Monitoring_SubSLS!$J$2:$J,""),"")))',
        '=ARRAYFORMULA(IF(C2:C="","",IFERROR(XLOOKUP(C2:C,Monitoring_SubSLS!$A$2:$A,Monitoring_SubSLS!$C$2:$C,""),"")))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$B$2:$B,A2:A,FASIH_Raw!$E$2:$E)))',
        '=ARRAYFORMULA(IF(A2:A="","",G2:G-M2:M-N2:N))',
        f'=ARRAYFORMULA(IF(A2:A="","",IF(G2:G-H2:H>0,(G2:G-H2:H)/MAX(1,{rem_expr}),0)))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(H2:H/G2:G,0)))',
        f'=ARRAYFORMULA(IF(A2:A="","",N(G2:G)*0+{target_expr}))',
        '=ARRAYFORMULA(IF(A2:A="","",IFERROR(P2:P/G2:G,0)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$B$2:$B,A2:A,FASIH_Raw!$F$2:$F)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$B$2:$B,A2:A,FASIH_Raw!$G$2:$G)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$B$2:$B,A2:A,FASIH_Raw!$H$2:$H)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$B$2:$B,A2:A,FASIH_Raw!$I$2:$I)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$B$2:$B,A2:A,FASIH_Raw!$J$2:$J)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$B$2:$B,A2:A,FASIH_Raw!$K$2:$K)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$B$2:$B,A2:A,FASIH_Raw!$L$2:$L)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$B$2:$B,A2:A,FASIH_Raw!$M$2:$M)))',
        '=ARRAYFORMULA(IF(A2:A="","",SUMIF(FASIH_Raw!$B$2:$B,A2:A,FASIH_Raw!$N$2:$N)))',
    ]
    sheet_writer.sheets_request(
        "POST",
        f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{urllib.parse.quote('Rekap_Petugas!A1:Z1500')}:clear",
        token,
        {},
    )
    sheet_writer.sheets_request(
        "PUT",
        f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{urllib.parse.quote('Rekap_Petugas!A1:U2')}?valueInputOption=USER_ENTERED",
        token,
        {"values": [pet_headers, pet_formulas]},
    )

    navy = {"red": 0.12941177, "green": 0.30980393, "blue": 0.54901963}
    reqs = [
        # Ensure proper header styling and explicit integer / percentage formatting after column alignment
        {"repeatCell": {"range": {"sheetId": rekap_kab_id, "startRowIndex": 3, "endRowIndex": 4, "startColumnIndex": 0, "endColumnIndex": 20}, "cell": {"userEnteredFormat": {"backgroundColor": navy, "textFormat": {"foregroundColor": {"red": 1, "green": 1, "blue": 1}, "bold": True}, "horizontalAlignment": "CENTER", "wrapStrategy": "WRAP"}}, "fields": "userEnteredFormat(backgroundColor,textFormat,horizontalAlignment,wrapStrategy)"}},
        {"repeatCell": {"range": {"sheetId": rekap_kab_id, "startRowIndex": 4, "endRowIndex": 19, "startColumnIndex": 2, "endColumnIndex": 9}, "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}}}, "fields": "userEnteredFormat.numberFormat"}},
        {"repeatCell": {"range": {"sheetId": rekap_kab_id, "startRowIndex": 4, "endRowIndex": 19, "startColumnIndex": 9, "endColumnIndex": 11}, "cell": {"userEnteredFormat": {"numberFormat": {"type": "PERCENT", "pattern": "0.0%"}}}, "fields": "userEnteredFormat.numberFormat"}},
        {"repeatCell": {"range": {"sheetId": rekap_kab_id, "startRowIndex": 4, "endRowIndex": 19, "startColumnIndex": 11, "endColumnIndex": 20}, "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}}}, "fields": "userEnteredFormat.numberFormat"}},
        {"repeatCell": {"range": {"sheetId": mon_sls_id, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": 28}, "cell": {"userEnteredFormat": {"backgroundColor": navy, "textFormat": {"foregroundColor": {"red": 1, "green": 1, "blue": 1}, "bold": True}, "horizontalAlignment": "CENTER", "wrapStrategy": "WRAP"}}, "fields": "userEnteredFormat(backgroundColor,textFormat,horizontalAlignment,wrapStrategy)"}},
        {"repeatCell": {"range": {"sheetId": mon_sls_id, "startRowIndex": 1, "endRowIndex": 1500, "startColumnIndex": 14, "endColumnIndex": 17}, "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}}}, "fields": "userEnteredFormat.numberFormat"}},
        {"repeatCell": {"range": {"sheetId": mon_sls_id, "startRowIndex": 1, "endRowIndex": 1500, "startColumnIndex": 17, "endColumnIndex": 19}, "cell": {"userEnteredFormat": {"numberFormat": {"type": "PERCENT", "pattern": "0.0%"}}}, "fields": "userEnteredFormat.numberFormat"}},
        {"repeatCell": {"range": {"sheetId": mon_sls_id, "startRowIndex": 1, "endRowIndex": 1500, "startColumnIndex": 19, "endColumnIndex": 28}, "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}}}, "fields": "userEnteredFormat.numberFormat"}},
        {"repeatCell": {"range": {"sheetId": rekap_pet_id, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": 21}, "cell": {"userEnteredFormat": {"backgroundColor": navy, "textFormat": {"foregroundColor": {"red": 1, "green": 1, "blue": 1}, "bold": True}, "horizontalAlignment": "CENTER", "wrapStrategy": "WRAP"}}, "fields": "userEnteredFormat(backgroundColor,textFormat,horizontalAlignment,wrapStrategy)"}},
        {"repeatCell": {"range": {"sheetId": rekap_pet_id, "startRowIndex": 1, "endRowIndex": 1500, "startColumnIndex": 1, "endColumnIndex": 2}, "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}}}, "fields": "userEnteredFormat.numberFormat"}},
        {"repeatCell": {"range": {"sheetId": rekap_pet_id, "startRowIndex": 1, "endRowIndex": 1500, "startColumnIndex": 6, "endColumnIndex": 8}, "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}}}, "fields": "userEnteredFormat.numberFormat"}},
        {"repeatCell": {"range": {"sheetId": rekap_pet_id, "startRowIndex": 1, "endRowIndex": 1500, "startColumnIndex": 8, "endColumnIndex": 9}, "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0.0"}}}, "fields": "userEnteredFormat.numberFormat"}},
        {"repeatCell": {"range": {"sheetId": rekap_pet_id, "startRowIndex": 1, "endRowIndex": 1500, "startColumnIndex": 9, "endColumnIndex": 12}, "cell": {"userEnteredFormat": {"numberFormat": {"type": "PERCENT", "pattern": "0.0%"}}}, "fields": "userEnteredFormat.numberFormat"}},
        {"repeatCell": {"range": {"sheetId": rekap_pet_id, "startRowIndex": 1, "endRowIndex": 1500, "startColumnIndex": 12, "endColumnIndex": 21}, "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}}}, "fields": "userEnteredFormat.numberFormat"}},
    ]
    if reset_cf:
        for title in ("Rekap_KabKota", "Monitoring_SubSLS", "Rekap_Petugas"):
            sh = existing_sheets[title]
            for idx in range(len(sh.get("conditionalFormats", [])) - 1, -1, -1):
                reqs.append({"deleteConditionalFormatRule": {"sheetId": sh["properties"]["sheetId"], "index": idx}})

    # Highlight unallocated / unassigned > 0 cells at highest priority (index 0+)
    reqs.append({
        "addConditionalFormatRule": {
            "rule": {
                "ranges": [{"sheetId": rekap_kab_id, "startRowIndex": 4, "endRowIndex": 19, "startColumnIndex": 4, "endColumnIndex": 5}],
                "booleanRule": {
                    "condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": '=AND($A5<>"",E5>0)'}]},
                    "format": {"backgroundColor": WARN_AMBER_BG, "textFormat": {"bold": True, "foregroundColor": WARN_AMBER_FG}},
                },
            },
            "index": 0,
        }
    })
    reqs.append({
        "addConditionalFormatRule": {
            "rule": {
                "ranges": [{"sheetId": rekap_kab_id, "startRowIndex": 4, "endRowIndex": 19, "startColumnIndex": 7, "endColumnIndex": 8}],
                "booleanRule": {
                    "condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": '=AND($A5<>"",H5>0)'}]},
                    "format": {"backgroundColor": WARN_ORANGE_BG, "textFormat": {"bold": True, "foregroundColor": WARN_ORANGE_FG}},
                },
            },
            "index": 1,
        }
    })
    reqs.extend(make_cf_rules(rekap_kab_id, 4, 18, 28, 5, "J", "K", target_expr))

    reqs.append({
        "addConditionalFormatRule": {
            "rule": {
                "ranges": [{"sheetId": mon_sls_id, "startRowIndex": 1, "endRowIndex": 1500, "startColumnIndex": 15, "endColumnIndex": 16}],
                "booleanRule": {
                    "condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": '=AND($A2<>"",P2>0)'}]},
                    "format": {"backgroundColor": WARN_ORANGE_BG, "textFormat": {"bold": True, "foregroundColor": WARN_ORANGE_FG}},
                },
            },
            "index": 0,
        }
    })
    reqs.extend(make_cf_rules(mon_sls_id, 1, 1500, 30, 2, "R", "S", target_expr))

    reqs.append({
        "addConditionalFormatRule": {
            "rule": {
                "ranges": [{"sheetId": rekap_pet_id, "startRowIndex": 1, "endRowIndex": 1500, "startColumnIndex": 0, "endColumnIndex": 30}],
                "booleanRule": {
                    "condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": '=$A2="(Belum Assign)"'}]},
                    "format": {"backgroundColor": WARN_ORANGE_BG, "textFormat": {"bold": True, "foregroundColor": WARN_ORANGE_FG}},
                },
            },
            "index": 0,
        }
    })
    reqs.extend(make_cf_rules(rekap_pet_id, 1, 1500, 30, 2, "J", "L", target_expr))

    sheet_writer.sheets_request("POST", f"https://sheets.googleapis.com/v4/spreadsheets/{sid}:batchUpdate", token, {"requests": reqs})
    extra_cols, _, _, _ = sheet_writer.fetch_existing_fasih_raw_stats(sid, token)
    if extra_cols:
        sheet_writer.ensure_dynamic_status_columns_all_tabs(sid, token, extra_cols)
    print("[✓] Setup spreadsheet completed:", sid, flush=True)


def main():
    parser = argparse.ArgumentParser(description="Setup Google Sheet for FASIH-SM Monitoring")
    parser.add_argument("--create", default=None, help="Create a new spreadsheet with this title instead of using configured SPREADSHEET_ID")
    args = parser.parse_args()
    setup_spreadsheet(create_title=args.create)


if __name__ == "__main__":
    main()
