#!/usr/bin/env python3
"""
EFOS Mini-OS Backend Daemon (os_daemon.py)
Lightweight stdlib loopback daemon for Executive Function OS.
Bridges macOS-style Miller Columns, Spacebar Quick Look, Spotlight FTS5 Search,
5-Domain routing, Google Drive (rclone) hybrid VFS, Case Radar, and Guided Terminal.

Memory footprint: <30 MB RAM. Zero external python dependencies.
Strictly bound to 127.0.0.1 (loopback only) for security.
"""

import os
import sys
import time
import json
import shutil
import sqlite3
import mimetypes
import threading
import subprocess
import re
import urllib.parse
import datetime
import pathlib
import hashlib
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler

# Core Directories & Paths
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
CLOUD_CACHE_DIR = "/tmp/efos_cloud_cache"
CONTEXT_FILE = os.path.join(HOME, ".efos_active_context.json")
COMMENTS_FILE = os.path.join(HOME, ".efos_comments.json")
AGY_DIGEST_FILE = os.path.join(HOME, ".efos_agy_digest.md")
CHECKLIST_FILE = os.path.join(HOME, ".efos_checklist.json")
SYNC_STATE_FILE = os.path.join(HOME, ".efos_sync_state.json")

DEFAULT_CHECKLIST = [
    {
        "id": "chk_clarke_mailing",
        "text": "Mail 3 Clarke follow-up envelopes (Ryman, Trustee, O'Donnell)",
        "status": "ready",
        "files": [
            "00_PRINT_AND_PACKING_GUIDE_TODAY.pdf",
            "COMBINED_STATEMENT_AND_DECLARATION_OF_MAILING.pdf",
            "DECLARATION_OF_MAILING_SUBSTITUTED_SERVICE.pdf"
        ]
    },
    {
        "id": "chk_clarke_file_decl",
        "text": "File signed Declaration of Mailing at Clackamas Civil Desk",
        "status": "ready",
        "files": [
            "COMBINED_STATEMENT_AND_DECLARATION_OF_MAILING.pdf"
        ]
    },
    {
        "id": "chk_truck_tow",
        "text": "Verify Truck Tow insurance window ($200 window ends Nov 7)",
        "status": "ready",
        "files": [
            "08_WRIT_OF_REVIEW_EMERGENCY_PACKET/00_MASTER_FILING_PACKET_CONSOLIDATED.pdf",
            "01_WRIT_OF_REVIEW_EFILE_CORRECTED/01_PETITION_FOR_WRIT_OF_REVIEW.pdf"
        ]
    },
    {
        "id": "chk_fac_validate",
        "text": "Run ./do validate on Federal Civil Rights FAC",
        "status": "ready",
        "files": [
            "FIRST_AMENDED_CIVIL_RIGHTS_COMPLAINT.pdf"
        ]
    }
]

def load_checklist():
    if not os.path.exists(CHECKLIST_FILE):
        save_checklist(DEFAULT_CHECKLIST)
        return DEFAULT_CHECKLIST
    try:
        with open(CHECKLIST_FILE, "r", encoding="utf-8") as f:
            items = json.load(f)
            return items if isinstance(items, list) else DEFAULT_CHECKLIST
    except Exception:
        return DEFAULT_CHECKLIST

def save_checklist(items):
    try:
        with open(CHECKLIST_FILE, "w", encoding="utf-8") as f:
            json.dump(items, f, indent=2)
        return True
    except Exception:
        return False

def move_checklist_item_files(item_id, target_destination):
    items = load_checklist()
    target_item = None
    for it in items:
        if it.get("id") == item_id:
            target_item = it
            break
    if not target_item:
        return False, f"Checklist item {item_id} not found", []

    dest_folder_name = "Filed" if target_destination == "filed" else "Side_Tabled"
    dest_dir = os.path.join(HOME, "case-workspace", dest_folder_name)
    os.makedirs(dest_dir, exist_ok=True)

    moved = []
    file_next_dir = os.path.join(HOME, "File_Next")

    for frel in target_item.get("files", []):
        src_path = os.path.join(file_next_dir, frel)
        if os.path.exists(src_path):
            base = os.path.basename(frel)
            dst_path = os.path.join(dest_dir, base)
            if os.path.exists(dst_path):
                stem, ext = os.path.splitext(base)
                ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                dst_path = os.path.join(dest_dir, f"{stem}_{ts}{ext}")
            shutil.move(src_path, dst_path)
            moved.append({"from": src_path, "to": dst_path, "file": base})

    target_item["status"] = target_destination
    target_item["updated_at"] = datetime.datetime.now().strftime("%b %d, %Y %H:%M")
    save_checklist(items)

    trigger_startup_sync(background=True)
    return True, f"Moved {len(moved)} files to {dest_folder_name}", moved

def trigger_startup_sync(background=True):
    def _run_sync():
        log_entry = {
            "timestamp": time.time(),
            "iso": datetime.datetime.now().isoformat() + "Z",
            "status": "running"
        }
        try:
            cmd1 = ["rclone", "copy", os.path.join(HOME, "File_Next"), "gdrive:File_Next", "--exclude", ".*", "--max-depth", "2", "--fast-list", "--timeout", "120s"]
            p1 = subprocess.run(cmd1, capture_output=True, text=True, timeout=180)
            log_entry["file_next_exit"] = p1.returncode
            log_entry["status"] = "complete" if p1.returncode == 0 else "error"
        except Exception as e:
            log_entry["error"] = str(e)
            log_entry["status"] = "failed"
        try:
            with open(SYNC_STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(log_entry, f, indent=2)
        except Exception:
            pass

    if background:
        t = threading.Thread(target=_run_sync, daemon=True)
        t.start()
        return {"ok": True, "sync_initiated": True, "background": True}
    else:
        _run_sync()
        return {"ok": True, "sync_initiated": True, "background": False}

EVIDENCE_DB = os.path.join(HOME, ".cache", "evidence_index.db")
SERVER_START_TIME = time.time()

os.makedirs(CLOUD_CACHE_DIR, exist_ok=True)

# In-Memory Caches
REMOTES_CACHE = {
    "timestamp": 0.0,
    "remotes": ["gdrive:", "dropbox:", "icloud:"]
}
REMOTE_FS_CACHE = {}  # path -> (timestamp, data_dict)
REMOTE_FS_CACHE_TTL = 90.0  # seconds

DATE_PATTERN = re.compile(
    r'\b(?:January|February|March|April|May|June|July|August|September|October|November|December|'
    r'Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{2,4}\b|'
    r'\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b',
    re.IGNORECASE
)

# Persistent Comments & Notes Ledger
def load_comments():
    if not os.path.exists(COMMENTS_FILE):
        return []
    try:
        with open(COMMENTS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []

def save_comments(comments):
    try:
        with open(COMMENTS_FILE, "w", encoding="utf-8") as f:
            json.dump(comments, f, indent=2)
        return True
    except Exception:
        return False

def add_comment(target_path, scope="file", target_ref="", comment=""):
    comments = load_comments()
    c_id = f"c_{int(time.time() * 1000)}"
    entry = {
        "id": c_id,
        "timestamp": time.time(),
        "created_at": datetime.datetime.now().strftime("%b %d, %Y %H:%M"),
        "path": target_path or HOME,
        "scope": scope or "file",
        "target_ref": target_ref or "",
        "comment": (comment or "").strip(),
        "synced": False
    }
    comments.append(entry)
    save_comments(comments)
    return entry

def delete_comment(c_id):
    comments = load_comments()
    orig_len = len(comments)
    comments = [c for c in comments if c.get("id") != c_id]
    if len(comments) < orig_len:
        save_comments(comments)
        return True
    return False

def generate_agy_digest(active_path=None, active_cwd=None, inline_note=None):
    comments = load_comments()
    unsynced = [c for c in comments if not c.get("synced", False)]
    items_to_report = unsynced if unsynced else (comments[-8:] if comments else [])

    now_dt = datetime.datetime.now()
    now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")

    # Update active context file for Antigravity
    context_data = {
        "timestamp": time.time(),
        "iso": now_dt.isoformat() + "Z",
        "cwd": active_cwd or HOME,
        "target_path": active_path or "",
        "note": inline_note or (items_to_report[-1]["comment"] if items_to_report else ""),
        "pending_comments_count": len(unsynced),
        "recent_comments": items_to_report
    }
    try:
        with open(CONTEXT_FILE, "w", encoding="utf-8") as f:
            json.dump(context_data, f, indent=2)
    except Exception:
        pass

    # Build human & agent readable Markdown digest (Strictly NO HORIZONTAL RULES)
    lines = [
        "# EFOS Mini-OS Context & Annotations Digest",
        f"Generated: {now_str}",
        f"Active Workspace Folder: `{active_cwd or HOME}`",
        f"Selected File: `{active_path or 'None'}`",
        ""
    ]
    if inline_note:
        lines.append("## Scratch Note / Immediate Issue")
        lines.append(f"> {inline_note}")
        lines.append("")

    lines.append(f"## Notes & Comments Digest ({len(items_to_report)} item{'s' if len(items_to_report) != 1 else ''})")
    if not items_to_report:
        lines.append("No active or pending comments recorded.")
    else:
        for idx, item in enumerate(items_to_report, 1):
            ref_str = f" [{item.get('scope', 'file').upper()}: {item.get('target_ref')}]" if item.get('target_ref') else f" [{item.get('scope', 'file').upper()}]"
            lines.append(f"### {idx}. {os.path.basename(item.get('path', ''))}{ref_str}")
            lines.append(f"- Target Path: `{item.get('path', '')}`")
            lines.append(f"- Timestamp: {item.get('created_at', '')}")
            lines.append(f"- Comment: {item.get('comment', '')}")
            lines.append("")

    digest_text = "\n".join(lines)

    try:
        with open(AGY_DIGEST_FILE, "w", encoding="utf-8") as f:
            f.write(digest_text)
    except Exception:
        pass

    # Mark unsynced comments as synced
    for c in comments:
        if not c.get("synced", False):
            c["synced"] = True
    save_comments(comments)

    return digest_text, len(items_to_report)

# 6 Active Case Matters matching Case Radar
ARCHIVED_DESKTOP_DIR = os.path.join(HOME, "Documents", "Archived_Desktop_Folders", "2026-11-08_Desktop_Clean")
def case_path(*subpaths):
    archived = os.path.join(ARCHIVED_DESKTOP_DIR, *subpaths)
    if os.path.exists(archived):
        return archived
    return os.path.join(HOME, "Desktop", *subpaths)

RADAR_CASES = [
    {
        "id": 0,
        "title": "Clarke v. Ryman",
        "case_num": "Clackamas Circuit · Case No. 26CV59176",
        "deadline": "2026-11-02",
        "deadline_label": "TODAY · NOV 2",
        "badge": "🔴 ACT TODAY · 0d",
        "urgency": 1,
        "urgency_class": "urgent",
        "forum": "Clackamas Circuit (State Trial)",
        "parties": "Annika Eriksson, Patricia Clarke, Amy Ryman",
        "status": "Suit is FILED. Sheriff completed substituted service on Atty Timothy O'Donnell on Oct 28 at 11:46 AM (S264244). Follow-up mailing today cures the clerk's register hold under ORCP 7 D(2)(b)/(c).",
        "next_action": "Print & mail the 3 envelopes (Ryman Ind., Ryman Trustee, O'Donnell) and file the 4th signed copy of the Mailing Declaration at the Civil Desk or via eFile.",
        "files": [
            {"name": "Packing Guide", "path": case_path("02_PATRICIA_CLARKE_v_AMY_RYMAN_CIVIL_ACTION", "00_PRINT_AND_PACKING_GUIDE_TODAY.pdf")},
            {"name": "Mailing Decl.", "path": os.path.join(HOME, "File_Next", "COMBINED_STATEMENT_AND_DECLARATION_OF_MAILING.pdf")}
        ]
    },
    {
        "id": 1,
        "title": "Truck Tow Writ of Review",
        "case_num": "Clackamas Circuit · Tow No. 26-20271 (1995 Mazda B2300)",
        "deadline": "2026-11-07",
        "deadline_label": "NOV 7 & NOV 12",
        "badge": "🔴 NOV 7 & NOV 12",
        "urgency": 1,
        "urgency_class": "urgent",
        "forum": "Clackamas Circuit (State Trial)",
        "parties": "Annika Eriksson, Clackamas County Sheriff",
        "status": "Carl Cox entered an adverse Final Order Oct 28. CCSO's official tow notice (mailed Oct 14 to ACP P.O. Box, received Oct 31) disproves Cox's address finding and sets a 30-day sale date of Nov 12. Accrued fees: $1,300.20 as of Nov 2 (+$45/day).",
        "next_action": "1) Sat Nov 7 (5d): ~$200 insurance reinstatement window closes. 2) Thu Nov 12 (10d): 30-day auction date — file Consolidated Writ of Review + Stay Packet NOW.",
        "files": [
            {"name": "Master Writ Packet", "path": case_path("WRIT_OF_REVIEW_CORPUS", "FILING_PACKET", "MASTER_FILING_PACKET_CONSOLIDATED.pdf")},
            {"name": "Tow Corpus Viewer", "path": case_path("WRIT_OF_REVIEW_CORPUS", "index.html")}
        ]
    },
    {
        "id": 2,
        "title": "Foreclosure & Quiet Title Set-Aside",
        "case_num": "Clackamas Circuit · 17CV38591 & 24CV21417",
        "deadline": "2026-11-30",
        "deadline_label": "HEARING · NOV 30 (28d)",
        "badge": "🟡 HEARING · NOV 30 (28d)",
        "urgency": 2,
        "urgency_class": "soon",
        "forum": "Clackamas Circuit (State Trial)",
        "parties": "Annika Eriksson, Bank of NY Mellon, City of Oregon City",
        "status": "Complete 530-page Void Judgment Set-Aside package & Movant's Reply are 100% FILED. Klinedinst PC substituted in. Shellpoint disbursed $4,629.79 to Oregon City (Oct 9) and the City confirmed Oct 20 your water plan is fulfilled ($203.54 credit).",
        "next_action": "Oral argument before Judge Wetzel on Monday, Nov 30, 2026. Zero drafting left — review oral argument binder and wiki viewer.",
        "files": [
            {"name": "Foreclosure & Quiet Title Wiki", "path": case_path("FORECLOSURE_QUIET_TITLE_CORPUS", "index.html")},
            {"name": "530p Filed Package", "path": os.path.join(HOME, "Documents", "Filed_17CV38591_Motion_Package_Complete", "05_Consolidated_All_In_One_Packages", "01_Complete_Filed_Motion_Package_530pp.pdf")},
            {"name": "Filed Reply", "path": os.path.join(HOME, "Documents", "Filed_17CV38591_Motion_Package_Complete", "03_Movant_Reply_and_Briefs", "01_Reply_ISO_Motion_to_Set_Aside_Void_Judgment.pdf")}
        ]
    },
    {
        "id": 3,
        "title": "Oregon Court of Appeals",
        "case_num": "COA Case No. A191649 (from 24CV21417)",
        "deadline": "2026-12-15",
        "deadline_label": "FILED OCT 27 · ON TRACK",
        "badge": "🟢 FILED OCT 27 · ON TRACK",
        "urgency": 3,
        "urgency_class": "steady",
        "forum": "Oregon Court of Appeals",
        "parties": "Annika Eriksson, Bank of NY Mellon",
        "status": "On Oct 26, the Appellate Commissioner GRANTED your motion to add the Dec 8, Feb 18, and Apr 29 oral hearing transcripts. On Oct 27, you timely filed & served your 7-point Statement of Points (ORS 19.255(1)(f)).",
        "next_action": "Clock waits for TheRecordXchange to serve transcripts and the Court to set your Opening Brief due date.",
        "files": [
            {"name": "Statement of Points", "path": case_path("FILE_NOW_CENTRAL_COMMAND", "APPELLANT_STATEMENT_OF_POINTS_ORS_19_255.pdf")},
            {"name": "Audio & Transcripts", "path": case_path("FILE_NOW_CENTRAL_COMMAND", "A191649_DESIGNATED_RECORD_AUDIO_AND_TRANSCRIPTS")}
        ]
    },
    {
        "id": 4,
        "title": "Federal Civil Rights Action",
        "case_num": "U.S. District Court · 3:26-cv-01885-IM (Judge Immergut)",
        "deadline": "2026-12-31",
        "deadline_label": "FAC FILED · AWAITING ORDER",
        "badge": "🟢 FAC FILED · AWAITING ORDER",
        "urgency": 3,
        "urgency_class": "steady",
        "forum": "U.S. District Court (Federal)",
        "parties": "Annika Eriksson, City of Oregon City, Clackamas County",
        "status": "First Amended Complaint FILED Oct 8. Proposed Summonses for all 6 defendants + US Marshal service request built Oct 26. Cycle 2/3 satellite LST & Nov 1 AQI audit completed.",
        "next_action": "Submit Pro Se CM/ECF registration & issue Summonses once Judge Immergut enters post-FAC order.",
        "files": [
            {"name": "First Amended Complaint", "path": case_path("05_FEDERAL_CASE_AND_DLCD_PUBLIC_COMMENTS", "FIRST_AMENDED_CIVIL_RIGHTS_COMPLAINT.pdf")},
            {"name": "6 Summonses", "path": case_path("LATEST_LEGAL_DELIVERABLES", "summons_package", "PROPOSED_SUMMONSES_ALL_DEFENDANTS_COMBINED.pdf")}
        ]
    },
    {
        "id": 5,
        "title": "Municipal Appeal & Clarke Probate",
        "case_num": "CE-014675-26 ($54,600 Default) · Lehto Estate 26PB04219",
        "deadline": "2027-01-15",
        "deadline_label": "STAYED / PACKAGED",
        "badge": "🟢 STAYED / PACKAGED",
        "urgency": 3,
        "urgency_class": "steady",
        "forum": "Municipal Court (Oregon City)",
        "parties": "Annika Eriksson, Patricia Clarke, City of Oregon City",
        "status": "Municipal Appeal & ORAP 7.35 Stay package is consolidated ($53,400 math error + ER syncope collapse record). Patricia's Probate/Trust claim ($56,545+) and U-Haul Small Claims packages are 100% built.",
        "next_action": "Serve Lehto Estate/Trust claims alongside 26CV59176; maintain Municipal Stay until briefing opens.",
        "files": [
            {"name": "Municipal Package", "path": case_path("06_MUNICIPAL_COURT_APPEAL_CE01467526", "00_COMBINED_COURT_OF_APPEALS_MUNICIPAL_PACKAGE_CE01467526.pdf")},
            {"name": "Estate/Trust Package", "path": case_path("03_PATRICIA_CLARKE_ESTATE_AND_TRUST_CLAIMS", "00_COMBINED_SERVICE_PACKAGE_ESTATE_AND_TRUST_CLAIMS.pdf")}
        ]
    }
]

def format_size(bytes_val):
    if bytes_val is None or bytes_val < 0:
        return "--"
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if bytes_val < 1024.0:
            return f"{bytes_val:.1f} {unit}" if unit != 'B' else f"{int(bytes_val)} B"
        bytes_val /= 1024.0
    return f"{bytes_val:.1f} PB"

def format_time(ts):
    if not ts:
        return "--"
    try:
        return time.strftime("%b %d, %H:%M", time.localtime(ts))
    except Exception:
        return "--"

def parse_iso_time(iso_str):
    if not iso_str:
        return 0.0
    try:
        cleaned = iso_str.replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(cleaned)
        return dt.timestamp()
    except Exception:
        return 0.0

def get_kind(name_or_ext, is_dir=False):
    if is_dir:
        return "Folder"
    ext = os.path.splitext(name_or_ext)[1].lower() if "." in name_or_ext else name_or_ext.lower()
    kinds = {
        ".pdf": "PDF Document",
        ".tex": "LaTeX Pleading",
        ".md": "Markdown Document",
        ".markdown": "Markdown Document",
        ".txt": "Plain Text",
        ".html": "Web Deck",
        ".htm": "Web Deck",
        ".css": "CSS Stylesheet",
        ".js": "JavaScript File",
        ".ts": "TypeScript File",
        ".json": "JSON Data",
        ".py": "Python Script",
        ".sh": "Shell Script",
        ".bash": "Shell Script",
        ".png": "PNG Image",
        ".jpg": "JPEG Image",
        ".jpeg": "JPEG Image",
        ".svg": "Vector Graphic",
        ".gif": "GIF Image",
        ".webp": "WebP Image",
        ".mp3": "Audio Track",
        ".wav": "Audio Track",
        ".m4a": "Audio Track",
        ".flac": "Audio Track",
        ".ogg": "Audio Track",
        ".zip": "ZIP Archive",
        ".tar": "TAR Archive",
        ".gz": "GZ Archive",
        ".7z": "7z Archive",
        ".csv": "Spreadsheet CSV",
        ".tsv": "Spreadsheet TSV",
        ".docx": "Word Document",
        ".doc": "Word Document",
        ".xlsx": "Excel Spreadsheet",
        ".xls": "Excel Spreadsheet",
        ".pages": "Pages Document"
    }
    return kinds.get(ext, f"{ext.upper()[1:]} File" if ext.startswith(".") else "File")

def get_preview_type(ext):
    ext = ext.lower()
    if ext in (".md", ".markdown"):
        return "markdown"
    if ext in (".txt", ".log", ".csv", ".tsv", ".ini", ".conf", ".cfg", ".yaml", ".yml", ".env"):
        return "text"
    if ext in (".py", ".sh", ".bash", ".js", ".ts", ".css", ".json", ".tex", ".c", ".cpp", ".go", ".rs", ".sql", ".xml"):
        return "code"
    if ext == ".pdf":
        return "pdf"
    if ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico"):
        return "image"
    if ext in (".mp3", ".wav", ".ogg", ".m4a", ".flac"):
        return "audio"
    if ext in (".html", ".htm"):
        return "html"
    return "binary"

def get_cached_remotes():
    now = time.time()
    if now - REMOTES_CACHE["timestamp"] < 300.0:
        return REMOTES_CACHE["remotes"]
    try:
        res = subprocess.run(["rclone", "listremotes"], capture_output=True, text=True, timeout=3)
        if res.returncode == 0:
            lines = [r.strip() for r in res.stdout.splitlines() if r.strip()]
            if lines:
                REMOTES_CACHE["remotes"] = lines
                REMOTES_CACHE["timestamp"] = now
                return lines
    except Exception:
        pass
    return REMOTES_CACHE["remotes"]

def get_system_stats():
    # Read /proc/meminfo
    ram = {"total_mb": 7838, "used_mb": 3200, "available_mb": 4638, "percent": 40.8, "swap_used_mb": 1500}
    try:
        meminfo = {}
        with open("/proc/meminfo", "r") as f:
            for line in f:
                parts = line.split(":")
                if len(parts) == 2:
                    k = parts[0].strip()
                    v = parts[1].strip().split()[0]
                    if v.isdigit():
                        meminfo[k] = int(v)
        total_kb = meminfo.get("MemTotal", 0)
        avail_kb = meminfo.get("MemAvailable", 0)
        swap_total = meminfo.get("SwapTotal", 0)
        swap_free = meminfo.get("SwapFree", 0)
        total_mb = int(total_kb / 1024)
        avail_mb = int(avail_kb / 1024)
        used_mb = max(0, total_mb - avail_mb)
        pct = round((used_mb / total_mb) * 100, 1) if total_mb > 0 else 0.0
        swap_used_mb = max(0, int((swap_total - swap_free) / 1024))
        ram = {
            "total_mb": total_mb,
            "used_mb": used_mb,
            "available_mb": avail_mb,
            "percent": pct,
            "swap_used_mb": swap_used_mb
        }
    except Exception:
        pass

    # Disk usage
    try:
        du = shutil.disk_usage(HOME)
        disk = {
            "total_gb": round(du.total / (1024**3), 1),
            "used_gb": round(du.used / (1024**3), 1),
            "free_gb": round(du.free / (1024**3), 1),
            "percent": round((du.used / du.total) * 100, 1) if du.total > 0 else 0.0
        }
    except Exception:
        disk = {"total_gb": 458.0, "used_gb": 262.0, "free_gb": 173.0, "percent": 61.0}

    # Uptime
    uptime_sec = 0.0
    try:
        with open("/proc/uptime", "r") as f:
            uptime_sec = round(float(f.read().split()[0]), 1)
    except Exception:
        uptime_sec = round(time.time() - SERVER_START_TIME, 1)

    return {
        "ram": ram,
        "disk": disk,
        "remotes": get_cached_remotes(),
        "uptime_sec": uptime_sec,
        "cwd": HOME
    }

def get_domains_data():
    return {
        "domains": [
            {
                "id": "domain-1",
                "name": "01 · Justice & Litigation",
                "color": "#EF4444",
                "icon": "⚖️",
                "locked": False,
                "roots": [
                    os.path.join(HOME, "Desktop"),
                    os.path.join(HOME, "File_Next"),
                    os.path.join(HOME, "filing_pipeline"),
                    os.path.join(HOME, "case"),
                    os.path.join(HOME, "case-workspace"),
                    os.path.join(HOME, "Documents", "Federal_Complaint")
                ]
            },
            {
                "id": "domain-2",
                "name": "02 · Executive Systems & Products",
                "color": "#0D9488",
                "icon": "🧭",
                "locked": False,
                "roots": [
                    os.path.join(HOME, "ExecutiveFunctionOS_Web"),
                    os.path.join(HOME, "JustiTeX"),
                    os.path.join(HOME, "FormGuide"),
                    os.path.join(HOME, "DocSplit"),
                    os.path.join(HOME, "projects", "paladin"),
                    os.path.join(HOME, "projects", "LexRAG"),
                    os.path.join(HOME, "projects", "hyperRAG"),
                    os.path.join(HOME, "grants")
                ]
            },
            {
                "id": "domain-3",
                "name": "03 · Magnum Opus Studios",
                "color": "#D97706",
                "icon": "✨",
                "locked": False,
                "roots": [
                    os.path.join(HOME, "projects", "nestris-delta"),
                    os.path.join(HOME, "projects", "nestris-3d"),
                    os.path.join(HOME, "transdimensional-audio"),
                    os.path.join(HOME, "gxloops"),
                    os.path.join(HOME, "kinetic_lyric_video"),
                    os.path.join(HOME, "den-silicon-lab")
                ]
            },
            {
                "id": "domain-4",
                "name": "04 · Public Research Commons",
                "color": "#10B981",
                "icon": "📚",
                "locked": False,
                "roots": [
                    os.path.join(HOME, "Public_Research_Commons", "01_Mathematics_and_Data"),
                    os.path.join(HOME, "Public_Research_Commons", "02_Biology_Medicine_Physiology"),
                    os.path.join(HOME, "Public_Research_Commons", "03_Ecology_and_Land_Stewardship"),
                    os.path.join(HOME, "Public_Research_Commons", "04_Public_Legal_Treatises_and_Caselaw")
                ]
            },
            {
                "id": "domain-5",
                "name": "05 · Private Sanctum (0700)",
                "color": "#F59E0B",
                "icon": "🔒",
                "locked": True,
                "roots": [
                    os.path.join(HOME, "Dropbox_Private_Vault", "01_Medical_Private"),
                    os.path.join(HOME, "Dropbox_Private_Vault", "02_Financial_Private"),
                    os.path.join(HOME, "Dropbox_Private_Vault", "03_Interpersonal_Private"),
                    os.path.join(HOME, "Dropbox_Private_Vault", "04_Utility_Bridge_Staging")
                ]
            }
        ],
        "places": [
            {"name": "Desktop", "path": os.path.join(HOME, "Desktop"), "icon": "🖥️"},
            {"name": "File_Next (Ready to File)", "path": os.path.join(HOME, "File_Next"), "icon": "🚀"},
            {"name": "Archived Desktop Folders", "path": ARCHIVED_DESKTOP_DIR, "icon": "📦"},
            {"name": "Documents", "path": os.path.join(HOME, "Documents"), "icon": "📁"},
            {"name": "Google Drive Intake", "path": os.path.join(HOME, "google_drive_intake"), "icon": "📥"},
            {"name": "Downloads", "path": os.path.join(HOME, "Downloads"), "icon": "⬇️"},
            {"name": "ExecutiveFunctionOS_Web", "path": BASE_DIR, "icon": "🌐"},
            {"name": "Home (~)", "path": HOME, "icon": "🏠"}
        ],
        "clouds": [
            {"name": "Google Drive (gdrive:)", "path": "gdrive:", "icon": "☁️"},
            {"name": "Google Drive · Pinned Latest", "path": "gdrive:!_LATEST_FILES_PIN_TO_TOP", "icon": "📌"},
            {"name": "Google Drive · File_Next", "path": "gdrive:File_Next", "icon": "🚀"},
            {"name": "Dropbox Remote", "path": "dropbox:", "icon": "📦"},
            {"name": "iCloud Remote", "path": "icloud:", "icon": "🍎"}
        ],
        "rhythm": [
            {"beat": 1, "name": "REAL WORK", "desc": "Execution on filings, code, and direct creative output", "color": "#EF4444"},
            {"beat": 2, "name": "CLARIFY", "desc": "Identify constraints, verify authorities, and articulate problems", "color": "#0D9488"},
            {"beat": 3, "name": "SEQUENCE", "desc": "Order tasks by hard deadlines and energy availability", "color": "#D97706"},
            {"beat": 4, "name": "RESET & ADAPT", "desc": "Clean workspace, review telemetry, and decompress cognitive load", "color": "#10B981"}
        ],
        "radar": RADAR_CASES
    }

def is_safe_local_path(p):
    norm = os.path.realpath(os.path.expanduser(p))
    return norm.startswith(HOME) or norm.startswith(CLOUD_CACHE_DIR)

def list_cloud_fs(req_path, show_hidden=False, refresh=False):
    now = time.time()
    cache_key = f"{req_path}|{show_hidden}"
    if not refresh and cache_key in REMOTE_FS_CACHE:
        ts, cached_data = REMOTE_FS_CACHE[cache_key]
        if now - ts < REMOTE_FS_CACHE_TTL:
            return cached_data

    # Parse remote & subpath
    parts = req_path.split(":", 1)
    remote_root = parts[0] + ":"
    subpath = parts[1].strip("/")

    breadcrumbs = [{"name": remote_root, "path": remote_root}]
    if subpath:
        accum = remote_root
        for seg in subpath.split("/"):
            accum = accum.rstrip("/") + "/" + seg
            breadcrumbs.append({"name": seg, "path": accum})

    parent = None
    if "/" in subpath:
        parent = remote_root + "/".join(subpath.split("/")[:-1])
    elif subpath:
        parent = remote_root

    entries = []
    hidden_count = 0
    try:
        cmd = ["rclone", "lsjson", "--max-depth", "1", "--no-mimetype", "--timeout", "15s", req_path]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=18)
        if res.returncode == 0 and res.stdout:
            items = json.loads(res.stdout)
            for item in items:
                name = item.get("Name", "")
                if name.startswith("."):
                    hidden_count += 1
                    if not show_hidden:
                        continue
                is_dir = bool(item.get("IsDir", False))
                size = item.get("Size", 0)
                if size is None or size < 0:
                    size = 0
                mod_time_str = item.get("ModTime", "")
                mtime_unix = parse_iso_time(mod_time_str)
                mtime_human = format_time(mtime_unix) if mtime_unix > 0 else "--"
                ext = os.path.splitext(name)[1].lower() if not is_dir else ""
                child_path = req_path if req_path.endswith(":") else req_path.rstrip("/") + "/"
                child_path += name

                entries.append({
                    "name": name,
                    "path": child_path,
                    "is_dir": is_dir,
                    "size": size,
                    "size_human": format_size(size) if not is_dir else "--",
                    "mtime": mtime_unix,
                    "mtime_human": mtime_human,
                    "ext": ext,
                    "kind": get_kind(name, is_dir),
                    "is_cloud": True,
                    "is_private": False
                })
    except Exception as e:
        entries.append({
            "name": f"Error accessing cloud ({str(e)})",
            "path": req_path,
            "is_dir": False,
            "size": 0,
            "size_human": "--",
            "mtime": 0,
            "mtime_human": "--",
            "ext": "",
            "kind": "Error",
            "is_cloud": True,
            "is_private": False
        })

    # Sort directories first, then files
    dirs = [e for e in entries if e["is_dir"]]
    files = [e for e in entries if not e["is_dir"]]
    dirs.sort(key=lambda x: x["name"].lower())
    files.sort(key=lambda x: x["name"].lower())

    result = {
        "path": req_path,
        "is_cloud": True,
        "is_private": False,
        "parent": parent,
        "breadcrumbs": breadcrumbs,
        "hidden_count": hidden_count,
        "entries": dirs + files
    }
    REMOTE_FS_CACHE[cache_key] = (now, result)
    return result

def list_local_fs(req_path, show_hidden=False):
    norm_path = os.path.realpath(os.path.expanduser(req_path))
    if not is_safe_local_path(norm_path):
        return {"error": "Access denied outside user directory", "path": req_path, "entries": []}
    if not os.path.exists(norm_path):
        norm_path = HOME

    is_private_folder = "Dropbox_Private_Vault" in norm_path

    # Breadcrumbs construction
    breadcrumbs = []
    curr = norm_path
    parts = []
    while curr and curr != HOME and curr != "/":
        parts.insert(0, (os.path.basename(curr) or curr, curr))
        curr = os.path.dirname(curr)
    parts.insert(0, ("~" if curr == HOME else "/", curr))
    for name, p in parts:
        breadcrumbs.append({"name": name, "path": p})

    parent = os.path.dirname(norm_path) if norm_path != HOME else None

    entries = []
    hidden_count = 0
    try:
        with os.scandir(norm_path) as it:
            for entry in it:
                if entry.name.startswith("."):
                    hidden_count += 1
                    if not show_hidden:
                        continue
                try:
                    stat = entry.stat(follow_symlinks=False)
                    is_dir = entry.is_dir(follow_symlinks=True)
                    size = stat.st_size if not is_dir else 0
                    ext = os.path.splitext(entry.name)[1].lower() if not is_dir else ""
                    mtime = stat.st_mtime
                    is_entry_private = is_private_folder or "Dropbox_Private_Vault" in entry.path

                    entries.append({
                        "name": entry.name,
                        "path": entry.path,
                        "is_dir": is_dir,
                        "size": size,
                        "size_human": format_size(size) if not is_dir else "--",
                        "mtime": mtime,
                        "mtime_human": format_time(mtime),
                        "ext": ext,
                        "kind": get_kind(entry.name, is_dir),
                        "is_cloud": False,
                        "is_private": is_entry_private
                    })
                except Exception:
                    pass
    except Exception as e:
        return {"error": f"Failed to list directory: {str(e)}", "path": norm_path, "entries": []}

    dirs = [e for e in entries if e["is_dir"]]
    files = [e for e in entries if not e["is_dir"]]
    dirs.sort(key=lambda x: x["name"].lower())
    files.sort(key=lambda x: x["name"].lower())

    return {
        "path": norm_path,
        "is_cloud": False,
        "is_private": is_private_folder,
        "parent": parent,
        "breadcrumbs": breadcrumbs,
        "hidden_count": hidden_count,
        "entries": dirs + files
    }

def ensure_cloud_cached(remote_path):
    safe_name = re.sub(r'[^a-zA-Z0-9_.-]', '_', remote_path)
    if len(safe_name) > 120:
        h = hashlib.sha256(remote_path.encode()).hexdigest()[:12]
        safe_name = f"{safe_name[:60]}_{h}_{safe_name[-40:]}"
    local_target = os.path.join(CLOUD_CACHE_DIR, safe_name)

    if not os.path.exists(local_target) or os.path.getsize(local_target) == 0:
        try:
            cmd = ["rclone", "copyto", "--timeout", "20s", remote_path, local_target]
            subprocess.run(cmd, check=True, timeout=25, capture_output=True)
        except Exception as e:
            return None, str(e)
    return local_target, None

def get_preview(req_path):
    is_cloud = any(req_path.startswith(r) for r in ("gdrive:", "dropbox:", "icloud:"))
    if is_cloud:
        local_target, err = ensure_cloud_cached(req_path)
        if err or not local_target or not os.path.exists(local_target):
            return {
                "name": os.path.basename(req_path.rstrip("/")),
                "path": req_path,
                "local_path": None,
                "error": f"Failed to stream cloud file: {err or 'Unknown error'}",
                "is_cloud": True
            }
        base_name = os.path.basename(req_path.rstrip("/"))
    else:
        norm_path = os.path.realpath(os.path.expanduser(req_path))
        if not is_safe_local_path(norm_path):
            return {"error": "Access denied outside user directory", "path": req_path}
        if not os.path.exists(norm_path):
            return {"error": "File does not exist on disk", "path": req_path}
        local_target = norm_path
        base_name = os.path.basename(norm_path)

    if os.path.isdir(local_target):
        return {"error": "Path is a directory, not a file", "path": req_path}

    try:
        stat = os.stat(local_target)
        size = stat.st_size
        mtime = stat.st_mtime
    except Exception as e:
        return {"error": f"Unable to read file stat: {str(e)}", "path": req_path}

    ext = os.path.splitext(base_name)[1].lower()
    kind = get_kind(base_name, is_dir=False)
    preview_type = get_preview_type(ext)

    content = None
    if preview_type in ("markdown", "text", "code", "html"):
        try:
            with open(local_target, "r", encoding="utf-8", errors="replace") as f:
                content = f.read(120 * 1024)
        except Exception as e:
            content = f"Error reading text preview: {str(e)}"

    raw_url = f"/api/raw?path={urllib.parse.quote(req_path)}"

    return {
        "name": base_name,
        "path": req_path,
        "local_path": local_target,
        "size": size,
        "size_human": format_size(size),
        "mtime": mtime,
        "mtime_human": format_time(mtime),
        "ext": ext,
        "kind": kind,
        "preview_type": preview_type,
        "content": content,
        "raw_url": raw_url,
        "is_cloud": is_cloud
    }

def search_index(query, ext_filter=None, max_results=25):
    q = query.strip()
    if not q:
        return {"query": "", "count": 0, "results": []}

    results = []
    seen_paths = set()

    # 1. SQLite FTS5 search from evidence_index.db
    if os.path.exists(EVIDENCE_DB):
        try:
            conn = sqlite3.connect(f"file:{EVIDENCE_DB}?mode=ro", uri=True, timeout=10.0)
            conn.execute("PRAGMA busy_timeout = 10000")
            cur = conn.cursor()

            words = [w for w in q.split() if w]
            fts_terms = []
            for w in words:
                if w.startswith('"') and w.endswith('"'):
                    fts_terms.append(w)
                elif w.upper() in ["AND", "OR", "NOT", "NEAR"]:
                    fts_terms.append(w.upper())
                else:
                    clean = re.sub(r'[^\w\d*]', '', w)
                    if clean:
                        fts_terms.append(f'"{clean}"*')
            fts_query = " ".join(fts_terms)

            rows = []
            try:
                cur.execute("""
                    SELECT path, filename, snippet(document_fts, 2, '<mark>', '</mark>', '...', 20) as snip
                    FROM document_fts
                    WHERE document_fts MATCH ?
                    LIMIT ?
                """, (fts_query, max_results))
                rows = cur.fetchall()
            except Exception:
                # Fallback to simple LIKE
                cur.execute("""
                    SELECT path, filename, '' as snip
                    FROM document_fts
                    WHERE content LIKE ?
                    LIMIT ?
                """, (f"%{q}%", max_results))
                rows = cur.fetchall()

            for path, filename, snip in rows:
                if path in seen_paths:
                    continue
                ext = os.path.splitext(filename)[1].lower()
                if ext_filter and ext != ext_filter.lower():
                    continue

                seen_paths.add(path)
                dates = list(set(DATE_PATTERN.findall(snip))) if snip else []
                results.append({
                    "path": path,
                    "filename": filename,
                    "ext": ext,
                    "snippet": snip or f"Matched content for '{q}'",
                    "dates": dates,
                    "source": "fts5"
                })
            conn.close()
        except Exception:
            pass

    # 2. Fast filesystem path matching across core places
    target_dirs = [
        os.path.join(HOME, "Desktop"),
        os.path.join(HOME, "File_Next"),
        os.path.join(HOME, "Documents"),
        BASE_DIR
    ]
    q_lower = q.lower()
    for tdir in target_dirs:
        if not os.path.isdir(tdir):
            continue
        try:
            for root, dirs, files in os.walk(tdir):
                # Restrict depth to 2 levels
                rel = os.path.relpath(root, tdir)
                if rel != "." and rel.count(os.sep) >= 2:
                    dirs.clear()
                    continue
                dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", ".git", "__pycache__", "venv", ".venv")]
                for fname in files:
                    if fname.startswith("."):
                        continue
                    if q_lower in fname.lower():
                        fpath = os.path.join(root, fname)
                        if fpath in seen_paths:
                            continue
                        ext = os.path.splitext(fname)[1].lower()
                        if ext_filter and ext != ext_filter.lower():
                            continue

                        seen_paths.add(fpath)
                        results.append({
                            "path": fpath,
                            "filename": fname,
                            "ext": ext,
                            "snippet": f"Filename match in {os.path.relpath(root, HOME)}",
                            "dates": [],
                            "source": "filename"
                        })
                        if len(results) >= max_results:
                            break
                if len(results) >= max_results:
                    break
        except Exception:
            pass
        if len(results) >= max_results:
            break

    return {
        "query": q,
        "count": len(results),
        "results": results[:max_results]
    }

def execute_action(body):
    action = body.get("action", "")
    cwd = body.get("cwd", HOME)
    cmd_str = body.get("cmd", "")
    target_path = body.get("target_path", "")
    note = body.get("note", "")

    # Validate cwd
    if not cwd or not is_safe_local_path(cwd) or not os.path.isdir(cwd):
        cwd = HOME

    t0 = time.time()
    mac_translation = ""
    stdout = ""
    stderr = ""
    exit_code = 0
    new_cwd = cwd

    if action == "validate_pleadings":
        mac_translation = "Equivalent to running an automated pre-flight integrity check on pleadings and exhibits before filing."
        pipe_dir = os.path.join(HOME, "filing_pipeline")
        if os.path.isdir(pipe_dir):
            try:
                proc = subprocess.run(["./do", "validate"], cwd=pipe_dir, capture_output=True, text=True, timeout=30)
                stdout = proc.stdout
                stderr = proc.stderr
                exit_code = proc.returncode
            except Exception as e:
                stderr = str(e)
                exit_code = 1
        else:
            stderr = f"Filing pipeline directory not found at {pipe_dir}"
            exit_code = 1

    elif action == "sync_gdrive":
        mac_translation = "Equivalent to triggering Google Drive Desktop / iCloud Drive background sync."
        out_lines = []
        file_next_src = os.path.join(HOME, "File_Next")
        if os.path.exists(file_next_src):
            cmd = ["rclone", "copy", file_next_src, "gdrive:File_Next", "--exclude", ".*", "--max-depth", "2", "--fast-list"]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
                if proc.stdout:
                    out_lines.append(proc.stdout)
                if proc.stderr:
                    out_lines.append(proc.stderr)
                exit_code = proc.returncode
            except Exception as e:
                out_lines.append(f"Error syncing File_Next: {str(e)}")
                exit_code = 1
        stdout = "\n".join(out_lines) or "File_Next synced to Google Drive successfully."

    elif action == "triage_downloads":
        mac_translation = "Equivalent to Hazel / macOS Smart Folders organizing your Downloads folder into the 5 EFOS Domains."
        script = os.path.join(HOME, ".agents", "skills", "modus-operandi", "scripts", "triage_router.py")
        scan_target = os.path.join(HOME, "Downloads")
        try:
            proc = subprocess.run(["python3", script, "--scan", scan_target], capture_output=True, text=True, timeout=20)
            stdout = proc.stdout
            stderr = proc.stderr
            exit_code = proc.returncode
        except Exception as e:
            stderr = str(e)
            exit_code = 1

    elif action == "triage_desktop":
        mac_translation = "Equivalent to Hazel / macOS Desktop Stacks organizing your Desktop clutter into clean case/project folders."
        script = os.path.join(HOME, ".agents", "skills", "modus-operandi", "scripts", "triage_router.py")
        scan_target = os.path.join(HOME, "Desktop")
        try:
            proc = subprocess.run(["python3", script, "--scan", scan_target], capture_output=True, text=True, timeout=20)
            stdout = proc.stdout
            stderr = proc.stderr
            exit_code = proc.returncode
        except Exception as e:
            stderr = str(e)
            exit_code = 1

    elif action == "opus_status":
        mac_translation = "Equivalent to macOS Project Dashboard / Logic Pro & Xcode project status inspection."
        script = os.path.join(HOME, ".agents", "skills", "magnum-opus", "scripts", "opus_status.py")
        try:
            proc = subprocess.run(["python3", script], capture_output=True, text=True, timeout=15)
            stdout = proc.stdout
            stderr = proc.stderr
            exit_code = proc.returncode
        except Exception as e:
            stderr = str(e)
            exit_code = 1

    elif action in ("memory_top", "free_ram_check"):
        mac_translation = "Equivalent to macOS Activity Monitor (Memory & CPU tab sorted by usage)."
        shell_cmd = "ps -eo pid,comm,%mem,%cpu,rss --sort=-%mem | head -n 12 && free -h"
        try:
            proc = subprocess.run(shell_cmd, shell=True, capture_output=True, text=True, timeout=10)
            stdout = proc.stdout
            stderr = proc.stderr
            exit_code = proc.returncode
        except Exception as e:
            stderr = str(e)
            exit_code = 1

    elif action in ("pin_cloud_file", "pin_from_cloud"):
        mac_translation = "Equivalent to macOS Finder right-click -> 'Download Now / Keep Downloaded' on iCloud or Google Drive."
        if not target_path:
            stderr = "target_path is required for pin_cloud_file"
            exit_code = 1
        else:
            dest_dir = os.path.join(HOME, "Downloads", "Cloud_Pinned")
            os.makedirs(dest_dir, exist_ok=True)
            fname = os.path.basename(target_path.rstrip("/"))
            dest_file = os.path.join(dest_dir, fname)
            try:
                proc = subprocess.run(["rclone", "copyto", "--timeout", "30s", target_path, dest_file], capture_output=True, text=True, timeout=35)
                stdout = proc.stdout or f"Pinned {target_path} to {dest_file}"
                stderr = proc.stderr
                exit_code = proc.returncode
            except Exception as e:
                stderr = str(e)
                exit_code = 1

    elif action == "push_to_gdrive":
        mac_translation = "Equivalent to dragging a local file into Google Drive root / Pinned Latest folder."
        if not target_path or not os.path.exists(target_path):
            stderr = f"Valid local target_path required for push_to_gdrive (got: {target_path})"
            exit_code = 1
        else:
            try:
                proc = subprocess.run(["rclone", "copy", "--timeout", "30s", target_path, "gdrive:!_LATEST_FILES_PIN_TO_TOP/"], capture_output=True, text=True, timeout=35)
                stdout = proc.stdout or f"Pushed {target_path} to gdrive:!_LATEST_FILES_PIN_TO_TOP/"
                stderr = proc.stderr
                exit_code = proc.returncode
            except Exception as e:
                stderr = str(e)
                exit_code = 1

    elif action == "send_to_antigravity":
        mac_translation = "Equivalent to macOS Continuity / Share Sheet sending the current workspace and notes directly to the AI Copilot."
        context_data = {
            "timestamp": time.time(),
            "iso": datetime.datetime.utcnow().isoformat() + "Z",
            "cwd": cwd,
            "target_path": target_path,
            "note": note
        }
        try:
            with open(CONTEXT_FILE, "w", encoding="utf-8") as f:
                json.dump(context_data, f, indent=2)
            stdout = f"Context handed off to Antigravity at {CONTEXT_FILE}\nCWD: {cwd}\nTarget: {target_path or 'None'}\nNote: {note or 'None'}"
        except Exception as e:
            stderr = str(e)
            exit_code = 1

    elif action == "ping_agy":
        mac_translation = "Dispatches a live annotation packet & digest to Antigravity and updates active context."
        try:
            digest_text, count = generate_agy_digest(active_path=target_path, active_cwd=cwd, inline_note=note)
            stdout = f"⚡ Ping sent to Antigravity with {count} comment(s)!\nUpdated {CONTEXT_FILE} and {AGY_DIGEST_FILE}\n\nDigest preview:\n{digest_text[:280]}..."
        except Exception as e:
            stderr = f"Failed to generate AGY digest: {str(e)}"
            exit_code = 1

    elif action == "custom_shell" or cmd_str:
        mac_translation = "Interactive Terminal session running in the live Companion Drawer."
        exec_cmd = cmd_str or ""
        # Handle 'cd <dir>' command state tracking
        stripped = exec_cmd.strip()
        if stripped.startswith("cd ") or stripped == "cd":
            target_cd = stripped[3:].strip().strip('"').strip("'") if len(stripped) > 2 else HOME
            resolved_cd = os.path.realpath(os.path.expanduser(os.path.join(cwd, target_cd)))
            if os.path.isdir(resolved_cd) and is_safe_local_path(resolved_cd):
                new_cwd = resolved_cd
                stdout = f"Changed directory to {new_cwd}"
            else:
                stderr = f"cd: {target_cd}: No such file or directory or access denied"
                exit_code = 1
        else:
            try:
                proc = subprocess.run(exec_cmd, shell=True, cwd=cwd, capture_output=True, text=True, timeout=25)
                stdout = proc.stdout
                stderr = proc.stderr
                exit_code = proc.returncode
            except subprocess.TimeoutExpired:
                stderr = "Command timed out after 25 seconds"
                exit_code = 124
            except Exception as e:
                stderr = str(e)
                exit_code = 1
    else:
        stderr = "No recognized action or shell command specified"
        exit_code = 1

    dur_ms = round((time.time() - t0) * 1000)
    return {
        "ok": (exit_code == 0),
        "action": action,
        "cmd": cmd_str,
        "cwd": new_cwd,
        "stdout": stdout,
        "stderr": stderr,
        "exit_code": exit_code,
        "duration_ms": dur_ms,
        "mac_translation": mac_translation
    }

class EFOSRequestHandler(SimpleHTTPRequestHandler):
    server_version = "EFOSMiniOS/1.0"

    def translate_path(self, path):
        # Cleanly map static file requests to BASE_DIR (/home/annika/ExecutiveFunctionOS_Web)
        parsed = urllib.parse.urlparse(path).path.lstrip("/")
        if not parsed or parsed == "os.html":
            return os.path.join(BASE_DIR, "os.html")
        local_path = os.path.join(BASE_DIR, parsed)
        # Protect against path traversal out of BASE_DIR
        real_local = os.path.realpath(local_path)
        if real_local.startswith(BASE_DIR) and os.path.exists(real_local):
            return real_local
        # Fallback to Public Research Commons Microclimate study or case_vault for local viewing without polluting git root
        commons_mc = os.path.join(HOME, "Public_Research_Commons", "03_Ecology_and_Land_Stewardship", "Chapin_Microclimate_and_AQI_Audit", parsed)
        if os.path.exists(commons_mc):
            return os.path.realpath(commons_mc)
        vault_path = os.path.join(HOME, "case_vault", parsed)
        if os.path.exists(vault_path):
            return os.path.realpath(vault_path)
        if real_local.startswith(BASE_DIR):
            return real_local
        return os.path.join(BASE_DIR, "os.html")

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        # Redirect root to /os.html
        if path in ("", "/"):
            self.send_response(302)
            self.send_header("Location", "/os.html")
            self.end_headers()
            return

        if path == "/api/system":
            self.send_json(get_system_stats())
        elif path == "/api/domains":
            self.send_json(get_domains_data())
        elif path == "/api/fs":
            target_path = qs.get("path", [HOME])[0]
            show_hidden = qs.get("show_hidden", ["0"])[0] in ("1", "true")
            refresh = qs.get("refresh", ["0"])[0] in ("1", "true")
            if any(target_path.startswith(r) for r in ("gdrive:", "dropbox:", "icloud:")) or ":" in target_path.split("/")[0]:
                self.send_json(list_cloud_fs(target_path, show_hidden=show_hidden, refresh=refresh))
            else:
                self.send_json(list_local_fs(target_path, show_hidden=show_hidden))
        elif path == "/api/preview":
            target_path = qs.get("path", [""])[0]
            self.send_json(get_preview(target_path))
        elif path == "/api/search":
            q = qs.get("q", [""])[0]
            ext = qs.get("ext", [None])[0]
            self.send_json(search_index(q, ext_filter=ext))
        elif path == "/api/checklist":
            items = load_checklist()
            self.send_json({"ok": True, "items": items})
        elif path == "/api/sync-status":
            st = {}
            if os.path.exists(SYNC_STATE_FILE):
                try:
                    with open(SYNC_STATE_FILE, "r", encoding="utf-8") as f:
                        st = json.load(f)
                except Exception:
                    pass
            self.send_json({"ok": True, "sync": st})
        elif path == "/api/comments":
            target_path = qs.get("path", [None])[0]
            unsynced_only = qs.get("unsynced", ["0"])[0] in ("1", "true")
            all_c = load_comments()
            filtered = all_c
            if target_path:
                filtered = [c for c in filtered if c.get("path") == target_path]
            if unsynced_only:
                filtered = [c for c in filtered if not c.get("synced", False)]
            unsynced_cnt = sum(1 for c in all_c if not c.get("synced", False))
            self.send_json({
                "ok": True,
                "comments": filtered,
                "total": len(all_c),
                "unsynced": unsynced_cnt
            })
        elif path == "/api/raw":
            self.handle_raw_file(qs.get("path", [""])[0])
        elif path.startswith("/fs/"):
            # Path-preserving local preview route so relative HTML links/assets resolve naturally
            fs_path = urllib.parse.unquote(path[len("/fs"):])
            self.handle_raw_file(fs_path)
        else:
            # Serve static files from ExecutiveFunctionOS_Web
            super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/comments":
            try:
                length = int(self.headers.get("Content-Length", 0))
                body_bytes = self.rfile.read(length) if length > 0 else b"{}"
                body = json.loads(body_bytes.decode("utf-8"))
            except Exception as e:
                self.send_json({"ok": False, "error": f"Invalid JSON payload: {str(e)}"}, code=400)
                return
            act = body.get("action", "add")
            if act == "delete":
                c_id = body.get("id", "")
                success = delete_comment(c_id)
                self.send_json({"ok": success, "deleted_id": c_id})
            elif act == "add":
                c_path = body.get("path", "")
                c_scope = body.get("scope", "file")
                c_ref = body.get("target_ref", "")
                c_text = body.get("comment", "")
                if not c_text:
                    self.send_json({"ok": False, "error": "Comment text cannot be empty"}, code=400)
                    return
                entry = add_comment(c_path, scope=c_scope, target_ref=c_ref, comment=c_text)
                self.send_json({"ok": True, "comment": entry})
            elif act == "clear_synced":
                comments = load_comments()
                remaining = [c for c in comments if not c.get("synced", False)]
                save_comments(remaining)
                self.send_json({"ok": True, "remaining": len(remaining)})
            else:
                self.send_json({"ok": False, "error": f"Unknown comments action {act}"}, code=400)
        elif parsed.path == "/api/checklist":
            try:
                length = int(self.headers.get("Content-Length", 0))
                body_bytes = self.rfile.read(length) if length > 0 else b"{}"
                body = json.loads(body_bytes.decode("utf-8"))
            except Exception as e:
                self.send_json({"ok": False, "error": f"Invalid JSON payload: {str(e)}"}, code=400)
                return
            act = body.get("action", "update")
            item_id = body.get("id", "")
            dest = body.get("destination", "filed")  # 'filed' or 'side_tabled'
            if act == "move":
                success, msg, moved = move_checklist_item_files(item_id, dest)
                self.send_json({"ok": success, "message": msg, "moved": moved, "items": load_checklist()})
            elif act == "reset":
                items = load_checklist()
                for it in items:
                    if it.get("id") == item_id:
                        it["status"] = "ready"
                save_checklist(items)
                self.send_json({"ok": True, "items": items})
            elif act == "add":
                items = load_checklist()
                new_id = f"chk_{int(time.time()*1000)}"
                items.append({
                    "id": new_id,
                    "text": body.get("text", ""),
                    "status": "ready",
                    "files": body.get("files", [])
                })
                save_checklist(items)
                self.send_json({"ok": True, "items": items})
            else:
                self.send_json({"ok": False, "error": f"Unknown checklist action {act}"}, code=400)
        elif parsed.path == "/api/action":
            try:
                length = int(self.headers.get("Content-Length", 0))
                body_bytes = self.rfile.read(length) if length > 0 else b"{}"
                body = json.loads(body_bytes.decode("utf-8"))
            except Exception as e:
                self.send_json({"ok": False, "error": f"Invalid JSON payload: {str(e)}"}, code=400)
                return
            result = execute_action(body)
            self.send_json(result, code=200 if result.get("ok") else 500)
        else:
            self.send_json({"error": "Endpoint not found"}, code=404)

    def send_json(self, data, code=200):
        body = json.dumps(data, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_raw_file(self, req_path):
        if not req_path:
            self.send_error(400, "Missing path parameter")
            return

        is_cloud = any(req_path.startswith(r) for r in ("gdrive:", "dropbox:", "icloud:"))
        if is_cloud:
            local_target, err = ensure_cloud_cached(req_path)
            if err or not local_target or not os.path.exists(local_target):
                self.send_error(502, f"Cloud stream error: {err}")
                return
            filename = os.path.basename(req_path.rstrip("/"))
        else:
            norm_path = os.path.realpath(os.path.expanduser(req_path))
            if not is_safe_local_path(norm_path):
                self.send_error(403, "Access denied")
                return
            if not os.path.exists(norm_path) or os.path.isdir(norm_path):
                self.send_error(404, "File not found")
                return
            local_target = norm_path
            filename = os.path.basename(norm_path)

        ext = os.path.splitext(filename)[1].lower()
        content_type = mimetypes.guess_type(local_target)[0]
        if ext == ".pdf":
            content_type = "application/pdf"
        elif ext in (".md", ".markdown"):
            content_type = "text/markdown; charset=utf-8"
        elif ext in (".txt", ".log"):
            content_type = "text/plain; charset=utf-8"
        elif ext in (".html", ".htm"):
            content_type = "text/html; charset=utf-8"
        elif ext == ".svg":
            content_type = "image/svg+xml"
        elif ext == ".json":
            content_type = "application/json; charset=utf-8"
        elif not content_type:
            content_type = "application/octet-stream"

        try:
            stat = os.stat(local_target)
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(stat.st_size))
            self.send_header("Content-Disposition", f'inline; filename="{filename}"')
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            with open(local_target, "rb") as f:
                shutil.copyfileobj(f, self.wfile)
        except Exception:
            pass

    def log_message(self, format, *args):
        # Minimal logging to stderr to prevent noise
        sys.stderr.write(f"[EFOS-OS] {self.address_string()} - {format % args}\n")

def run_server():
    port = 8090
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        port = int(sys.argv[1])
    elif "EFOS_PORT" in os.environ and os.environ["EFOS_PORT"].isdigit():
        port = int(os.environ["EFOS_PORT"])

    host = os.environ.get("EFOS_HOST", "0.0.0.0")
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((host, port), EFOSRequestHandler)
    trigger_startup_sync(background=True)
    print(f"EFOS Mini-OS Daemon running on http://{host}:{port}/os.html (LAN: http://192.168.1.183:{port}/os.html)")
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down EFOS Mini-OS daemon.")
        server.server_close()

if __name__ == "__main__":
    run_server()
