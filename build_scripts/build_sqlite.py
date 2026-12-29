#!/usr/bin/env python3
"""Build the client-side SQLite catalog database (site/data/catalog.sqlite[.gz]) for the Public Domain Score Collection.

Combines:
  - Book and converted song metadata.json from all configured split datasets (1929, 1930, ...)
  - Synthesized audio metadata (duration_s, tempo_bpm, mode, instruments) from OMR run logs
  - On-disk asset verification (.mp3, .mid, .musicxml, .lrc sizes)
  - Wikidata portraits, descriptions, dates, and Wikipedia links from site/data/wikidata_cache.json
"""

from __future__ import annotations

import gzip
import json
import re
import shutil
import sqlite3
import subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class DatasetConfig:
    collection_year: int
    split_root: Path
    manifests_dir: Path
    excluded_file: Path | None = None


DATASETS: list[DatasetConfig] = [
    DatasetConfig(
        collection_year=1930,
        split_root=Path.home() / "Data" / "1930-scores-split",
        manifests_dir=Path("/Users/m/git/1930-music/agy-pilot/manifests"),
    ),
    DatasetConfig(
        collection_year=1929,
        split_root=Path.home() / "Data" / "1929-scores-split",
        manifests_dir=Path("/Users/m/git/1929-music/omr/manifests"),
        excluded_file=Path("/Users/m/git/1929-music/data/excluded.txt"),
    ),
]

WIKIDATA_CACHE = Path("/Users/m/git/1930-music/site/data/wikidata_cache.json")
OUT_DB = Path("/Users/m/git/1930-music/site/data/catalog.sqlite")
OUT_DB_GZ = Path("/Users/m/git/1930-music/site/data/catalog.sqlite.gz")

# Notes indicating an inherited book-level instrument only appears on a subset of songs
CONDITIONAL_INST_NOTE_RE = re.compile(
    r"\b(alternative\s+to|only\s+in\b|in\s+some\b|some\s+of\s+the\s+songs|"
    r"some\s+numbers|some\s+hymns|some\s+unison|some\s+duets|some\s+solo|"
    r"a\s+few\s+songs|a\s+few\s+numbers|a\s+few\s+pieces|incidental\s+solos|"
    r"hymns\s+marked\s+\"?unison\"?|in\s+nr\.|e\.g\.\s+nos\.|hefte?\s+\d+|"
    r"occasionally\s+in|in\s+one\s+or\s+two|optional\s+in\s+some)\b",
    re.I,
)

# Notes indicating an instrument is NOT actually present in the scanned/synthesized volume
NOT_IN_SCAN_NOTE_RE = re.compile(
    r"\b(part\s+not\s+in\s+this\s+scan|not\s+in\s+this\s+scan|not\s+included\s+in\s+the\s+score|"
    r"parts?\s+issued\s+separately|issued\s+separately|sold\s+separately|published\s+separately|"
    r"original\s+scoring)\b",
    re.I,
)

# Notes indicating THIS instrument entry is the ONLY part present in the scan (e.g. Piano Conductor part only)
ONLY_PART_IN_SCAN_NOTE_RE = re.compile(
    r"\b(this\s+volume\s+is\s+the\b.*\bpart\s+only|the\s+only\s+part\s+in\s+this\s+scan|"
    r"solo\b.*\bpart\s+only|two-hand\s+piano\s+reduction\s+with\s+instrumental\s+cues|"
    r"instruments\s+below\s+are\s+the\s+orchestra\s+listed)\b",
    re.I,
)

VOCAL_SCORE_KEEP_RE = re.compile(
    r"\b(voice|voices|soprano|mezzo|alto|contralto|tenor|baritone|bass\s+voice|choir|chorus|"
    r"vocal|singer|narrator|speaker|reciter|piano|organ|harmonium|reed\s+organ|harp|celesta|keyboard)\b",
    re.I,
)

NON_SOLO_PARTS = {
    "",
    "score",
    "full score",
    "vocal score",
    "piano score",
    "condensed score",
    "short score",
    "voices",
    "women's voices",
    "men's voices",
    "choir",
    "chorus",
}


def instruments_from_part_name(part: str) -> list[str]:
    """Parse canonical instrument name(s) from a single-instrument `part` field (e.g. 'Violin I', 'Primo')."""
    p = norm_space(part)
    if not p or p.lower() in NON_SOLO_PARTS:
        return []
    low = p.lower()
    if "primo" in low or "secondo" in low:
        return ["piano"]
    pieces = [norm_space(x) for x in re.split(r"\s+and\s+", p, flags=re.I) if norm_space(x)]
    out: list[str] = []
    for piece in pieces:
        s = re.sub(r"\s*\(.*?\)", "", piece.lower()).strip()
        s = re.sub(r"\s+in\s+[a-g](?:-?flat|-?sharp|b|#)?\b", "", s).strip()
        s = re.sub(r"\s+(?:i{1,3}|iv|[1-4])$", "", s).strip()
        if s and s not in out:
            out.append(s)
    return out


def load_excluded_keys(excluded_file: Path | None) -> set[str]:
    if not excluded_file or not excluded_file.exists():
        return set()
    keys: set[str] = set()
    for line in excluded_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            keys.add(line.split()[0])
    return keys


def is_excluded_dir(dir_name: str, excluded_keys: set[str]) -> bool:
    for key in excluded_keys:
        if dir_name == key or dir_name.startswith(f"{key}-"):
            return True
    return False


def load_run_metadata(manifests_dir: Path) -> dict[str, dict[str, Any]]:
    """Load duration, tempo, mode, and synth instruments from all processing logs in a manifests directory."""
    info: dict[str, dict[str, Any]] = {}
    if not manifests_dir.exists():
        return info

    # 1. Pilot / batch JSON reports
    for name in (
        "split_pilot_report.json",
        "split_brass_test.json",
        "pilot_report.json",
        "pilot_v2_report.json",
        "full_1929_report.json",
    ):
        p = manifests_dir / name
        if p.exists():
            for r in json.loads(p.read_text(encoding="utf-8")):
                if r.get("status") == "ok" and r.get("song"):
                    info[r["song"]] = r

    # 2. Full run JSONL (latest wins)
    for name in ("split_full_run.jsonl", "full_1929_run.jsonl"):
        jsonl = manifests_dir / name
        if jsonl.exists():
            for line in jsonl.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                r = json.loads(line)
                if r.get("status") == "ok" and r.get("song"):
                    info[r["song"]] = r

    # 3. Rescue reports (latest wins)
    for name in ("split_rescue_report.json", "rescue_1929_report.json"):
        rescue = manifests_dir / name
        if rescue.exists():
            for r in json.loads(rescue.read_text(encoding="utf-8")):
                if r.get("status") in ("ok", "rescued") and r.get("song"):
                    r = dict(r)
                    r.setdefault("mode", "standard")
                    info[r["song"]] = r

    # 4. Combined multi-part reports
    for name in ("combined_multipart_1929_report.json",):
        comb = manifests_dir / name
        if comb.exists():
            for r in json.loads(comb.read_text(encoding="utf-8")):
                rp = r.get("rel_path") or r.get("song")
                if r.get("status") == "ok" and rp:
                    rec = dict(r)
                    rec.setdefault("mode", "combined_ensemble")
                    if rec.get("parts") and not rec.get("instruments"):
                        rec["instruments"] = rec["parts"]
                    info[rp] = rec

    # 5. Stuck-note MIDI repair & silent-tail trim overlays (latest duration_s wins)
    for overlay_name in ("stuck_note_repairs.jsonl", "tail_trim_repairs.jsonl"):
        repairs = manifests_dir / overlay_name
        if repairs.exists():
            for line in repairs.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                r = json.loads(line)
                rp = r.get("rel_path")
                if r.get("status") == "ok" and rp and r.get("duration_s") is not None:
                    existing = dict(info.get(rp, {}))
                    existing["duration_s"] = r["duration_s"]
                    info[rp] = existing

    return info


def probe_duration(mp3_path: Path) -> float | None:
    try:
        res = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(mp3_path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return round(float(res.stdout.strip()), 2)
    except Exception:
        return None


def norm_space(s: Any) -> str:
    if s is None:
        return ""
    return re.sub(r"\s+", " ", str(s)).strip()


def build_db() -> None:
    OUT_DB.parent.mkdir(parents=True, exist_ok=True)
    if OUT_DB.exists():
        OUT_DB.unlink()

    wd: dict[str, dict[str, Any]] = (
        json.loads(WIKIDATA_CACHE.read_text(encoding="utf-8")) if WIKIDATA_CACHE.exists() else {}
    )
    run_info: dict[str, dict[str, Any]] = {}
    for ds in DATASETS:
        ds_info = load_run_metadata(ds.manifests_dir)
        run_info.update(ds_info)
        print(f"[build] Loaded {len(ds_info)} run-log records for {ds.collection_year}", flush=True)
    print(f"[build] Loaded {len(wd)} Wikidata entities and {len(run_info)} total run-log records", flush=True)

    conn = sqlite3.connect(str(OUT_DB))
    cur = conn.cursor()
    cur.executescript(
        """
        PRAGMA journal_mode = OFF;
        PRAGMA synchronous = OFF;
        PRAGMA page_size = 4096;

        CREATE TABLE books (
            id INTEGER PRIMARY KEY,
            collection_year INTEGER NOT NULL,
            hathi_dir TEXT UNIQUE NOT NULL,
            hathitrust_id TEXT,
            hathitrust_url TEXT,
            title TEXT,
            title_en TEXT,
            subtitle TEXT,
            publisher TEXT,
            pub_year INTEGER,
            score_form TEXT,
            publication_type TEXT,
            song_count INTEGER DEFAULT 0
        );

        CREATE TABLE songs (
            id INTEGER PRIMARY KEY,
            book_id INTEGER NOT NULL REFERENCES books(id),
            collection_year INTEGER NOT NULL,
            hathi_dir TEXT NOT NULL,
            song_dir TEXT NOT NULL,
            rel_path TEXT UNIQUE NOT NULL,
            song_order INTEGER DEFAULT 0,
            title TEXT NOT NULL,
            title_en TEXT,
            subtitle TEXT,
            kind TEXT,
            part TEXT,
            language TEXT,
            key_sig TEXT,
            tempo_text TEXT,
            tempo_bpm REAL,
            time_sig TEXT,
            opus TEXT,
            catalogue_number TEXT,
            hymn_tune TEXT,
            text_first_line TEXT,
            identified_as TEXT,
            pdf_pages TEXT,
            start_seq INTEGER DEFAULT 1,
            printed_page TEXT,
            page_count INTEGER DEFAULT 1,
            mode TEXT DEFAULT 'standard',
            duration_s REAL,
            mp3_bytes INTEGER DEFAULT 0,
            mid_bytes INTEGER DEFAULT 0,
            xml_bytes INTEGER DEFAULT 0,
            has_lrc INTEGER DEFAULT 0,
            synth_instruments TEXT,
            primary_composer TEXT,
            primary_composer_qid TEXT,
            primary_genre TEXT,
            parent_work_title TEXT,
            parent_work_qid TEXT,
            parent_work_year INTEGER,
            search_text TEXT NOT NULL
        );

        CREATE TABLE people (
            id INTEGER PRIMARY KEY,
            person_key TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            qid TEXT,
            dates TEXT,
            birth_year TEXT,
            death_year TEXT,
            description TEXT,
            image_url TEXT,
            wikipedia_url TEXT,
            wikidata_url TEXT,
            song_count INTEGER DEFAULT 0
        );

        CREATE TABLE song_people (
            song_id INTEGER NOT NULL REFERENCES songs(id),
            person_id INTEGER NOT NULL REFERENCES people(id),
            role TEXT NOT NULL,
            PRIMARY KEY (song_id, person_id, role)
        );

        CREATE TABLE song_genres (
            song_id INTEGER NOT NULL REFERENCES songs(id),
            genre TEXT NOT NULL,
            PRIMARY KEY (song_id, genre)
        );

        CREATE TABLE song_instruments (
            song_id INTEGER NOT NULL REFERENCES songs(id),
            instrument TEXT NOT NULL,
            PRIMARY KEY (song_id, instrument)
        );

        CREATE TABLE song_subjects (
            song_id INTEGER NOT NULL REFERENCES songs(id),
            subject TEXT NOT NULL,
            PRIMARY KEY (song_id, subject)
        );

        CREATE TABLE wikidata_works (
            qid TEXT PRIMARY KEY,
            label TEXT,
            description TEXT,
            image_url TEXT,
            wikipedia_url TEXT,
            wikidata_url TEXT
        );
        """
    )

    # Populate wikidata_works for any work QIDs we have cached
    person_id_by_key: dict[str, int] = {}
    person_counts: Counter[int] = Counter()
    next_person_id = 1
    work_qids_seen: set[str] = set()

    def get_or_create_person(c: dict[str, Any]) -> tuple[int, str, str | None] | None:
        nonlocal next_person_id
        name = norm_space(c.get("name") or c.get("name_as_printed"))
        if not name:
            return None
        qid = (c.get("wikidata") or {}).get("qid")
        if qid and not str(qid).startswith("Q"):
            qid = None
        pkey = f"qid:{qid}" if qid else f"name:{name.lower()}"
        if pkey in person_id_by_key:
            return person_id_by_key[pkey], name, qid

        w = wd.get(qid, {}) if qid else {}
        dates = norm_space(c.get("dates"))
        birth = w.get("birth_year")
        death = w.get("death_year")
        if not dates and (birth or death):
            dates = f"{birth or ''}–{death or ''}"
        pid = next_person_id
        next_person_id += 1
        person_id_by_key[pkey] = pid
        cur.execute(
            """
            INSERT INTO people (id, person_key, name, qid, dates, birth_year, death_year, description, image_url, wikipedia_url, wikidata_url)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pid,
                pkey,
                name,
                qid,
                dates or None,
                birth,
                death,
                w.get("description") or None,
                w.get("image_url") or None,
                w.get("wikipedia_url") or None,
                w.get("wikidata_url") or (f"https://www.wikidata.org/wiki/{qid}" if qid else None),
            ),
        )
        return pid, name, qid

    book_id = 0
    song_id = 0
    skipped_no_mp3 = 0
    probed_fallback = 0

    for ds in DATASETS:
        if not ds.split_root.exists():
            print(f"[warn] Missing split root for {ds.collection_year}: {ds.split_root}", flush=True)
            continue
        excluded_keys = load_excluded_keys(ds.excluded_file)
        ds_books = 0
        ds_songs = 0
        for hd in sorted(ds.split_root.iterdir()):
            if not hd.is_dir() or hd.name.startswith("_") or is_excluded_dir(hd.name, excluded_keys):
                continue
            bmeta_p = hd / "metadata.json"
            bmeta = json.loads(bmeta_p.read_text(encoding="utf-8")) if bmeta_p.exists() else {}

            song_dirs = [s for s in sorted(hd.iterdir()) if s.is_dir() and not s.name.startswith("_")]
            playable_dirs = [s for s in song_dirs if (s / f"{s.name}.mp3").exists()]
            if not playable_dirs:
                continue

            # Peek at first song's `book` block for canonical hathitrust_id / url / publisher
            first_sm_p = playable_dirs[0] / "metadata.json"
            first_sm = json.loads(first_sm_p.read_text(encoding="utf-8")) if first_sm_p.exists() else {}
            bk_ref = first_sm.get("book") or {}

            book_id += 1
            ds_books += 1
            hathi_id = norm_space(bk_ref.get("hathitrust_id") or bmeta.get("hathitrust_id"))
            hathi_url = norm_space(bk_ref.get("hathitrust_url") or bmeta.get("hathitrust_url"))
            if not hathi_url and hathi_id:
                hathi_url = f"https://hdl.handle.net/2027/{hathi_id}"

            pub_year = bk_ref.get("publication_year") or bmeta.get("publication_year")
            try:
                pub_year = int(pub_year) if pub_year else None
            except Exception:
                pub_year = None

            b_title = norm_space(bmeta.get("title_original") or bk_ref.get("title") or hd.name)
            b_title_en = norm_space(bmeta.get("title_en") or bk_ref.get("title_en") or b_title)
            b_pub_type = norm_space(bmeta.get("publication_type")).lower()

            # Detect whether this volume is a mixed/anthology/traditional book (not a single-composer work)
            # by checking publication_type OR whether any song in the volume is marked traditional/has its own composer
            book_has_mixed_origins = any(
                kw in b_pub_type for kw in ("anthology", "various", "hymnal", "songbook", "miscellaneous")
            ) and ("one composer" not in b_pub_type)
            if not book_has_mixed_origins:
                for s_chk in playable_dirs:
                    mp_chk = s_chk / "metadata.json"
                    if not mp_chk.exists():
                        continue
                    m_chk = json.loads(mp_chk.read_text(encoding="utf-8"))
                    if m_chk.get("traditional"):
                        book_has_mixed_origins = True
                        break

            cur.execute(
                """
                INSERT INTO books (id, collection_year, hathi_dir, hathitrust_id, hathitrust_url, title, title_en, subtitle, publisher, pub_year, score_form, publication_type, song_count)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    book_id,
                    ds.collection_year,
                    hd.name,
                    hathi_id or None,
                    hathi_url or None,
                    b_title,
                    b_title_en,
                    norm_space(bmeta.get("subtitle")) or None,
                    norm_space(bk_ref.get("publisher") or bmeta.get("publisher")) or None,
                    pub_year,
                    norm_space(bmeta.get("score_form")) or None,
                    norm_space(bmeta.get("publication_type")) or None,
                    len(playable_dirs),
                ),
            )

            for s in song_dirs:
                sn = s.name
                mp3_p = s / f"{sn}.mp3"
                if not mp3_p.exists():
                    skipped_no_mp3 += 1
                    continue
                mid_p = s / f"{sn}.mid"
                xml_p = s / f"{sn}.musicxml"
                lrc_p = s / f"{sn}.lrc"

                sm_p = s / "metadata.json"
                m = json.loads(sm_p.read_text(encoding="utf-8")) if sm_p.exists() else {}
                rel_path = f"{hd.name}/{sn}"
                ri = run_info.get(rel_path, {})

                dur_s = ri.get("duration_s")
                if dur_s is None:
                    dur_s = m.get("duration_s")
                if dur_s is None:
                    dur_s = probe_duration(mp3_p)
                    probed_fallback += 1

                song_id += 1
                ds_songs += 1
                title_orig = norm_space(m.get("title_original") or m.get("title_en") or sn)
                title_en = norm_space(m.get("title_en") or title_orig)
                kind = norm_space(m.get("kind")).lower() or "other"
                part = norm_space(m.get("part")) or None
                lang = norm_space(m.get("language")).lower() or None
                key_sig = norm_space(m.get("key")) or None
                tempo_text = norm_space(m.get("tempo") or m.get("tempo_or_dance")) or None
                tempo_bpm = ri.get("tempo_bpm") if ri.get("tempo_bpm") is not None else m.get("tempo_bpm")
                time_sig = norm_space(m.get("time_signature")) or None
                opus = norm_space(m.get("opus")) or None
                cat_num = norm_space(m.get("catalogue_number")) or None
                hymn_tune = norm_space(m.get("hymn_tune")) or None
                first_line = norm_space(m.get("text_first_line")) or None
                identified_as = norm_space(m.get("identified_as")) or None
                pdf_pages = norm_space(m.get("pdf_pages")) or None
                printed_page = norm_space(m.get("printed_page")) or None

                imgs = m.get("images") or []
                page_count = len(imgs) if imgs else 1
                first_pdf_page = None
                if imgs and isinstance(imgs[0], dict) and imgs[0].get("pdf_page"):
                    try:
                        first_pdf_page = int(imgs[0]["pdf_page"])
                    except Exception:
                        first_pdf_page = None
                if first_pdf_page is None and pdf_pages:
                    mm = re.search(r"(\d+)", pdf_pages)
                    if mm:
                        first_pdf_page = int(mm.group(1))
                # HathiTrust PDFs prepend 1 cover page -> seq = max(1, pdf_page - 1)
                start_seq = max(1, first_pdf_page - 1) if first_pdf_page else 1

                # Contributors (skip book-inherited composer/lyricist on traditional pieces or mixed anthologies
                # while keeping book-level compilers/arrangers/editors and preserving explicit song-level composers!)
                raw_contribs = m.get("contributors") or []
                is_inherited_contribs = bool(m.get("contributors_inherited_from_book")) or (
                    "contributors" in (m.get("inherited_from_book") or [])
                )
                is_traditional = bool(m.get("traditional"))
                drop_inherited_authors = is_inherited_contribs and (is_traditional or book_has_mixed_origins)
                contribs = [
                    c
                    for c in raw_contribs
                    if isinstance(c, dict)
                    and not (
                        drop_inherited_authors
                        and norm_space(c.get("role") or "").lower() in ("composer", "lyricist")
                    )
                ]

                primary_composer = None
                primary_composer_qid = None
                contrib_names_for_search: list[str] = []
                seen_sp: set[tuple[int, str]] = set()
                for c in contribs:
                    res = get_or_create_person(c)
                    if not res:
                        continue
                    pid, pname, pqid = res
                    role = norm_space(c.get("role") or "contributor").lower()
                    contrib_names_for_search.append(pname)
                    if role == "composer" and primary_composer is None:
                        primary_composer = pname
                        primary_composer_qid = pqid
                    if (pid, role) not in seen_sp:
                        seen_sp.add((pid, role))
                        cur.execute(
                            "INSERT OR IGNORE INTO song_people (song_id, person_id, role) VALUES (?, ?, ?)",
                            (song_id, pid, role),
                        )
                        person_counts[pid] += 1
                if primary_composer is None:
                    if is_traditional:
                        primary_composer = "Traditional"
                    elif contribs:
                        first_c = next((c for c in contribs if (c.get("name") or c.get("name_as_printed"))), None)
                        if first_c:
                            primary_composer = norm_space(first_c.get("name") or first_c.get("name_as_printed"))
                            primary_composer_qid = (first_c.get("wikidata") or {}).get("qid")

                # Genres
                genres_clean: list[str] = []
                for g in (m.get("genres") or []):
                    gs = norm_space(g).lower()
                    if gs and gs not in genres_clean:
                        genres_clean.append(gs)
                        cur.execute("INSERT OR IGNORE INTO song_genres (song_id, genre) VALUES (?, ?)", (song_id, gs))
                primary_genre = genres_clean[0] if genres_clean else None

                # Instruments:
                # 1) If this is an explicit single-instrument part (e.g. "Violin I", "Cello", "Primo"),
                #    tag ONLY that part's instrument(s) instead of inheriting the whole ensemble's instruments.
                # 2) If a note explicitly states one instrument is the ONLY part in this scan (e.g. "this volume is
                #    the Piano Conductor part only" or "the only part in this scan"), keep ONLY those present parts.
                # 3) For vocal scores / piano reductions that list the full original stage orchestra (e.g. 22+ instruments
                #    in an opera vocal score or piano conductor reduction), keep only the instruments actually in the
                #    vocal/piano score (voices, choir, piano/organ) instead of every cued orchestral instrument.
                # 4) Drop instruments marked "not in this scan" / "issued separately" and conditional anthology notes.
                b_score_form_low = norm_space(bmeta.get("score_form")).lower()
                song_mode = ri.get("mode") or m.get("mode") or "standard"
                part_insts = (
                    []
                    if m.get("synthesized_ensemble")
                    else (instruments_from_part_name(part) if part else [])
                )
                inst_inherited = "instruments" in (m.get("inherited_from_book") or [])
                insts_clean: list[str] = []
                if part_insts:
                    insts_clean = part_insts
                else:
                    raw_inst_entries: list[tuple[str, str]] = []
                    for entry in (m.get("instruments") or []):
                        if isinstance(entry, dict):
                            iname = norm_space(entry.get("instrument")).lower()
                            inote = norm_space(entry.get("note"))
                        else:
                            iname = norm_space(entry).lower()
                            inote = ""
                        if iname:
                            raw_inst_entries.append((iname, inote))

                    # Case A: An entry explicitly says it is the ONLY part in this volume/scan
                    only_in_scan = [
                        iname for iname, inote in raw_inst_entries
                        if inote and ONLY_PART_IN_SCAN_NOTE_RE.search(inote)
                    ]
                    if only_in_scan:
                        for iname in only_in_scan:
                            if iname not in insts_clean:
                                insts_clean.append(iname)
                    else:
                        # Case B: Piano reduction or vocal score (standard non-orchestral score) listing full orchestra breakdown
                        is_reduction_with_orch_list = (
                            song_mode == "standard"
                            and b_score_form_low in ("vocal score", "piano reduction", "piano score")
                            and len(raw_inst_entries) >= 8
                            and any(n in ("piano", "organ", "harmonium") for n, _ in raw_inst_entries)
                        )
                        insts_fallback: list[str] = []
                        for iname, inote in raw_inst_entries:
                            if iname not in insts_fallback:
                                insts_fallback.append(iname)
                            if inote and NOT_IN_SCAN_NOTE_RE.search(inote):
                                continue
                            if inst_inherited and inote and CONDITIONAL_INST_NOTE_RE.search(inote):
                                continue
                            if is_reduction_with_orch_list and not VOCAL_SCORE_KEEP_RE.search(iname):
                                continue
                            if iname not in insts_clean:
                                insts_clean.append(iname)
                        if not insts_clean:
                            insts_clean = insts_fallback
                for iname in insts_clean:
                    cur.execute(
                        "INSERT OR IGNORE INTO song_instruments (song_id, instrument) VALUES (?, ?)",
                        (song_id, iname),
                    )

                # Subjects (LCSH)
                subjs_clean: list[str] = []
                for sub in (m.get("subjects_lcsh") or []):
                    sh = norm_space(sub.get("heading") if isinstance(sub, dict) else sub)
                    if sh and sh not in subjs_clean:
                        subjs_clean.append(sh)
                        cur.execute("INSERT OR IGNORE INTO song_subjects (song_id, subject) VALUES (?, ?)", (song_id, sh))

                # Parent work
                pw_title = None
                pw_qid = (m.get("parent_work_wikidata") or {}).get("qid")
                pw_year = None
                for po in (m.get("part_of") or []):
                    if isinstance(po, dict):
                        if not pw_title and po.get("title"):
                            pw_title = norm_space(po["title"])
                        if not pw_year and po.get("year"):
                            try:
                                pw_year = int(po["year"])
                            except Exception:
                                pass
                        po_q = (po.get("wikidata") or {}).get("qid")
                        if not pw_qid and po_q:
                            pw_qid = po_q
                if pw_qid and str(pw_qid).startswith("Q"):
                    work_qids_seen.add(pw_qid)
                else:
                    pw_qid = None

                synth_insts = ri.get("instruments") or m.get("synth_instruments")
                synth_insts_json = json.dumps(synth_insts, ensure_ascii=False) if synth_insts else None

                search_blob = " ".join(
                    filter(
                        None,
                        [
                            str(ds.collection_year),
                            title_orig,
                            title_en if title_en != title_orig else "",
                            norm_space(m.get("subtitle")),
                            " ".join(contrib_names_for_search),
                            first_line,
                            hymn_tune,
                            opus,
                            cat_num,
                            identified_as,
                            pw_title,
                            b_title,
                            b_title_en if b_title_en != b_title else "",
                            " ".join(genres_clean),
                            " ".join(insts_clean),
                            " ".join(subjs_clean),
                            key_sig,
                            part,
                            hd.name,
                        ],
                    )
                ).lower()

                cur.execute(
                    """
                    INSERT INTO songs (
                        id, book_id, collection_year, hathi_dir, song_dir, rel_path, song_order,
                        title, title_en, subtitle, kind, part, language, key_sig,
                        tempo_text, tempo_bpm, time_sig, opus, catalogue_number,
                        hymn_tune, text_first_line, identified_as, pdf_pages,
                        start_seq, printed_page, page_count, mode, duration_s,
                        mp3_bytes, mid_bytes, xml_bytes, has_lrc, synth_instruments,
                        primary_composer, primary_composer_qid, primary_genre,
                        parent_work_title, parent_work_qid, parent_work_year, search_text
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        song_id,
                        book_id,
                        ds.collection_year,
                        hd.name,
                        sn,
                        rel_path,
                        int(m.get("order") or 0),
                        title_orig,
                        title_en if title_en != title_orig else None,
                        norm_space(m.get("subtitle")) or None,
                        kind,
                        part,
                        lang,
                        key_sig,
                        tempo_text,
                        float(tempo_bpm) if tempo_bpm is not None else None,
                        time_sig,
                        opus,
                        cat_num,
                        hymn_tune,
                        first_line,
                        identified_as,
                        pdf_pages,
                        start_seq,
                        printed_page,
                        page_count,
                        song_mode,
                        float(dur_s) if dur_s is not None else None,
                        mp3_p.stat().st_size,
                        mid_p.stat().st_size if mid_p.exists() else 0,
                        xml_p.stat().st_size if xml_p.exists() else 0,
                        1 if lrc_p.exists() else 0,
                        synth_insts_json,
                        primary_composer,
                        primary_composer_qid,
                        primary_genre,
                        pw_title,
                        pw_qid,
                        pw_year,
                        search_blob,
                    ),
                )
        print(f"[build] Year {ds.collection_year}: books={ds_books} songs={ds_songs}", flush=True)

    # Update person song_counts (distinct songs)
    cur.execute(
        """
        UPDATE people
        SET song_count = (
            SELECT COUNT(DISTINCT song_id) FROM song_people WHERE song_people.person_id = people.id
        )
        """
    )

    # Insert wikidata_works
    for qid in sorted(work_qids_seen):
        w = wd.get(qid)
        if not w:
            continue
        cur.execute(
            """
            INSERT OR IGNORE INTO wikidata_works (qid, label, description, image_url, wikipedia_url, wikidata_url)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                qid,
                w.get("label"),
                w.get("description") or None,
                w.get("image_url") or None,
                w.get("wikipedia_url") or None,
                w.get("wikidata_url"),
            ),
        )

    # Indexes for instant client-side faceted filtering & sorting
    cur.executescript(
        """
        CREATE INDEX idx_songs_book ON songs(book_id);
        CREATE INDEX idx_songs_year ON songs(collection_year);
        CREATE INDEX idx_songs_kind ON songs(kind);
        CREATE INDEX idx_songs_lang ON songs(language);
        CREATE INDEX idx_songs_key ON songs(key_sig);
        CREATE INDEX idx_songs_mode ON songs(mode);
        CREATE INDEX idx_songs_lrc ON songs(has_lrc);
        CREATE INDEX idx_songs_dur ON songs(duration_s);
        CREATE INDEX idx_songs_bpm ON songs(tempo_bpm);
        CREATE INDEX idx_songs_title ON songs(title);
        CREATE INDEX idx_songs_composer ON songs(primary_composer);
        CREATE INDEX idx_sp_person ON song_people(person_id);
        CREATE INDEX idx_sp_song ON song_people(song_id);
        CREATE INDEX idx_sg_genre ON song_genres(genre);
        CREATE INDEX idx_si_inst ON song_instruments(instrument);
        CREATE INDEX idx_ss_subj ON song_subjects(subject);
        CREATE INDEX idx_people_qid ON people(qid);
        CREATE INDEX idx_people_count ON people(song_count DESC);
        VACUUM;
        ANALYZE;
        """
    )
    conn.commit()
    conn.close()

    with OUT_DB.open("rb") as f_in, gzip.open(OUT_DB_GZ, "wb", compresslevel=9) as f_out:
        shutil.copyfileobj(f_in, f_out)

    sz_mb = OUT_DB.stat().st_size / 1048576
    gz_mb = OUT_DB_GZ.stat().st_size / 1048576
    print(
        f"[done] Built {OUT_DB} ({sz_mb:.2f} MB; gz {gz_mb:.2f} MB) | books={book_id} songs={song_id} "
        f"people={next_person_id - 1} works={len(work_qids_seen)} "
        f"skipped_no_mp3={skipped_no_mp3} probed_fallback={probed_fallback}",
        flush=True,
    )


if __name__ == "__main__":
    build_db()
