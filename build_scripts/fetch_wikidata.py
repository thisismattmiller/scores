#!/usr/bin/env python3
"""Fetch Wikidata portraits (P18), descriptions, dates, and Wikipedia links for all QIDs in the split dataset.

Caches results to site/data/wikidata_cache.json so rebuilds are instant.
Uses Wikimedia Commons Special:FilePath URLs with ?width=300 for fast portrait thumbnails.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


ROOTS = [
    Path.home() / "Data" / "1930-scores-split",
    Path.home() / "Data" / "1929-scores-split",
]
OUT_CACHE = Path("/Users/m/git/1930-music/site/data/wikidata_cache.json")
USER_AGENT = "PublicDomainMusicArchive/1.0 (https://hdl.handle.net; static-catalog-builder)"


def collect_qids(roots: list[Path]) -> tuple[set[str], set[str]]:
    people: set[str] = set()
    works: set[str] = set()
    for root in roots:
        if not root.exists():
            continue
        for hd in sorted(root.iterdir()):
            if not hd.is_dir() or hd.name.startswith("_"):
                continue
            bmeta_p = hd / "metadata.json"
            if bmeta_p.exists():
                bm = json.loads(bmeta_p.read_text(encoding="utf-8"))
                for c in (bm.get("contributors") or []):
                    q = (c.get("wikidata") or {}).get("qid")
                    if q and str(q).startswith("Q"):
                        people.add(str(q))
            for s in sorted(hd.iterdir()):
                if not s.is_dir() or s.name.startswith("_"):
                    continue
                if not (s / f"{s.name}.mp3").exists():
                    continue
                mp = s / "metadata.json"
                if not mp.exists():
                    continue
                m = json.loads(mp.read_text(encoding="utf-8"))
                for c in (m.get("contributors") or []):
                    q = (c.get("wikidata") or {}).get("qid")
                    if q and str(q).startswith("Q"):
                        people.add(str(q))
                pw = (m.get("parent_work_wikidata") or {}).get("qid")
                if pw and str(pw).startswith("Q"):
                    works.add(str(pw))
                for po in (m.get("part_of") or []):
                    if isinstance(po, dict):
                        q = (po.get("wikidata") or {}).get("qid")
                        if q and str(q).startswith("Q"):
                            works.add(str(q))
    return people, works


def _extract_year(claims: dict[str, Any], prop: str) -> str | None:
    arr = claims.get(prop) or []
    for cl in arr:
        val = (cl.get("mainsnak") or {}).get("datavalue", {}).get("value", {})
        t = val.get("time")
        if isinstance(t, str) and len(t) >= 5:
            yr = t[1:5] if t[0] in ("+", "-") else t[:4]
            if yr.isdigit() and int(yr) > 0:
                return f"-{int(yr)}" if t.startswith("-") else str(int(yr))
    return None


def _extract_p18(claims: dict[str, Any]) -> str | None:
    arr = claims.get("P18") or []
    for cl in arr:
        fname = (cl.get("mainsnak") or {}).get("datavalue", {}).get("value")
        if isinstance(fname, str) and fname.strip():
            # Skip non-photo / SVG / PDF files when possible
            low = fname.lower()
            if low.endswith((".pdf", ".djvu", ".tif", ".tiff", ".ogg", ".oga", ".mid", ".midi")):
                continue
            return fname.strip()
    return None


def commons_thumb_url(filename: str, width: int = 300) -> str:
    safe = urllib.parse.quote(filename.replace(" ", "_"))
    return f"https://commons.wikimedia.org/wiki/Special:FilePath/{safe}?width={width}"


def fetch_batch(qids: list[str]) -> dict[str, dict[str, Any]]:
    params = urllib.parse.urlencode(
        {
            "action": "wbgetentities",
            "ids": "|".join(qids),
            "props": "labels|descriptions|claims|sitelinks",
            "languages": "en|de|fr|it|es",
            "sitefilter": "enwiki",
            "format": "json",
        }
    )
    url = f"https://www.wikidata.org/w/api.php?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    out: dict[str, dict[str, Any]] = {}
    for qid, ent in (data.get("entities") or {}).items():
        if "missing" in ent:
            continue
        labels = ent.get("labels") or {}
        descs = ent.get("descriptions") or {}
        label = (
            (labels.get("en") or {}).get("value")
            or next(iter(labels.values()), {}).get("value")
            or qid
        )
        desc = (
            (descs.get("en") or {}).get("value")
            or next(iter(descs.values()), {}).get("value")
            or ""
        )
        claims = ent.get("claims") or {}
        p18 = _extract_p18(claims)
        birth = _extract_year(claims, "P569")
        death = _extract_year(claims, "P570")
        enwiki_title = ((ent.get("sitelinks") or {}).get("enwiki") or {}).get("title")
        enwiki_url = (
            f"https://en.wikipedia.org/wiki/{urllib.parse.quote(enwiki_title.replace(' ', '_'))}"
            if enwiki_title
            else None
        )
        out[qid] = {
            "qid": qid,
            "label": label,
            "description": desc,
            "image_file": p18,
            "image_url": commons_thumb_url(p18, 300) if p18 else None,
            "birth_year": birth,
            "death_year": death,
            "wikipedia_url": enwiki_url,
            "wikidata_url": f"https://www.wikidata.org/wiki/{qid}",
        }
    return out


def main() -> None:
    OUT_CACHE.parent.mkdir(parents=True, exist_ok=True)
    cache: dict[str, dict[str, Any]] = {}
    if OUT_CACHE.exists():
        cache = json.loads(OUT_CACHE.read_text(encoding="utf-8"))

    people, works = collect_qids(ROOTS)
    all_qids = sorted((people | works) - set(cache.keys()))
    print(f"[wikidata] People={len(people)} Works={len(works)} Cached={len(cache)} ToFetch={len(all_qids)}", flush=True)

    batch_size = 50
    for i in range(0, len(all_qids), batch_size):
        batch = all_qids[i : i + batch_size]
        for attempt in range(3):
            try:
                res = fetch_batch(batch)
                cache.update(res)
                break
            except Exception as exc:
                print(f"[warn] batch {i} attempt {attempt + 1} failed: {exc}", flush=True)
                time.sleep(2.0 * (attempt + 1))
        if (i // batch_size) % 10 == 0 or i + batch_size >= len(all_qids):
            OUT_CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
            with_img = sum(1 for v in cache.values() if v.get("image_url"))
            print(f"[wikidata] {min(i + batch_size, len(all_qids))}/{len(all_qids)} fetched | total_cached={len(cache)} with_portrait={with_img}", flush=True)
        time.sleep(0.15)

    OUT_CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    with_img = sum(1 for v in cache.values() if v.get("image_url"))
    print(f"[done] Saved {len(cache)} Wikidata entities ({with_img} with Wikimedia Commons portraits) -> {OUT_CACHE}", flush=True)


if __name__ == "__main__":
    main()
