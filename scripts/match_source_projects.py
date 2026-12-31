#!/usr/bin/env python3
"""
Source Project Matcher & Edge Uniformity Analyzer for Art Launch Studio (16:9 Widescreen Studio).

Scans `HQ_SOURCES/` for editable project files (.aep, .psd, .psb, .fla, .c4d, .ai, .blend)
and native 1920x1080 backup renders (`HQ_SOURCES/_backup_renders_1920x1080/`), parses
binary `.aep` references to link associated `.psd`/`.ai`/media assets, matches them
across all 365 days in `data/unified_1080_manifest.json`, and computes fast per-clip
left/right edge uniformity hints (`solid` / `smear` / `mirror`) from `media_1080/`.

Outputs:
    data/source_projects_index.json

Zero third-party Python dependencies (stdlib + ffprobe + ffmpeg).
"""

from __future__ import annotations

import json
import math
import re
import subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent
HQ_ROOT = WORKSPACE / "HQ_SOURCES"
MEDIA_1080_DIR = WORKSPACE / "media_1080"
BACKUP_1920_DIR = HQ_ROOT / "_backup_renders_1920x1080"
DATA_DIR = WORKSPACE / "data"
UNIFIED_MANIFEST_PATH = DATA_DIR / "unified_1080_manifest.json"
SHUFFLE_MAPPING_PATH = DATA_DIR / "shuffle_mapping.json"
PRE_UNIFY_OVERRIDES_PATH = DATA_DIR / "hq_overrides_pre_unify.json"
CATALOG_PATH = DATA_DIR / "catalog.json"
COLOR_STATS_CACHE = WORKSPACE / ".cache" / "media_color_stats.json"
OUT_INDEX_PATH = DATA_DIR / "source_projects_index.json"

PROJECT_EXTS = {".aep", ".psd", ".psb", ".fla", ".c4d", ".ai", ".blend"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".gif"}

MONTH_DIR_TO_NUM = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}

MONTH_NUM_TO_HQ_DIR = {
    3: "01_march",
    4: "02_april",
    5: "03_may",
    6: "04_june",
    7: "05_july",
    8: "06_august",
    9: "07_september",
    10: "08_october",
    11: "09_november",
    12: "10_december",
    1: "11_january",
    2: "12_february",
}

STOP_TOKENS = {
    "myartproject", "animation", "animation2d", "2danimation", "framebyframe",
    "loop", "art", "characteranimation", "motiondesign", "motion", "design",
    "adobephotoshop", "photoshop", "aftereffects", "adobe", "ame", "mp4",
    "mov", "gif", "video", "day", "daily", "challenge", "some", "stuff",
    "from", "the", "and", "for", "with", "this", "that", "here", "one",
    "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december", "january", "february",
    "2017", "2018", "2027", "sec", "3sec", "12fps", "handdrawn", "illustration",
    "cartoon", "animator", "anim", "my", "new", "old", "project", "recent",
    "work", "working", "comp", "final", "finl", "master", "draft", "tmp",
    "temp", "test", "luma", "pre", "postfx", "converted", "copy", "ver", "v1", "v2",
    "psd", "aep", "fla", "c4d", "ai", "frame", "frames", "made", "just", "like",
    "today", "yesterday", "again", "little", "first", "time", "about", "what",
    "when", "your", "you", "have", "been", "very", "more", "some", "all",
    "out", "into", "over", "after", "back", "still", "will", "not", "but", "was",
    "are", "its", "his", "her", "their", "our", "who", "how", "why", "can",
    "march", "apr", "aug", "sep", "oct", "nov", "dec", "jan", "feb",
    "sfx", "simple", "pack", "imported", "files", "backup", "renders",
}

AEP_REF_RE = re.compile(
    rb"[A-Za-z0-9_\- .()]{2,80}\.(?:psd|psb|ai|mov|mp4|m4v|fla|c4d)",
    re.I,
)

CONF_RANK = {"exact": 3, "high": 2, "medium": 1}


def load_json_safe(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def parse_folder_month_num(rel_path: str) -> int | None:
    parts = Path(rel_path).parts
    if not parts:
        return None
    top = parts[0].lower()
    for name, num in MONTH_DIR_TO_NUM.items():
        if name in top:
            return num
    return None


def parse_date_from_path(rel_path: str, folder_month: int | None) -> str | None:
    s = rel_path.replace("\\", "/")
    m = re.search(r"(201[789])[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?!\d)", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"

    m2 = re.search(r"(?<!\d)(0?[1-9]|[12]\d|3[01])[-_.](0?[1-9]|1[0-2])[-_.](201[789]|1[789])(?!\d)", s)
    if m2:
        yr = m2.group(3)
        if len(yr) == 2:
            yr = "20" + yr
        try:
            date(int(yr), int(m2.group(2)), int(m2.group(1)))
            return f"{yr}-{int(m2.group(2)):02d}-{int(m2.group(1)):02d}"
        except ValueError:
            pass

    # DD_YYYY? No, handle YYYY_DD_MM weird cases like 2018_26_01_corn
    m_ydm = re.search(r"(201[789])[-_.](1[3-9]|2\d|3[01])[-_.](0[1-9]|1[0-2])(?!\d)", s)
    if m_ydm:
        try:
            date(int(m_ydm.group(1)), int(m_ydm.group(3)), int(m_ydm.group(2)))
            return f"{m_ydm.group(1)}-{m_ydm.group(3)}-{m_ydm.group(2)}"
        except ValueError:
            pass

    m2b = re.search(r"(?<!\d)(0[1-9]|[12]\d|3[01])(0[1-9]|1[0-2])(1[78])(?!\d)", s)
    if m2b:
        yr = "20" + m2b.group(3)
        try:
            date(int(yr), int(m2b.group(2)), int(m2b.group(1)))
            return f"{yr}-{m2b.group(2)}-{m2b.group(1)}"
        except ValueError:
            pass

    parts = Path(s).parts
    sub = "/".join(parts[1:]) if len(parts) > 1 else s
    month_pat = "|".join(sorted(MONTH_DIR_TO_NUM.keys(), key=len, reverse=True))
    m3 = re.search(rf"(?<!\d)([0-3]?\d)[-_.\s]*({month_pat})(?![a-z])", sub, re.I)
    m4 = re.search(rf"(?<![a-z])({month_pat})[-_.\s]*([0-3]?\d)(?!\d)", sub, re.I)
    day_v = mon_v = None
    if m3:
        day_v = int(m3.group(1))
        mon_v = MONTH_DIR_TO_NUM[m3.group(2).lower()]
    elif m4:
        mon_v = MONTH_DIR_TO_NUM[m4.group(1).lower()]
        day_v = int(m4.group(2))
    if day_v and mon_v and 1 <= day_v <= 31:
        if mon_v in (1, 2):
            yr = 2018
        elif mon_v == 3:
            yr = 2017 if day_v >= 28 else 2018
        else:
            yr = 2017
        try:
            date(yr, mon_v, day_v)
            return f"{yr}-{mon_v:02d}-{day_v:02d}"
        except ValueError:
            pass

    if folder_month:
        stem = Path(s).stem
        # Leading day number like "17_AME" or "14_fox" or "fox14"
        m5 = re.match(r"^([0-3]?\d)(?:[_\-\s]|$)", stem)
        if not m5:
            m5 = re.search(r"([0-3]?\d)$", stem)
        if m5:
            dv = int(m5.group(1))
            if 1 <= dv <= 31:
                yr = 2018 if folder_month in (1, 2) or (folder_month == 3 and dv <= 27) else 2017
                try:
                    date(yr, folder_month, dv)
                    return f"{yr}-{folder_month:02d}-{dv:02d}"
                except ValueError:
                    pass
    return None


def norm_stem(name: str) -> str:
    """Normalize filename/stem for fuzzy comparison."""
    s = Path(name).stem.lower()
    s = re.sub(r"\(\s*converted\s*\)", "", s)
    s = re.sub(r"201[789][-_.]?\d{2}[-_.]?\d{2}", "", s)
    s = re.sub(r"\d{6}", "", s)
    s = re.sub(r"_ame$", "", s)
    s = re.sub(r"[_.\-\s]+(?:finl|final|master|loop|v\d+|\d+|copy|new|perc|comp)$", "", s)
    s = re.sub(r"^[_\-\s\d]+", "", s)
    s = re.sub(r"[^a-z0-9]+", "", s)
    return s


def tokenize_text(s: str) -> set[str]:
    if not s:
        return set()
    # Split camelCase before lowercasing
    s2 = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    s2 = s2.lower()
    # Also split out month words attached to digits like 28aprlaskary
    raw_tokens = re.findall(r"[a-z]{3,}", s2)
    out = set()
    for t in raw_tokens:
        if t in STOP_TOKENS or t in MONTH_DIR_TO_NUM:
            continue
        out.add(t)
    return out


def stem_similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if len(a) >= 4 and len(b) >= 4 and (a in b or b in a):
        return min(len(a), len(b)) / max(len(a), len(b)) * 0.92 + 0.08
    # Character bigram Dice coefficient
    if len(a) < 2 or len(b) < 2:
        return 0.0
    ba = {a[i:i + 2] for i in range(len(a) - 1)}
    bb = {b[i:i + 2] for i in range(len(b) - 1)}
    inter = len(ba & bb)
    if inter == 0:
        return 0.0
    return 2.0 * inter / (len(ba) + len(bb))


def parse_aep_refs(aep_path: Path) -> tuple[set[str], set[str]]:
    """Extract lowercase referenced basenames and normalized stems from binary .aep."""
    basenames: set[str] = set()
    stems: set[str] = set()
    try:
        raw = aep_path.read_bytes()
    except Exception:
        return basenames, stems
    for m in AEP_REF_RE.findall(raw):
        try:
            txt = m.decode("latin-1", "ignore").strip()
        except Exception:
            continue
        # Trim leading junk path separators or spaces
        txt = txt.split("/")[-1].split("\\")[-1].strip(" .")
        if len(txt) < 5:
            continue
        low = txt.lower()
        basenames.add(low)
        ns = norm_stem(low)
        if len(ns) >= 3:
            stems.add(ns)
    return basenames, stems


def probe_video_dims(path: Path) -> tuple[int | None, int | None, float | None]:
    cmd = [
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height:format=duration",
        "-of", "json", str(path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        return None, None, None
    try:
        data = json.loads(r.stdout)
        streams = data.get("streams") or []
        w = streams[0].get("width") if streams else None
        h = streams[0].get("height") if streams else None
        dur_raw = (data.get("format") or {}).get("duration")
        dur = float(dur_raw) if dur_raw else None
        return (int(w) if w else None), (int(h) if h else None), dur
    except Exception:
        return None, None, None


def compute_edge_hint(args: tuple[str, Path, float]) -> tuple[str, dict]:
    """
    Analyze left/right vertical edge strips on a mid-frame (64x64 rgb24)
    to suggest the best 16:9 extension style: solid, smear, or mirror.
    """
    iid, path, dur = args
    default = {
        "left_hex": "#111216",
        "right_hex": "#111216",
        "left_std": 0.0,
        "right_std": 0.0,
        "suggested_extend": "smear",
    }
    if not path.exists():
        return iid, default

    size = 64
    expected = size * size * 3
    seek_t = max(0.05, min(max(0.05, dur - 0.05), dur * 0.45)) if dur > 0.2 else 0.0
    r = subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-ss", f"{seek_t:.3f}",
            "-i", str(path),
            "-frames:v", "1",
            "-vf", f"scale={size}:{size}:flags=area",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ],
        capture_output=True,
    )
    buf = r.stdout
    if r.returncode != 0 or len(buf) != expected:
        return iid, default

    def strip_stats(xs: tuple[int, ...]) -> tuple[str, float]:
        rs: list[int] = []
        gs: list[int] = []
        bs: list[int] = []
        for y in range(size):
            row_off = y * size * 3
            for x in xs:
                i = row_off + x * 3
                rs.append(buf[i])
                gs.append(buf[i + 1])
                bs.append(buf[i + 2])
        n = len(rs)
        mr = sum(rs) / n
        mg = sum(gs) / n
        mb = sum(bs) / n
        vr = sum((v - mr) ** 2 for v in rs) / n
        vg = sum((v - mg) ** 2 for v in gs) / n
        vb = sum((v - mb) ** 2 for v in bs) / n
        std = math.sqrt((vr + vg + vb) / 3.0)
        hx = f"#{int(round(mr)):02X}{int(round(mg)):02X}{int(round(mb)):02X}"
        return hx, round(std, 2)

    left_hex, left_std = strip_stats((2, 3, 4))
    right_hex, right_std = strip_stats((59, 60, 61))
    max_std = max(left_std, right_std)
    if max_std < 12.0:
        suggested = "solid"
    elif max_std < 42.0:
        suggested = "smear"
    else:
        suggested = "mirror"

    return iid, {
        "left_hex": left_hex,
        "right_hex": right_hex,
        "left_std": left_std,
        "right_std": right_std,
        "suggested_extend": suggested,
    }


def load_color_band_map() -> dict[str, str]:
    """Optional mapping from orig_filename/filename -> rainbow band name for UI filtering."""
    raw = load_json_safe(COLOR_STATS_CACHE, {})
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for fname, st in raw.items():
        if not isinstance(st, dict):
            continue
        mean_s = float(st.get("mean_s", 0.0))
        colorful = float(st.get("colorful_ratio", 0.0))
        if mean_s < 0.14 or colorful < 0.18:
            out[fname] = "Neutral/B&W"
            continue
        h = float(st.get("hue_deg", 0.0)) % 360.0
        if h >= 340.0 or h < 16.0:
            band = "Red"
        elif h < 42.0:
            band = "Orange"
        elif h < 74.0:
            band = "Yellow"
        elif h < 156.0:
            band = "Green"
        elif h < 202.0:
            band = "Cyan/Teal"
        elif h < 252.0:
            band = "Blue"
        else:
            band = "Purple/Pink"
        out[fname] = band
    return out


def confidence_from_score(score: int) -> str:
    if score >= 85:
        return "exact"
    if score >= 55:
        return "high"
    return "medium"


def build_source_projects_index(write_file: bool = True) -> dict:
    # 1. Scan clean editable project files in HQ_SOURCES/
    projects: list[dict] = []
    by_rel: dict[str, dict] = {}
    by_basename: dict[str, list[dict]] = defaultdict(list)
    by_month_dir: dict[str, list[dict]] = defaultdict(list)
    aep_refs_map: dict[str, tuple[set[str], set[str]]] = {}

    if HQ_ROOT.is_dir():
        for p in sorted(HQ_ROOT.rglob("*")):
            if not p.is_file() or p.name.startswith("."):
                continue
            ext = p.suffix.lower()
            if ext not in PROJECT_EXTS:
                continue
            rel_hq = p.relative_to(HQ_ROOT)
            rel_hq_str = str(rel_hq)
            low_str = rel_hq_str.lower()
            if "auto-save" in low_str or "_ame/" in low_str or p.name.lower().startswith("tmpaetoame"):
                continue

            st = p.stat()
            top_dir = rel_hq.parts[0] if len(rel_hq.parts) > 1 else ""
            folder_month = parse_folder_month_num(rel_hq_str)
            parsed_date = parse_date_from_path(rel_hq_str, folder_month)
            try:
                mtime_date = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).date().isoformat()
            except Exception:
                mtime_date = None

            rec = {
                "path": str(p.resolve()),
                "rel_path": f"HQ_SOURCES/{rel_hq_str}",
                "rel_hq": rel_hq_str,
                "parent_dir": f"HQ_SOURCES/{rel_hq.parent}" if str(rel_hq.parent) != "." else "HQ_SOURCES",
                "name": p.name,
                "stem_norm": norm_stem(p.name),
                "ext": ext,
                "top_dir": top_dir,
                "folder_month": folder_month,
                "date": parsed_date,
                "mtime_date": mtime_date,
                "tokens": sorted(tokenize_text(p.stem + " " + rel_hq.parent.name)),
                "size_mb": round(st.st_size / (1024 * 1024), 2),
            }
            projects.append(rec)
            by_rel[rec["rel_path"]] = rec
            by_basename[p.name.lower()].append(rec)
            if top_dir:
                by_month_dir[top_dir].append(rec)
            if ext == ".aep":
                aep_refs_map[rec["rel_path"]] = parse_aep_refs(p)

    # 2. Scan native 1920x1080 backup renders
    backup_1920: list[dict] = []
    if BACKUP_1920_DIR.is_dir():
        for p in sorted(BACKUP_1920_DIR.rglob("*")):
            if not p.is_file() or p.name.startswith("."):
                continue
            if p.suffix.lower() not in VIDEO_EXTS:
                continue
            w, h, dur = probe_video_dims(p)
            if not (w and h and w > h):
                continue
            rel_hq_str = str(p.relative_to(HQ_ROOT))
            st = p.stat()
            parsed_date = parse_date_from_path(rel_hq_str, None)
            backup_1920.append({
                "path": str(p.resolve()),
                "rel_path": f"HQ_SOURCES/{rel_hq_str}",
                "name": p.name,
                "stem_low": p.stem.lower(),
                "stem_norm": norm_stem(p.name),
                "date": parsed_date,
                "tokens": sorted(tokenize_text(p.stem + " " + p.parent.name)),
                "width": w,
                "height": h,
                "duration": round(dur, 2) if dur else None,
                "size_mb": round(st.st_size / (1024 * 1024), 2),
            })

    # 3. Load manifests
    unified = load_json_safe(UNIFIED_MANIFEST_PATH, {}).get("items", [])
    shuffle_map = {
        r["new_id"]: r
        for r in load_json_safe(SHUFFLE_MAPPING_PATH, {}).get("items", [])
        if r.get("new_id")
    }
    pre_unify = load_json_safe(PRE_UNIFY_OVERRIDES_PATH, {}).get("overrides", {})
    catalog_map = {
        r["id"]: r
        for r in load_json_safe(CATALOG_PATH, {}).get("items", [])
        if r.get("id")
    }
    color_bands = load_color_band_map()

    # 4. Pre-compute edge hints in parallel for all 365 media_1080 files
    edge_jobs: list[tuple[str, Path, float]] = []
    for row in unified:
        iid = row["id"]
        raw_rel = row.get("dst_rel") or ""
        raw_p = WORKSPACE / raw_rel
        dur = float((row.get("meta") or {}).get("duration") or 3.0)
        edge_jobs.append((iid, raw_p, dur))

    edge_hints: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for iid, hint in ex.map(compute_edge_hint, edge_jobs):
            edge_hints[iid] = hint

    # 5. Match every day to project files & native 1920x1080 backup
    items_out: dict[str, dict] = {}
    stats = {
        "total_days": len(unified),
        "scanned_project_files": len(projects),
        "scanned_backup_1920": len(backup_1920),
        "days_with_any_project": 0,
        "days_with_aep": 0,
        "days_with_psd": 0,
        "days_with_fla": 0,
        "days_with_c4d": 0,
        "days_with_native_16x9": 0,
        "edge_hint_counts": defaultdict(int),
    }

    for row in unified:
        iid = row["id"]
        sh = shuffle_map.get(iid, {})
        cat = catalog_map.get(iid, {})
        orig_day_id = row.get("orig_day_id") or sh.get("orig_day_id") or ""
        orig_date_str = row.get("orig_date") or sh.get("orig_date") or ""
        orig_source_rel = str(row.get("orig_source_path") or "")

        # Also check pre_unify override if orig_source_path is an upscale/IG dump
        pre_ov = pre_unify.get(orig_day_id, {}) if orig_day_id else {}
        pre_rel_hq = str(pre_ov.get("rel_path") or "")

        candidate_source_rels = [orig_source_rel]
        if pre_rel_hq and f"HQ_SOURCES/{pre_rel_hq}" not in candidate_source_rels:
            candidate_source_rels.append(f"HQ_SOURCES/{pre_rel_hq}")

        orig_date_obj: date | None = None
        orig_month_num: int | None = None
        if orig_date_str:
            try:
                orig_date_obj = date.fromisoformat(orig_date_str[:10])
                orig_month_num = orig_date_obj.month
            except ValueError:
                pass

        # Collect source directory/stem/AME signals
        src_stems_norm: set[str] = set()
        src_basenames_low: set[str] = set()
        src_dirs: set[str] = set()
        ame_project_stems: list[tuple[str, str]] = []  # (parent_dir_rel, proj_stem_low)
        src_tokens: set[str] = set()
        target_top_dirs: set[str] = set()

        for srel in candidate_source_rels:
            if not srel:
                continue
            sp = Path(srel)
            bn = sp.name.lower()
            src_basenames_low.add(bn)
            ns = norm_stem(sp.name)
            if len(ns) >= 2:
                src_stems_norm.add(ns)
            src_tokens |= tokenize_text(sp.stem + " " + sp.parent.name)

            if srel.startswith("HQ_SOURCES/") and len(sp.parts) >= 2:
                td = sp.parts[1]
                if td in by_month_dir:
                    target_top_dirs.add(td)
                src_dirs.add(str(sp.parent))

                # Signal 1: check any ancestor folder ending with _AME
                parts = list(sp.parts)
                for idx_p in range(1, len(parts) - 1):
                    part = parts[idx_p]
                    if part.lower().endswith("_ame"):
                        p_dir = "/".join(parts[:idx_p])
                        p_stem = part[:-4].lower().strip()
                        if p_stem:
                            ame_project_stems.append((p_dir, p_stem))
                            ame_norm = norm_stem(p_stem)
                            if len(ame_norm) >= 2:
                                src_stems_norm.add(ame_norm)
                            src_tokens |= tokenize_text(p_stem)

        # Infer month HQ dir from orig_date as well
        if orig_month_num and orig_month_num in MONTH_NUM_TO_HQ_DIR:
            target_top_dirs.add(MONTH_NUM_TO_HQ_DIR[orig_month_num])
        # Adjacent month dirs for late/early boundary days (e.g. posted 1st of next month)
        search_top_dirs = set(target_top_dirs)
        if orig_date_obj:
            if orig_date_obj.day <= 3:
                prev_m = 12 if orig_date_obj.month == 1 else orig_date_obj.month - 1
                if prev_m in MONTH_NUM_TO_HQ_DIR:
                    search_top_dirs.add(MONTH_NUM_TO_HQ_DIR[prev_m])
            elif orig_date_obj.day >= 28:
                next_m = 1 if orig_date_obj.month == 12 else orig_date_obj.month + 1
                if next_m in MONTH_NUM_TO_HQ_DIR:
                    search_top_dirs.add(MONTH_NUM_TO_HQ_DIR[next_m])

        caption_text = " ".join([
            str(sh.get("orig_caption") or cat.get("orig_caption") or ""),
            str(sh.get("caption_en") or cat.get("caption_en") or ""),
            " ".join(cat.get("hashtags") or []),
        ])
        cap_tokens = tokenize_text(caption_text)
        all_tokens = src_tokens | cap_tokens

        # Score candidate projects
        matched_map: dict[str, tuple[int, list[str], dict]] = {}

        def bump(rec: dict, pts: int, reason: str):
            rp = rec["rel_path"]
            prev = matched_map.get(rp)
            if prev is None:
                matched_map[rp] = (pts, [reason], rec)
            else:
                old_pts, reasons, _ = prev
                if reason not in reasons:
                    reasons.append(reason)
                matched_map[rp] = (old_pts + pts, reasons, rec)

        candidate_projects = []
        if search_top_dirs:
            for td in search_top_dirs:
                candidate_projects.extend(by_month_dir.get(td, []))
        else:
            candidate_projects = projects

        # Also ensure anything sharing an _AME folder or exact same parent dir is scanned
        seen_cand = {p["rel_path"] for p in candidate_projects}
        for p in projects:
            if p["rel_path"] not in seen_cand and p["parent_dir"] in src_dirs:
                candidate_projects.append(p)
                seen_cand.add(p["rel_path"])

        for rec in candidate_projects:
            p_stem_low = Path(rec["name"]).stem.lower()
            p_norm = rec["stem_norm"]
            p_dir = rec["parent_dir"]
            same_month = rec["top_dir"] in target_top_dirs if target_top_dirs else False
            score = 0
            reasons: list[str] = []

            # Signal 1: _AME parent folder match (+100)
            for ame_dir, ame_stem in ame_project_stems:
                if p_dir == ame_dir:
                    if p_stem_low == ame_stem or (
                        norm_stem(ame_stem) and p_norm == norm_stem(ame_stem)
                    ):
                        score += 100
                        reasons.append("папка _AME")
                        break
                    sim_a = stem_similarity(p_norm, norm_stem(ame_stem))
                    if sim_a >= 0.72:
                        score += 80
                        reasons.append("похожее имя в _AME")
                        break

            # Signal 2: same folder + normalized stem match (+60..95)
            best_sim = max((stem_similarity(p_norm, s) for s in src_stems_norm), default=0.0)
            if p_dir in src_dirs and best_sim >= 0.62:
                pts = int(round(60 + 35 * (best_sim - 0.62) / 0.38))
                score += pts
                reasons.append("имя в той же папке")
            elif same_month and best_sim >= 0.85 and len(p_norm) >= 4:
                score += 65
                reasons.append("совпадение имени")
            elif same_month and best_sim >= 0.72 and len(p_norm) >= 5:
                score += 38
                reasons.append("похожее имя")

            # Signal 3: .aep binary references orig_source_path filename/stem (+75)
            if rec["ext"] == ".aep":
                ref_bns, ref_stems = aep_refs_map.get(rec["rel_path"], (set(), set()))
                if src_basenames_low & ref_bns:
                    score += 85
                    reasons.append("ссылка в .aep на рендер")
                elif any(len(s) >= 4 and s in ref_stems for s in src_stems_norm):
                    score += 75
                    reasons.append("ссылка в .aep")

            # Signal 4: orig_date match in filename or filesystem mtime (+35..55)
            if orig_date_obj and same_month:
                if rec["date"] == orig_date_str[:10]:
                    score += 55
                    reasons.append("дата в имени")
                elif rec["date"]:
                    try:
                        diff_d = abs((date.fromisoformat(rec["date"]) - orig_date_obj).days)
                        if diff_d == 1:
                            score += 22
                            reasons.append("дата ±1 день")
                    except ValueError:
                        pass
                if rec["mtime_date"] and not rec["date"]:
                    try:
                        diff_m = abs((date.fromisoformat(rec["mtime_date"]) - orig_date_obj).days)
                        if diff_m == 0:
                            score += 38
                            reasons.append("дата изменения")
                        elif diff_m <= 2:
                            score += 20
                            reasons.append("дата изменения ±2д")
                    except ValueError:
                        pass

            # Signal 5: caption/hashtag/source token overlap (+15..40)
            if same_month and all_tokens:
                p_tokens = set(rec["tokens"])
                shared = all_tokens & p_tokens
                shared_cap = cap_tokens & p_tokens
                if shared:
                    pts_tok = min(40, len(shared) * 15 + (10 if shared_cap else 0))
                    score += pts_tok
                    reasons.append(f"совпадение слов: {', '.join(sorted(shared)[:2])}")

            if score >= 45:
                for rs in reasons:
                    bump(rec, 0, rs)
                # Set exact accumulated score once
                old_pts, old_rs, _ = matched_map[rec["rel_path"]]
                matched_map[rec["rel_path"]] = (old_pts + score, old_rs, rec)

        # Propagate linked .psd/.ai/.fla/.c4d referenced inside matched high-confidence .aep files
        top_aeps = [
            rec for pts, _, rec in matched_map.values()
            if rec["ext"] == ".aep" and pts >= 65
        ]
        for aep_rec in top_aeps:
            ref_bns, _ = aep_refs_map.get(aep_rec["rel_path"], (set(), set()))
            for bn in ref_bns:
                if not bn.endswith((".psd", ".psb", ".ai", ".fla", ".c4d")):
                    continue
                for linked_rec in by_basename.get(bn, []):
                    if linked_rec["top_dir"] == aep_rec["top_dir"] or linked_rec["parent_dir"] == aep_rec["parent_dir"]:
                        if linked_rec["rel_path"] not in matched_map:
                            bump(linked_rec, 65, "ссылка из .aep")

        # Keep top deduplicated matches (up to 6 per day)
        ext_priority = {".aep": 0, ".psd": 1, ".psb": 1, ".fla": 2, ".c4d": 3, ".ai": 4, ".blend": 5}
        ranked = sorted(
            matched_map.values(),
            key=lambda t: (-t[0], ext_priority.get(t[2]["ext"], 9), t[2]["name"].lower()),
        )
        # Filter noisy lower-tier matches if we already have an exact match
        best_score = ranked[0][0] if ranked else 0
        kept_projects = []
        for pts, reasons, rec in ranked:
            if best_score >= 95 and pts < 58 and "ссылка из .aep" not in reasons:
                continue
            kept_projects.append({
                "rel_path": rec["rel_path"],
                "name": rec["name"],
                "ext": rec["ext"],
                "size_mb": rec["size_mb"],
                "score": pts,
                "confidence": confidence_from_score(pts),
                "reason": ", ".join(reasons[:3]),
            })
            if len(kept_projects) >= 6:
                break

        # 6. Match native 1920x1080 backup render if available
        best_bkp = None
        best_bkp_score = 0
        for bkp in backup_1920:
            bs = 0
            b_reasons: list[str] = []
            if any(Path(s).stem.lower() == bkp["stem_low"] for s in src_basenames_low):
                bs += 100
                b_reasons.append("точное имя")
            else:
                sim_b = max((stem_similarity(bkp["stem_norm"], s) for s in src_stems_norm), default=0.0)
                if sim_b >= 0.78 and len(bkp["stem_norm"]) >= 4:
                    bs += int(round(60 + 30 * (sim_b - 0.78) / 0.22))
                    b_reasons.append("похожее имя")
            if orig_date_str and bkp["date"] == orig_date_str[:10]:
                bs += 45
                b_reasons.append("дата")
            shared_b = all_tokens & set(bkp["tokens"])
            if shared_b and bs >= 40:
                bs += min(25, len(shared_b) * 12)
            if bs >= 75 and bs > best_bkp_score:
                best_bkp_score = bs
                best_bkp = {
                    "rel_path": bkp["rel_path"],
                    "name": bkp["name"],
                    "width": bkp["width"],
                    "height": bkp["height"],
                    "duration": bkp["duration"],
                    "size_mb": bkp["size_mb"],
                    "score": bs,
                    "reason": ", ".join(b_reasons),
                }

        hint = edge_hints.get(iid, {})
        stats["edge_hint_counts"][hint.get("suggested_extend", "smear")] += 1
        if kept_projects:
            stats["days_with_any_project"] += 1
            exts_here = {x["ext"] for x in kept_projects}
            if ".aep" in exts_here:
                stats["days_with_aep"] += 1
            if ".psd" in exts_here or ".psb" in exts_here:
                stats["days_with_psd"] += 1
            if ".fla" in exts_here:
                stats["days_with_fla"] += 1
            if ".c4d" in exts_here:
                stats["days_with_c4d"] += 1
        if best_bkp:
            stats["days_with_native_16x9"] += 1

        orig_fn = sh.get("orig_filename") or ""
        band = color_bands.get(row.get("filename", "")) or color_bands.get(orig_fn) or ""

        items_out[iid] = {
            "projects": kept_projects,
            "native_16x9": best_bkp,
            "edge_hint": hint,
            "color_band": band,
        }

    stats["edge_hint_counts"] = dict(stats["edge_hint_counts"])
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "stats": stats,
        "items": items_out,
    }
    if write_file:
        OUT_INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = OUT_INDEX_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(OUT_INDEX_PATH)
    return payload


def main() -> None:
    payload = build_source_projects_index(write_file=True)
    st = payload["stats"]
    print(f"Wrote {OUT_INDEX_PATH}")
    print(f"  Total days               : {st['total_days']}")
    print(f"  Clean project files scan : {st['scanned_project_files']}")
    print(f"  Native 1920x1080 backups : {st['scanned_backup_1920']}")
    print(f"  Days with ANY project    : {st['days_with_any_project']} / {st['total_days']}")
    print(f"  Days with .aep           : {st['days_with_aep']}")
    print(f"  Days with .psd/.psb      : {st['days_with_psd']}")
    print(f"  Days with .fla           : {st['days_with_fla']}")
    print(f"  Days with .c4d           : {st['days_with_c4d']}")
    print(f"  Days with native 16:9    : {st['days_with_native_16x9']}")
    print(f"  Edge hints               : {st['edge_hint_counts']}")

    print("\nSample 8 matches:")
    shown = 0
    for iid, info in payload["items"].items():
        if info["projects"] or info["native_16x9"]:
            ps = [f"{p['name']} ({p['score']}, {p['reason']})" for p in info["projects"][:2]]
            nk = f" | 16:9={info['native_16x9']['name']}" if info["native_16x9"] else ""
            eh = info["edge_hint"].get("suggested_extend")
            print(f"  {iid}: {', '.join(ps)}{nk} [edge={eh}]")
            shown += 1
            if shown >= 8:
                break


if __name__ == "__main__":
    main()
