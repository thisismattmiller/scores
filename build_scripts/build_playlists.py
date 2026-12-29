#!/usr/bin/env python3
"""Build curated playlists (site/data/playlists.json) from site/data/catalog.sqlite.

Applies strict quality & diversity filters:
  - Excludes solo orchestral/chamber parts (keeps full/vocal/piano scores & combined_ensemble)
  - Excludes exercises, recitatives, text-only entries, and blackface/minstrel material
  - Deduplicates titles, caps tracks per book & composer, and balances 1929/1930 works
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

SITE_DIR = Path("/Users/m/git/1930-music/site")
DB_PATH = SITE_DIR / "data" / "catalog.sqlite"
OUT_JSON = SITE_DIR / "data" / "playlists.json"

ALLOWED_PARTS_SQL = """(
    s.part IS NULL
    OR TRIM(s.part) = ''
    OR s.mode = 'combined_ensemble'
    OR LOWER(TRIM(s.part)) IN (
        'score', 'full score', 'vocal score', 'piano score',
        'condensed score', 'short score', 'voices', 'choir', 'chorus',
        'piano', 'piano conductor', 'piano-conductor', 'voice and piano',
        'solo piano', 'organ'
    )
)"""

BASE_CLEAN = f"""
    {ALLOWED_PARTS_SQL}
    AND COALESCE(s.kind, '') NOT IN ('exercise', 'recitative', 'text only')
    AND s.search_text NOT LIKE '%blackface%'
    AND s.search_text NOT LIKE '%minstrel%'
    AND s.search_text NOT LIKE '%coon song%'
    AND NOT EXISTS (
      SELECT 1 FROM song_subjects ss
      WHERE ss.song_id = s.id AND (
        LOWER(ss.subject) LIKE '%blackface%' OR LOWER(ss.subject) LIKE '%minstrel%'
      )
    )
"""

NO_HYMN = """
    COALESCE(s.kind, '') != 'hymn'
    AND NOT EXISTS (
      SELECT 1 FROM song_genres sg
      WHERE sg.song_id = s.id AND sg.genre IN (
        'hymn','gospel song','gospel hymn','psalm','chant',
        'liturgical music','chorale','mass','motet','oratorio','requiem'
      )
    )
"""


def norm_title(title: str) -> str:
    s = re.sub(r"\(.*?\)", "", (title or "").lower())
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return s


def pick_diverse(
    rows: list[sqlite3.Row],
    target: int = 24,
    max_per_book: int = 2,
    max_per_composer: int = 2,
    max_per_lang: int | None = None,
    prefer_years_balance: bool = True,
    exclude_titles_re: re.Pattern[str] | None = None,
) -> list[sqlite3.Row]:
    picked: list[sqlite3.Row] = []
    seen_rel: set[str] = set()
    seen_title: set[str] = set()
    book_cnt: Counter[int] = Counter()
    comp_cnt: Counter[str] = Counter()
    lang_cnt: Counter[str] = Counter()
    year_cnt: Counter[int] = Counter()

    def try_add(r: sqlite3.Row, strict_balance: bool) -> bool:
        rp = r["rel_path"]
        if rp in seen_rel:
            return False
        t_raw = f"{r['title'] or ''} {r['title_en'] or ''}".strip()
        if exclude_titles_re and exclude_titles_re.search(t_raw):
            return False
        tn = norm_title(r["title"])
        tn_en = norm_title(r["title_en"] or "")
        if tn and tn in seen_title:
            return False
        if tn_en and tn_en in seen_title:
            return False
        if book_cnt[r["book_id"]] >= max_per_book:
            return False
        comp = (r["primary_composer"] or "").strip().lower()
        if comp and comp not in ("traditional", "unknown", "various") and comp_cnt[comp] >= max_per_composer:
            return False
        lang = (r["language"] or "").strip().lower()
        if max_per_lang and lang and lang_cnt[lang] >= max_per_lang:
            return False
        if strict_balance and prefer_years_balance:
            yr = r["collection_year"]
            if year_cnt[yr] >= (target * 2) // 3:
                return False

        picked.append(r)
        seen_rel.add(rp)
        if tn:
            seen_title.add(tn)
        if tn_en:
            seen_title.add(tn_en)
        book_cnt[r["book_id"]] += 1
        if comp and comp not in ("traditional", "unknown", "various"):
            comp_cnt[comp] += 1
        if lang:
            lang_cnt[lang] += 1
        year_cnt[r["collection_year"]] += 1
        return True

    for r in rows:
        if len(picked) >= target:
            break
        try_add(r, strict_balance=True)

    if len(picked) < target:
        for r in rows:
            if len(picked) >= target:
                break
            try_add(r, strict_balance=False)

    return picked


def build_playlists() -> None:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    def q(sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        return cur.execute(sql, params).fetchall()

    SELECT_COLS = """
        SELECT s.id, s.book_id, s.rel_path, s.collection_year, s.title, s.title_en,
               s.primary_composer, s.primary_genre, s.kind, s.language, s.duration_s,
               s.has_lrc, s.mode, s.tempo_bpm, b.title AS book_title
        FROM songs s
        JOIN books b ON b.id = s.book_id
    """

    playlists: list[dict[str, Any]] = []

    def register(
        pid: str,
        title: str,
        category: str,
        description: str,
        tracks: list[sqlite3.Row],
    ) -> None:
        if not tracks:
            print(f"[warn] Skipping empty playlist: {pid}", flush=True)
            return
        total_dur = sum(float(t["duration_s"] or 0) for t in tracks)
        lrc_count = sum(1 for t in tracks if t["has_lrc"])
        playlists.append(
            {
                "id": pid,
                "title": title,
                "category": category,
                "description": description,
                "track_count": len(tracks),
                "duration_s": round(total_dur, 1),
                "lrc_count": lrc_count,
                "tracks": [t["rel_path"] for t in tracks],
            }
        )
        y29 = sum(1 for t in tracks if t["collection_year"] == 1929)
        y30 = sum(1 for t in tracks if t["collection_year"] == 1930)
        print(
            f"  [{pid:28s}] {category:24s} | {len(tracks):2d} tracks | {total_dur/60:5.1f}m | "
            f"{lrc_count:2d} LRC | {y29:2d} '29 / {y30:2d} '30 — {title}",
            flush=True,
        )

    # =========================================================================
    # 1. SEASONAL & HOLIDAY
    # =========================================================================

    # New Year's Eve & Day
    ny_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN}
          AND s.duration_s BETWEEN 30 AND 540
          AND (
            LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')||' '||COALESCE(s.text_first_line,'')) LIKE '%new year%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%neujahr%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%nouvel an%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%auld lang syne%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%ring out, wild bells%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%ring out wild bells%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%silvestro%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%silvester%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%nyår%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%passing year%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%old year%'
          )
        ORDER BY
          CASE WHEN LOWER(s.title) LIKE '%celebration of the new year%' THEN 0
               WHEN LOWER(s.title) LIKE '%auld lang syne%' THEN 9
               ELSE 1 END,
          (s.primary_composer_qid IS NULL),
          s.duration_s DESC
        """
    )
    ny_picked = pick_diverse(ny_rows, target=20, max_per_book=3, max_per_composer=2, prefer_years_balance=False)
    auld = [t for t in ny_picked if "auld lang syne" in t["title"].lower()]
    ny_ordered = [t for t in ny_picked if "auld lang syne" not in t["title"].lower()] + auld
    register(
        "new-years",
        "New Year's Eve & Day",
        "Seasonal & Holiday",
        "Symphonic fireworks, Schumann's New Year's Eve song, Mendelssohn, Watch Night chorales, global hymns, and Auld Lang Syne.",
        ny_ordered,
    )

    # Christmas & Winter Carols
    xmas_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN}
          AND s.duration_s BETWEEN 40 AND 280
          AND (
            EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre IN ('christmas carol','carol','christmas song','christmas music'))
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%christmas%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%weihnacht%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%noël%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%silent night%'
          )
          AND LOWER(COALESCE(s.title,'')) NOT LIKE '%präfation%'
        ORDER BY s.has_lrc DESC, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "christmas-carols",
        "Christmas & Winter Carols",
        "Seasonal & Holiday",
        "Traditional carols, Tchaikovsky, German Weihnachtslieder, Catalan & Spanish villancicos, and festive choruses with synced lyrics.",
        pick_diverse(xmas_rows, target=25, max_per_book=2, max_per_composer=2),
    )

    # Springtime, May Day & Blossoms
    spring_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 40 AND 300
          AND (
            LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%spring%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%frühling%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%printemps%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%primavera%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%may day%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%blossom%'
          )
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%wellspring%'
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%offspring%'
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%springelein%'
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%springinsfeld%'
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%spring offensive%'
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%fontaine%'
        ORDER BY s.has_lrc DESC, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "springtime-may",
        "Springtime & May Day",
        "Seasonal & Holiday",
        "Frühlingslieder, chansons de printemps, May Day dances, and fresh blossoming songs across Europe and America.",
        pick_diverse(spring_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # Easter & Sacred Spring
    easter_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN}
          AND s.duration_s BETWEEN 35 AND 300
          AND (
            LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%easter%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%oster%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%pâques%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%resurrection%'
          )
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%kloster%'
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%foster%'
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%rooster%'
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%eastern%'
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%präfation%'
        ORDER BY s.has_lrc DESC, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "easter-spring",
        "Easter & Sacred Spring",
        "Seasonal & Holiday",
        "Easter hymns, German Osterlieder, anthems, and celebratory choral settings for spring.",
        pick_diverse(easter_rows, target=22, max_per_book=2, max_per_composer=2),
    )

    # Thanksgiving & Autumn Harvest
    autumn_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN}
          AND s.duration_s BETWEEN 35 AND 300
          AND (
            LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%thanksgiving%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%harvest%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%autumn%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%herbst%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%automne%'
          )
        ORDER BY s.has_lrc DESC, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "thanksgiving-harvest",
        "Thanksgiving & Autumn",
        "Seasonal & Holiday",
        "Harvest hymns, autumn Lieder, Thanksgiving songs, and golden-season character pieces.",
        pick_diverse(autumn_rows, target=22, max_per_book=2, max_per_composer=2),
    )

    # Winter, Snow & Fireside
    winter_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 40 AND 300
          AND (
            LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%winter%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%snow%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%schnee%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%neige%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%inverno%'
          )
        ORDER BY s.has_lrc DESC, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "winter-fireside",
        "Winter, Snow & Fireside",
        "Seasonal & Holiday",
        "Snowy serenades, winter lullabies, sleigh-bell dances, and crisp cold-weather art songs.",
        pick_diverse(winter_rows, target=22, max_per_book=2, max_per_composer=2),
    )

    # Weddings & Bridal
    wedding_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 35 AND 360
          AND (
            LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%wedding%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%bridal%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%hochzeit%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%mariage%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%nozze%'
          )
        ORDER BY (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "weddings-bridal",
        "Weddings & Bridal",
        "Seasonal & Holiday",
        "Bridal marches, wedding choruses, Hochzeitslieder, and celebratory nuptial pieces.",
        pick_diverse(wedding_rows, target=20, max_per_book=3, max_per_composer=2, prefer_years_balance=False),
    )

    # Patriotic & National Anthems
    pat_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN}
          AND s.has_lrc = 1
          AND s.duration_s BETWEEN 35 AND 240
          AND EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre IN ('patriotic song','national anthem'))
        ORDER BY (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "patriotic-anthems",
        "Patriotic & National Anthems",
        "Seasonal & Holiday",
        "Historic national anthems, civic hymns, and patriotic songs from around the world—all karaoke-synced.",
        pick_diverse(pat_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # =========================================================================
    # 2. JAZZ AGE & STAGE
    # =========================================================================

    # Early Talkies & 1929–30 Cinema
    film_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 55 AND 340
          AND (
            EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre IN ('film music','film song','silent film music','photoplay music','cinema music'))
            OR s.search_text LIKE '%motion picture%'
            OR s.search_text LIKE '%talkie%'
          )
        ORDER BY s.has_lrc DESC, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "early-talkies",
        "Early Talkies & Cinema",
        "Jazz Age & Stage",
        "Songs from the dawn of sound film in 1929–1930—including Am I Blue?, Chant of the Jungle, Breakaway, and silent-film photoplay scores.",
        pick_diverse(film_rows, target=24, max_per_book=3, max_per_composer=2),
    )

    # Jazz Age Dance Floor
    jazz_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 60 AND 280
          AND COALESCE(s.kind, '') NOT IN ('aria', 'chorus', 'act or scene', 'scene')
          AND EXISTS (
            SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id
            AND sg.genre IN ('fox-trot','foxtrot','jazz','ragtime','blues','charleston','shimmy','one-step','two-step','swing','novelty piano')
          )
        ORDER BY
          CASE WHEN s.language = 'en' THEN 0 ELSE 1 END,
          s.has_lrc DESC,
          (s.primary_composer_qid IS NULL),
          s.tempo_bpm DESC
        """
    )
    register(
        "jazz-age",
        "Jazz Age Dance Floor",
        "Jazz Age & Stage",
        "Upbeat fox-trots, jazz, ragtime, blues, and novelty piano from Tin Pan Alley and Weimar Berlin dance halls.",
        pick_diverse(jazz_rows, target=25, max_per_book=2, max_per_composer=2),
    )

    # Tin Pan Alley Love Songs
    love_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.language = 'en'
          AND s.has_lrc = 1
          AND s.duration_s BETWEEN 55 AND 280
          AND EXISTS (
            SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id
            AND sg.genre IN ('popular song','fox-trot','waltz','musical theatre','film music')
          )
          AND (
            LOWER(s.title) LIKE '%love%'
            OR LOWER(s.title) LIKE '%heart%'
            OR LOWER(s.title) LIKE '%kiss%'
            OR LOWER(s.title) LIKE '%dream%'
            OR LOWER(s.title) LIKE '%sweetheart%'
            OR LOWER(s.title) LIKE '%moon%'
            OR LOWER(s.title) LIKE '%baby%'
            OR LOWER(s.title) LIKE '%darling%'
          )
        ORDER BY (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "tin-pan-alley-love",
        "Tin Pan Alley Love Songs",
        "Jazz Age & Stage",
        "1929–1930 romantic ballads, crooner standards, and dreamy Tin Pan Alley sheet-music hits—100% karaoke-synced.",
        pick_diverse(love_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # Broadway, Revue & Operetta
    stage_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 65 AND 300
          AND EXISTS (
            SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id
            AND sg.genre IN ('musical theatre','operetta','revue','vaudeville','musical comedy')
          )
        ORDER BY s.has_lrc DESC, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "broadway-operetta",
        "Broadway, Revue & Operetta",
        "Jazz Age & Stage",
        "Showstoppers and sparkling numbers from late-1920s Broadway musicals, London revues, and Viennese & Berlin operettas.",
        pick_diverse(stage_rows, target=25, max_per_book=2, max_per_composer=2),
    )

    # Weimar Berlin Cabaret & Operetta
    weimar_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.language = 'de'
          AND s.duration_s BETWEEN 65 AND 310
          AND EXISTS (
            SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id
            AND sg.genre IN ('operetta','musical theatre','fox-trot','tango','revue','cabaret song')
          )
        ORDER BY s.has_lrc DESC, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "weimar-berlin",
        "Weimar Berlin Cabaret",
        "Jazz Age & Stage",
        "1929–1930 Berlin revues, jazz-operettas, tangos, and fox-trots by Kurt Weill, Willy Rosen, Robert Katscher, Jean Gilbert, and Eduard Künneke.",
        pick_diverse(weimar_rows, target=24, max_per_book=2, max_per_composer=3),
    )

    # Ballroom: Waltzes & Tangos
    ballroom_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 65 AND 320
          AND EXISTS (
            SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id
            AND sg.genre IN ('waltz','tango','polka','mazurka','tarantella','habanera','bolero')
          )
        ORDER BY
          CASE WHEN EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre='tango') THEN 0 ELSE 1 END,
          (s.primary_composer_qid IS NULL),
          s.has_lrc DESC,
          s.duration_s DESC
        """
    )
    tangos = [r for r in ballroom_rows if r["primary_genre"] == "tango"]
    others = [r for r in ballroom_rows if r["primary_genre"] != "tango"]
    mixed_ballroom = []
    for i in range(max(len(tangos), len(others))):
        if i < len(others):
            mixed_ballroom.append(others[i])
        if i < len(tangos):
            mixed_ballroom.append(tangos[i])
    register(
        "waltzes-tangos",
        "Ballroom: Waltzes & Tangos",
        "Jazz Age & Stage",
        "Sweeping concert waltzes, Argentine & European tangos, polkas, mazurkas, and habaneras.",
        pick_diverse(mixed_ballroom, target=25, max_per_book=2, max_per_composer=2),
    )

    # Opera Arias & Grand Choruses
    opera_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 75 AND 360
          AND s.primary_composer_qid IS NOT NULL
          AND EXISTS (
            SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id
            AND sg.genre IN ('opera','aria','opera aria','grand opera','comic opera')
          )
        ORDER BY s.has_lrc DESC, s.duration_s DESC
        """
    )
    register(
        "opera-arias",
        "Opera Arias & Choruses",
        "Jazz Age & Stage",
        "Showstopping arias, duets, and grand choruses from Puccini, Verdi, Wagner, Bizet, Gluck, Mozart, Rossini, and Gounod.",
        pick_diverse(opera_rows, target=25, max_per_book=2, max_per_composer=2),
    )

    # Ballet & Theatrical Dance
    ballet_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 55 AND 360
          AND EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre = 'ballet')
        ORDER BY (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "ballet-dance",
        "Ballet & Theatrical Dance",
        "Jazz Age & Stage",
        "Graceful pas de deux, variations, and theatrical dance suites from Tchaikovsky, Gluck, Delibes, and 20th-century stages.",
        pick_diverse(ballet_rows, target=24, max_per_book=3, max_per_composer=3),
    )

    # =========================================================================
    # 3. ERAS & SPOTLIGHTS
    # =========================================================================

    # 1929–30 Modernists & Avant-Garde
    modernist_names = (
        "Béla Bartók", "Kurt Weill", "Olivier Messiaen", "Paul Hindemith",
        "Arnold Schoenberg", "George Antheil", "Erik Satie", "Heitor Villa-Lobos",
        "Sergei Prokofiev", "Igor Stravinsky", "Maurice Ravel", "Alexander Mosolov",
        "Zoltán Kodály", "Walter Piston", "Karol Szymanowski", "Albert Roussel",
        "Bohuslav Martinů", "Federico Mompou", "Ottorino Respighi", "Jacques Ibert",
        "Ernst Toch", "Ernest Bloch", "Aaron Copland",
    )
    mod_ph = ",".join("?" for _ in modernist_names)
    mod_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 55 AND 420
          AND EXISTS (
            SELECT 1 FROM song_people sp JOIN people p ON p.id=sp.person_id
            WHERE sp.song_id=s.id AND sp.role='composer' AND p.name IN ({mod_ph})
          )
        ORDER BY s.duration_s DESC
        """,
        modernist_names,
    )
    register(
        "modernists-1929-30",
        "1929–30 Modernists",
        "Eras & Spotlights",
        "Fresh-off-the-press interwar modernism: Bartók, Hindemith, Kurt Weill, Messiaen, Stravinsky, Schoenberg, Satie, Villa-Lobos, Ravel, Prokofiev & Copland.",
        pick_diverse(mod_rows, target=25, max_per_book=2, max_per_composer=2),
    )

    # Women Composers of 1929–30
    women_names = (
        "Gena Branscombe", "Jessie Gaynor", "Cécile Chaminade", "Amy Beach",
        "Clara Schumann", "Lili Boulanger", "Germaine Tailleferre", "Rebecca Clarke",
        "Gladys Rich", "Mabel Wayne", "Yuliya Veysberg", "Lelia Naylor Morris",
        "Carrie Jacobs-Bond", "Fanny Mendelssohn", "Ethel Smyth", "Liza Lehmann",
        "Teresa del Riego", "Mana-Zucca", "Florence Price", "Marion Bauer",
        "Nadia Boulanger", "Kay Swift", "Ann Ronell", "Maria Grever",
        "Dorothy Forster", "Maude Valérie White", "Florence Aylward", "Frances Allitsen",
        "Effie I. Canning", "Mary Allen Grissom", "Mildred J. Hill", "Lily Strickland",
        "Margaret Ruthven Lang", "Agathe Backer Grøndahl", "Louise Farrenc",
        "Pauline Viardot", "Augusta Holmès", "Mel Bonis", "Dora Pejačević",
        "Clara H. Scott", "Anne Barnard", "Marguerite Roesgen-Champion",
    )
    w_ph = ",".join("?" for _ in women_names)
    women_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN}
          AND s.duration_s BETWEEN 40 AND 360
          AND EXISTS (
            SELECT 1 FROM song_people sp JOIN people p ON p.id=sp.person_id
            WHERE sp.song_id=s.id AND sp.role='composer' AND p.name IN ({w_ph})
          )
        ORDER BY
          CASE WHEN COALESCE(s.kind,'') = 'hymn' THEN 1 ELSE 0 END,
          s.has_lrc DESC,
          s.duration_s DESC
        """,
        women_names,
    )
    register(
        "women-composers",
        "Women Composers",
        "Eras & Spotlights",
        "Works by Germaine Tailleferre, Rebecca Clarke, Ethel Smyth, Amy Beach, Cécile Chaminade, Agathe Backer Grøndahl, Gena Branscombe, Kay Swift, Jessie Gaynor, and more.",
        pick_diverse(women_rows, target=25, max_per_book=2, max_per_composer=2, prefer_years_balance=False),
    )

    # Early Music: Medieval & Renaissance
    early_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN}
          AND s.duration_s BETWEEN 45 AND 300
          AND EXISTS (
            SELECT 1 FROM song_people sp JOIN people p ON p.id=sp.person_id
            WHERE sp.song_id=s.id AND sp.role='composer'
              AND CAST(NULLIF(p.death_year,'') AS INTEGER) BETWEEN 1200 AND 1625
          )
        ORDER BY s.has_lrc DESC, s.duration_s DESC
        """
    )
    register(
        "early-music",
        "Medieval & Renaissance",
        "Eras & Spotlights",
        "Early polyphony, chansons, German Gesellschaftslieder, and organ music by Guillaume de Machaut, Paul Hofhaimer, Jean Titelouze, and 16th-century masters.",
        pick_diverse(early_rows, target=25, max_per_book=2, max_per_composer=2),
    )

    # Baroque Masters
    baroque_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 55 AND 340
          AND EXISTS (
            SELECT 1 FROM song_people sp JOIN people p ON p.id=sp.person_id
            WHERE sp.song_id=s.id AND sp.role='composer'
              AND CAST(NULLIF(p.death_year,'') AS INTEGER) BETWEEN 1626 AND 1765
          )
        ORDER BY s.duration_s DESC
        """
    )
    register(
        "baroque-masters",
        "Baroque Masters",
        "Eras & Spotlights",
        "Keyboard suites, concertos, arias, and sonatas by J. S. Bach, Handel, François Couperin, Vivaldi, Scarlatti, and Purcell.",
        pick_diverse(baroque_rows, target=25, max_per_book=2, max_per_composer=2),
    )

    # German Lieder
    lieder_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.language = 'de'
          AND s.has_lrc = 1
          AND s.duration_s BETWEEN 55 AND 280
          AND s.primary_composer_qid IS NOT NULL
          AND EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre = 'art song')
        ORDER BY s.duration_s DESC
        """
    )
    register(
        "german-lieder",
        "German Lieder",
        "Eras & Spotlights",
        "Poetic voice-and-piano art songs by Schubert, Schumann, Brahms, Hugo Wolf, Mendelssohn, and Loewe—all karaoke-synced.",
        pick_diverse(lieder_rows, target=25, max_per_book=2, max_per_composer=2),
    )

    # French Mélodies & Chansons
    french_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.language = 'fr'
          AND s.has_lrc = 1
          AND s.duration_s BETWEEN 55 AND 280
          AND s.primary_composer_qid IS NOT NULL
          AND EXISTS (
            SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id
            AND sg.genre IN ('art song','chanson','popular song','folk song arrangement')
          )
        ORDER BY s.duration_s DESC
        """
    )
    register(
        "french-melodies",
        "French Mélodies & Chansons",
        "Eras & Spotlights",
        "Intimate French art songs, Parisian chansons, and folk arrangements—100% karaoke-synced.",
        pick_diverse(french_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # =========================================================================
    # 4. ENSEMBLES & INSTRUMENTAL
    # =========================================================================

    # Combined Multi-Part Ensembles
    comb_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN}
          AND s.mode = 'combined_ensemble'
          AND s.duration_s BETWEEN 55 AND 450
        ORDER BY (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "combined-ensembles",
        "Combined Multi-Part Ensembles",
        "Ensembles & Instrumental",
        "String quartets, chamber works, and 4-hand piano duets automatically assembled from separate instrumental part books.",
        pick_diverse(comb_rows, target=25, max_per_book=2, max_per_composer=2),
    )

    # Orchestral & Symphonic
    orch_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN}
          AND s.mode = 'orchestral'
          AND s.duration_s BETWEEN 75 AND 480
          AND s.primary_composer_qid IS NOT NULL
          AND COALESCE(s.kind, '') IN ('movement', 'instrumental piece', 'other', 'dance')
          AND NOT EXISTS (
            SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id
            AND sg.genre IN ('opera','aria','chorus','ensemble number','duet','operetta')
          )
        ORDER BY s.duration_s DESC
        """
    )
    register(
        "orchestral-highlights",
        "Orchestral & Symphonic",
        "Ensembles & Instrumental",
        "Full multi-staff orchestral scores—symphonies, tone poems, overtures, and ballet movements synthesized across the full orchestra.",
        pick_diverse(orch_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # Chamber Music
    chamber_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 75 AND 420
          AND s.primary_composer_qid IS NOT NULL
          AND EXISTS (
            SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id
            AND sg.genre IN ('string quartet','chamber music','piano trio','sonata','violin sonata','cello sonata','quintet')
          )
        ORDER BY s.duration_s DESC
        """
    )
    register(
        "chamber-music",
        "Chamber Music & Sonatas",
        "Ensembles & Instrumental",
        "String quartets, piano trios, quintets, and instrumental sonatas from Haydn and Beethoven to Dvořák, Bartók, and Villa-Lobos.",
        pick_diverse(chamber_rows, target=25, max_per_book=2, max_per_composer=2),
    )

    # Brass Band & Parade Marches
    march_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 50 AND 300
          AND (
            s.mode = 'brass_band'
            OR EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre IN ('march','military march','brass band','band music'))
          )
        ORDER BY CASE WHEN s.mode='brass_band' THEN 0 ELSE 1 END, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "brass-marches",
        "Brass Band & Parade Marches",
        "Ensembles & Instrumental",
        "Rousing brass band arrangements, Sousa-era parade marches, and ceremonial fanfares.",
        pick_diverse(march_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # Solo Piano Salon
    piano_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 75 AND 300
          AND s.has_lrc = 0
          AND EXISTS (SELECT 1 FROM song_instruments si WHERE si.song_id=s.id AND si.instrument='piano')
          AND (SELECT COUNT(*) FROM song_instruments si2 WHERE si2.song_id=s.id) = 1
          AND s.primary_composer_qid IS NOT NULL
          AND EXISTS (
            SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id
            AND sg.genre IN ('character piece','prelude','nocturne','impromptu','ballade','romanza','barcarolle','intermezzo','arabesque','romance')
          )
        ORDER BY s.duration_s DESC
        """
    )
    register(
        "piano-salon",
        "Solo Piano Salon",
        "Ensembles & Instrumental",
        "Lyrical solo piano preludes, character pieces, nocturnes, and romantic miniatures—ideal for quiet listening or study.",
        pick_diverse(piano_rows, target=25, max_per_book=2, max_per_composer=2),
    )

    # Organ & Cathedral Music
    organ_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 65 AND 360
          AND s.has_lrc = 0
          AND EXISTS (SELECT 1 FROM song_instruments si WHERE si.song_id=s.id AND si.instrument IN ('organ','pipe organ','harmonium'))
          AND (SELECT COUNT(*) FROM song_instruments si2 WHERE si2.song_id=s.id) <= 2
          AND s.primary_composer_qid IS NOT NULL
        ORDER BY s.duration_s DESC
        """
    )
    register(
        "organ-cathedral",
        "Organ & Cathedral Music",
        "Ensembles & Instrumental",
        "Resonant pipe-organ preludes, fugues, toccatas, and liturgical suites.",
        pick_diverse(organ_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # Violin & Piano Recital
    violin_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 65 AND 360
          AND s.has_lrc = 0
          AND EXISTS (SELECT 1 FROM song_instruments si WHERE si.song_id=s.id AND si.instrument='violin')
          AND EXISTS (SELECT 1 FROM song_instruments si2 WHERE si2.song_id=s.id AND si2.instrument='piano')
          AND (SELECT COUNT(*) FROM song_instruments si3 WHERE si3.song_id=s.id) = 2
          AND s.primary_composer_qid IS NOT NULL
        ORDER BY s.duration_s DESC
        """
    )
    register(
        "violin-piano",
        "Violin & Piano Recital",
        "Ensembles & Instrumental",
        "Expressive violin sonatas, romances, caprices, and salon showpieces with piano accompaniment.",
        pick_diverse(violin_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # Cello & Piano Recital
    cello_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 65 AND 360
          AND s.has_lrc = 0
          AND EXISTS (SELECT 1 FROM song_instruments si WHERE si.song_id=s.id AND si.instrument='cello')
          AND EXISTS (SELECT 1 FROM song_instruments si2 WHERE si2.song_id=s.id AND si2.instrument='piano')
          AND (SELECT COUNT(*) FROM song_instruments si3 WHERE si3.song_id=s.id) = 2
          AND s.primary_composer_qid IS NOT NULL
        ORDER BY s.duration_s DESC
        """
    )
    register(
        "cello-piano",
        "Cello & Piano Recital",
        "Ensembles & Instrumental",
        "Warm cello sonatas, elegies, and lyrical duo pieces with piano.",
        pick_diverse(cello_rows, target=22, max_per_book=2, max_per_composer=2),
    )

    # Ukulele, Banjo, Guitar & Harp
    plucked_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 55 AND 280
          AND EXISTS (
            SELECT 1 FROM song_instruments si WHERE si.song_id=s.id
            AND si.instrument IN ('ukulele','banjo','guitar','harp','mandolin','lute')
          )
          AND (SELECT COUNT(*) FROM song_instruments si2 WHERE si2.song_id=s.id) <= 4
        ORDER BY (s.primary_composer_qid IS NULL), s.has_lrc DESC, s.duration_s DESC
        """
    )
    register(
        "plucked-strings",
        "Ukulele, Banjo, Guitar & Harp",
        "Ensembles & Instrumental",
        "Roaring Twenties ukulele-chord songs, banjo tunes, classical guitar solos, and harp miniatures.",
        pick_diverse(plucked_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # =========================================================================
    # 5. MOOD & SING-ALONG
    # =========================================================================

    # Moonlight, Night & Nocturnes
    night_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 60 AND 320
          AND (
            EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre IN ('nocturne','serenade'))
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%moonlight%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%mondnacht%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%clair de lune%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%nocturne%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%serenade%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%sérénade%'
          )
        ORDER BY (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "moonlight-nocturnes",
        "Moonlight, Night & Nocturnes",
        "Mood & Sing-Along",
        "Atmospheric nocturnes, evening serenades, and moonlit reveries for late-night listening.",
        pick_diverse(night_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # Morning & Dawn
    morning_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 40 AND 280
          AND (
            LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%morning%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%morgen%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%dawn%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%aubade%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%sunrise%'
          )
        ORDER BY s.has_lrc DESC, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "morning-dawn",
        "Morning & Dawn",
        "Mood & Sing-Along",
        "Bright aubades, Morgenlieder, and sunrise songs to start the day.",
        pick_diverse(morning_rows, target=22, max_per_book=2, max_per_composer=2),
    )

    # Lullabies & Cradle Songs
    lullaby_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 40 AND 240
          AND (
            EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre IN ('lullaby','berceuse','cradle song'))
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%lullaby%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%cradle song%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%berceuse%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%wiegenlied%'
          )
        ORDER BY s.has_lrc DESC, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "lullabies",
        "Lullabies & Cradle Songs",
        "Mood & Sing-Along",
        "Gentle berceuses, Wiegenlieder, and cradle songs from Brahms, Grieg, Godard, Canteloube, Sauguet, and folk traditions.",
        pick_diverse(lullaby_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # Birds, Roses & Nature
    nature_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 45 AND 280
          AND (
            LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%nightingale%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%lark%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%cuckoo%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%robin%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '% rose%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE 'rose %'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%violet%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%forest%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%meadow%'
          )
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%clark%'
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%robinson%'
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%rose-marie%'
        ORDER BY s.has_lrc DESC, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "birds-roses-nature",
        "Birds, Roses & Nature",
        "Mood & Sing-Along",
        "Nightingales, larks, cuckoos, wild roses, violets, and woodland pastorales.",
        pick_diverse(nature_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # Elegies, Laments & Melancholy
    elegy_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 55 AND 340
          AND (
            EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre IN ('elegy','lament','funeral march'))
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%elegy%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%élégie%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%elegia%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%lament%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%melanchol%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%trauer%'
          )
        ORDER BY (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "elegies-melancholy",
        "Elegies & Melancholy",
        "Mood & Sing-Along",
        "Poignant minor-key elegies, laments, and brooding romantic reveries.",
        pick_diverse(elegy_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # Postcards from Cities
    cities_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 40 AND 320
          AND (
            LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%paris%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%vienna%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%wien%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%new york%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%broadway%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%london%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%venice%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%venezia%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%hawaii%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%cairo%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%kairo%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%peking%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%napoli%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%sevilla%'
          )
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%parish%'
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%pariser bearbeitung%'
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%paris version%'
          AND LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) NOT LIKE '%paris never%'
        ORDER BY (s.primary_composer_qid IS NULL), s.has_lrc DESC, s.duration_s DESC
        """
    )
    register(
        "postcards-cities",
        "Postcards from Cities",
        "Mood & Sing-Along",
        "Musical snapshots of Paris, Vienna, Broadway, London, Venice, Cairo, Seville, and Peking as heard in 1929–1930.",
        pick_diverse(cities_rows, target=22, max_per_book=2, max_per_composer=2, prefer_years_balance=False),
    )

    # High-Energy Upbeat (>135 BPM)
    fast_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.tempo_bpm BETWEEN 136 AND 210
          AND s.duration_s BETWEEN 65 AND 240
          AND s.primary_composer_qid IS NOT NULL
          AND EXISTS (
            SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id
            AND sg.genre IN ('dance','fox-trot','polka','tarantella','scherzo','march','galop','caprice','waltz','popular song','operetta','musical theatre','ragtime','jazz','ballet')
          )
        ORDER BY s.tempo_bpm DESC, s.has_lrc DESC
        """
    )
    register(
        "high-energy-upbeat",
        "High-Energy Upbeat (135+ BPM)",
        "Mood & Sing-Along",
        "Brisk scherzos, galops, tarantellas, polkas, marches, and fast dance-hall numbers at 135+ BPM.",
        pick_diverse(fast_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # Slow & Contemplative Instrumental (<68 BPM)
    slow_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.tempo_bpm BETWEEN 42 AND 68
          AND s.has_lrc = 0
          AND s.duration_s BETWEEN 80 AND 300
          AND s.primary_composer_qid IS NOT NULL
        ORDER BY s.duration_s DESC
        """
    )
    register(
        "slow-contemplative",
        "Slow & Contemplative",
        "Mood & Sing-Along",
        "Unhurried instrumental adagios, preludes, and meditative miniatures under 68 BPM for focus or unwinding.",
        pick_diverse(slow_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # College Fight Songs & Tavern Choruses
    college_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.has_lrc = 1
          AND s.duration_s BETWEEN 40 AND 220
          AND EXISTS (
            SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id
            AND sg.genre IN ('drinking song','student song','college song')
          )
        ORDER BY (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "college-tavern",
        "College & Tavern Choruses",
        "Mood & Sing-Along",
        "Rousing American university fight songs, alma maters, and classic European student & drinking choruses—all karaoke-synced.",
        pick_diverse(college_rows, target=24, max_per_book=3, max_per_composer=2),
    )

    # Sea Shanties & Sailor Songs
    sea_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 35 AND 240
          AND (
            EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre LIKE '%shanty%')
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%shanty%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%chantey%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%sailor%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%seaman%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%ahoy%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%sailing%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%at sea%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%blow the man down%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%shenandoah%'
            OR LOWER(COALESCE(s.title,'')||' '||COALESCE(s.title_en,'')) LIKE '%rio grande%'
          )
        ORDER BY s.has_lrc DESC, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "sea-shanties",
        "Sea Shanties & Sailor Songs",
        "Mood & Sing-Along",
        "Salty maritime work songs, tall-ship chanteys, and seafaring ballads ready for sing-along.",
        pick_diverse(sea_rows, target=22, max_per_book=3, max_per_composer=2),
    )

    # Children's Songs & Nursery Rhymes
    kids_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.has_lrc = 1
          AND s.language = 'en'
          AND s.duration_s BETWEEN 35 AND 160
          AND EXISTS (
            SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id
            AND sg.genre IN ('children''s song','nursery rhyme','game song','singing game','action song')
          )
        ORDER BY (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "childrens-songs",
        "Children's Songs & Rhymes",
        "Mood & Sing-Along",
        "Playful 1929–1930 schoolroom songs, nursery rhymes, and singing games—100% synced with karaoke lyrics.",
        pick_diverse(kids_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # =========================================================================
    # 6. WORLD & SACRED
    # =========================================================================

    # Around the World (max 1 per language!)
    world_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN}
          AND s.duration_s BETWEEN 40 AND 250
          AND s.language IN ('es','no','eu','pt','hu','ru','cs','mr','jv','he','yi','sco','ga','cy','zh','ja','sv','fi','ca','uk','pl','da','nl','el','ro')
          AND (
            EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre IN ('folk song','folk song arrangement','traditional','dance','art song'))
            OR s.language IN ('mr','jv','he','yi','zh','ja','eu','ga','cy','sco')
          )
        ORDER BY s.has_lrc DESC, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "around-the-world",
        "Around the World (1929–30)",
        "World & Sacred",
        "A 22-language musical passport spanning Finland, Norway, Spain, Brazil, Hungary, Russia, India (Marathi), Java, Basque Country, Japan, and beyond.",
        pick_diverse(world_rows, target=24, max_per_book=2, max_per_composer=2, max_per_lang=1, prefer_years_balance=False),
    )

    # American Folk & Spirituals
    spir_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN}
          AND s.has_lrc = 1
          AND s.language = 'en'
          AND s.duration_s BETWEEN 50 AND 230
          AND EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre IN ('spiritual','negro spiritual'))
        ORDER BY (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    cowboy_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.has_lrc = 1
          AND s.language = 'en'
          AND s.duration_s BETWEEN 40 AND 220
          AND NOT EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre IN ('spiritual','negro spiritual'))
          AND EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre IN ('cowboy song','folk song','folk song arrangement','ballad'))
          AND (
            LOWER(s.search_text) LIKE '%cowboy%'
            OR LOWER(s.search_text) LIKE '%appalachian%'
            OR LOWER(s.search_text) LIKE '%american%'
            OR LOWER(s.search_text) LIKE '%kentucky%'
            OR LOWER(s.search_text) LIKE '%dixie%'
            OR LOWER(s.search_text) LIKE '%shenandoah%'
            OR LOWER(s.search_text) LIKE '%mountain%'
            OR LOWER(s.search_text) LIKE '%home on the range%'
            OR LOWER(s.search_text) LIKE '%susanna%'
            OR LOWER(s.search_text) LIKE '%clementine%'
          )
        ORDER BY (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    spir_picked = pick_diverse(
        spir_rows,
        target=12,
        max_per_book=2,
        max_per_composer=2,
        exclude_titles_re=re.compile(r"^\s*swing low\s*$", re.I),
    )
    cowboy_picked = pick_diverse(cowboy_rows, target=12, max_per_book=2, max_per_composer=2)
    folk_combined = []
    for i in range(max(len(spir_picked), len(cowboy_picked))):
        if i < len(spir_picked):
            folk_combined.append(spir_picked[i])
        if i < len(cowboy_picked):
            folk_combined.append(cowboy_picked[i])
    register(
        "american-folk-spirituals",
        "American Folk & Spirituals",
        "World & Sacred",
        "Deep River, Swing Low, Steal Away, Appalachian ballads, and American folk songs—all karaoke-synced.",
        folk_combined[:24],
    )

    # Iberian & Latin American
    iberian_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.language IN ('es','ca','pt','eu')
          AND s.duration_s BETWEEN 55 AND 280
          AND s.primary_composer_qid IS NOT NULL
        ORDER BY s.has_lrc DESC, s.duration_s DESC
        """
    )
    register(
        "iberian-latin",
        "Iberian & Latin American",
        "World & Sacred",
        "Spanish, Catalan, Basque, Brazilian, and Latin American gems by Granados, Turina, Mompou, Joaquín Nin, Obradors, Toldrà, Villa-Lobos, and Tupinambá.",
        pick_diverse(iberian_rows, target=25, max_per_book=2, max_per_composer=2),
    )

    # Nordic & Scandinavian
    nordic_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.language IN ('no','nn','sv','da','fi')
          AND s.duration_s BETWEEN 45 AND 280
        ORDER BY s.has_lrc DESC, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "nordic-scandinavian",
        "Nordic & Scandinavian",
        "World & Sacred",
        "Fjord-country songs and northern melodies from Grieg, Sibelius, Yrjö Kilpinen, Johan Selmer, and Norges melodier.",
        pick_diverse(nordic_rows, target=24, max_per_book=2, max_per_composer=2),
    )

    # Celtic: Irish, Scottish & Welsh
    celtic_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN} AND {NO_HYMN}
          AND s.duration_s BETWEEN 40 AND 240
          AND (
            s.language IN ('sco','ga','cy')
            OR LOWER(s.search_text) LIKE '%irish%'
            OR LOWER(s.search_text) LIKE '%scottish%'
            OR LOWER(s.search_text) LIKE '%welsh%'
            OR LOWER(s.search_text) LIKE '%celtic%'
          )
        ORDER BY s.has_lrc DESC, (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "celtic-folk",
        "Celtic: Irish, Scottish & Welsh",
        "World & Sacred",
        "Traditional Irish ballads, Robert Burns Scottish airs, and Welsh melodies—almost all with synced karaoke lyrics.",
        pick_diverse(celtic_rows, target=22, max_per_book=2, max_per_composer=2, prefer_years_balance=False),
    )

    # Classic Sacred Hymns & Chorales
    hymn_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN}
          AND s.has_lrc = 1
          AND s.duration_s BETWEEN 45 AND 180
          AND s.primary_composer_qid IS NOT NULL
          AND EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre IN ('hymn','chorale'))
        ORDER BY
          CASE WHEN s.language = 'en' THEN 0 ELSE 1 END,
          s.duration_s DESC
        """
    )
    register(
        "classic-hymns",
        "Classic Hymns & Chorales",
        "World & Sacred",
        "Enduring church hymns and four-part chorales by Bach, Mason, Dykes, Sullivan, Bradbury, and Mendelssohn—all karaoke-synced.",
        pick_diverse(hymn_rows, target=25, max_per_book=2, max_per_composer=2),
    )

    # Gospel Revival Sing-Along
    gospel_rows = q(
        f"""
        {SELECT_COLS}
        WHERE {BASE_CLEAN}
          AND s.has_lrc = 1
          AND s.language = 'en'
          AND s.duration_s BETWEEN 45 AND 160
          AND EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id=s.id AND sg.genre IN ('gospel song','gospel hymn'))
        ORDER BY (s.primary_composer_qid IS NULL), s.duration_s DESC
        """
    )
    register(
        "gospel-revival",
        "Gospel Revival Sing-Along",
        "World & Sacred",
        "Spirited 1929–1930 revival songbook favorites by Charles H. Gabriel, Lelia Naylor Morris, William J. Kirkpatrick, and Rufus H. Cornelius.",
        pick_diverse(gospel_rows, target=25, max_per_book=2, max_per_composer=2),
    )

    # =========================================================================
    # 7. COMPLETE WORKS (Album-style full editions in exact performance order)
    # =========================================================================

    complete_specs = [
        (
            "complete-sleeping-beauty",
            "Tchaikovsky: The Sleeping Beauty",
            "The complete 1929 edition of Tchaikovsky's fairy-tale ballet (Dornröschen) in exact performance order.",
            "The Sleeping Beauty",
            "Pyotr Ilyich Tchaikovsky",
        ),
        (
            "complete-album-for-the-young",
            "Schumann: Album for the Young",
            "All 43 miniature piano gems of Robert Schumann's Album für die Jugend, Op. 68 in sequence.",
            "Album für die Jugend, Op. 68",
            "Robert Schumann",
        ),
        (
            "complete-bartered-bride",
            "Smetana: The Bartered Bride",
            "Bedřich Smetana's exuberant Bohemian comic opera (Die verkaufte Braut) complete with synced lyrics.",
            "Prodaná nevěsta (The Bartered Bride)",
            "Bedřich Smetana",
        ),
        (
            "complete-snow-maiden",
            "Rimsky-Korsakov: The Snow Maiden",
            "Nikolai Rimsky-Korsakov's winter fairy-tale opera (Снегурочка) from the 1929 vocal score.",
            "The Snow Maiden (Снегурочка)",
            "Nikolai Rimsky-Korsakov",
        ),
        (
            "complete-faust",
            "Gounod: Faust",
            "Charles Gounod's grand French opera complete from the 1930 vocal score with synced karaoke lyrics.",
            "Faust",
            "Charles Gounod",
        ),
        (
            "complete-wunder-bar",
            "Katscher: Die Wunder-Bar (1930)",
            "Robert Katscher's dazzling 1930 Weimar Berlin jazz-operetta—tangos, fox-trots, waltzes, and cabaret finales in order.",
            "Die Wunder-Bar",
            "Robert Katscher",
        ),
    ]

    for pid, title, desc, pw_title, comp_name in complete_specs:
        # Find the single book containing the most tracks of this parent work
        best_book = cur.execute(
            f"""
            SELECT s.book_id, COUNT(*) AS cnt
            FROM songs s
            WHERE {ALLOWED_PARTS_SQL}
              AND LOWER(s.parent_work_title) = LOWER(?)
              AND s.duration_s >= 15
              AND COALESCE(s.kind,'') NOT IN ('exercise','text only')
            GROUP BY s.book_id
            ORDER BY cnt DESC
            LIMIT 1
            """,
            (pw_title,),
        ).fetchone()
        if not best_book:
            continue
        cw_rows = q(
            f"""
            {SELECT_COLS}
            WHERE s.book_id = ?
              AND {ALLOWED_PARTS_SQL}
              AND LOWER(s.parent_work_title) = LOWER(?)
              AND s.duration_s >= 15
              AND COALESCE(s.kind,'') NOT IN ('exercise','text only')
            ORDER BY s.song_order ASC, s.id ASC
            """,
            (best_book["book_id"], pw_title),
        )
        register(pid, title, "Complete Works", desc, cw_rows)

    conn.close()

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(playlists, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"\n[done] Wrote {len(playlists)} playlists ({sum(p['track_count'] for p in playlists):,} total tracks, "
        f"{OUT_JSON.stat().st_size / 1024:.1f} KB) -> {OUT_JSON}",
        flush=True,
    )


if __name__ == "__main__":
    build_playlists()
