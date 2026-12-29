(() => {
  "use strict";

  const CFG = window.ARCHIVE_CONFIG || {};
  const urlParams = new URLSearchParams(window.location.search);
  const ASSET_BASE = (urlParams.get("assets") || CFG.assetBaseUrl || "/assets").replace(/\/+$/, "");
  const PAGE_SIZE = CFG.pageSize || 36;

  const LANG_NAMES = {
    en: "English",
    de: "German",
    it: "Italian",
    fr: "French",
    mr: "Marathi",
    es: "Spanish",
    la: "Latin",
    jv: "Javanese",
    he: "Hebrew",
    pl: "Polish",
    cs: "Czech",
    pt: "Portuguese",
    hu: "Hungarian",
    zh: "Chinese",
    fi: "Finnish",
    da: "Danish",
    nl: "Dutch",
    sv: "Swedish",
    no: "Norwegian",
    ru: "Russian",
    cy: "Welsh",
    ga: "Irish",
    yi: "Yiddish",
    el: "Greek",
    ja: "Japanese",
    uk: "Ukrainian",
    ro: "Romanian",
    sk: "Slovak",
    hr: "Croatian",
    sl: "Slovenian",
    ca: "Catalan",
    eu: "Basque",
  };

  let db = null;
  let portraitByQid = new Map();
  let peopleById = new Map();
  let personByQid = new Map();
  let personByNameLower = new Map();
  let booksById = new Map();
  let bookByHathiDir = new Map();
  let playlists = [];
  let playlistById = new Map();
  let activePlaylistCategory = "All";
  let activeRibbonTab = "playlists";
  let isApplyingUrl = false;

  // Current filter & pagination state
  const state = {
    q: "",
    playlistId: null,
    year: null,
    kind: null,
    mode: null,
    genre: null,
    instrument: null,
    personId: null,
    language: null,
    keySig: null,
    bookId: null,
    onlyLrc: false,
    sort: "default",
    view: "grid",
    page: 1,
    peopleSearch: "",
    instSearch: "",
    bookSearch: "",
    facetLimits: {
      people: 60,
      genre: 45,
      instrument: 45,
      language: 40,
      key: 40,
      book: 50,
    },
  };

  // Current result page rows (used for prev/next playback)
  let currentRows = [];
  let totalMatches = 0;

  // Player & karaoke state
  let playingSong = null;
  let playingLyrics = [];
  let activeLyricIdx = -1;
  let autoPlayNext = false;
  let playingFromSurprise = false;
  let surpriseHistory = [];
  let surpriseIdx = -1;
  let modalSong = null;
  let modalSeq = 1;
  let modalViewMode = "1up";
  let modalViewerTab = "score"; // "score" (OSMD MusicXML) | "hathi" (HathiTrust iframe)
  let osmdInstance = null;
  let osmdZoom = 0.78;
  let osmdLoadToken = 0;
  let osmdRenderedSongId = null;

  // DOM refs
  const $ = (id) => document.getElementById(id);
  const audioEl = $("audio-el");

  // ---------------------------------------------------------------------------
  // Formatting & Helpers
  // ---------------------------------------------------------------------------

  function escHtml(s) {
    if (s == null) return "";
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatDuration(sec) {
    if (sec == null || !isFinite(sec) || sec <= 0) return "—";
    const s = Math.round(sec);
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
    return `${m}:${String(r).padStart(2, "0")}`;
  }

  function formatBytes(b) {
    if (!b || b <= 0) return "";
    if (b >= 1048576) return `${(b / 1048576).toFixed(1)} MB`;
    return `${Math.round(b / 1024)} KB`;
  }

  function langLabel(code) {
    if (!code) return "Unspecified";
    return LANG_NAMES[code.toLowerCase()] || code.toUpperCase();
  }

  function modeLabel(mode) {
    if (mode === "orchestral") return "Orchestral";
    if (mode === "brass_band") return "Brass Band";
    if (mode === "combined_ensemble") return "Combined Parts";
    return "Standard";
  }

  function initials(name) {
    if (!name) return "𝄞";
    const parts = name.trim().split(/\s+/).filter(Boolean);
    if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
    return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
  }

  function avatarHtml(imageUrl, name, sizeCls = "") {
    const fallback = escHtml(initials(name));
    if (imageUrl) {
      return `<div class="avatar ${sizeCls}"><img src="${escHtml(imageUrl)}" alt="${escHtml(name || "")}" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove();this.parentNode.textContent='${fallback}'" /></div>`;
    }
    return `<div class="avatar ${sizeCls}" aria-hidden="true">${fallback}</div>`;
  }

  function assetUrl(song, ext) {
    const h = encodeURIComponent(song.hathi_dir);
    const s = encodeURIComponent(song.song_dir);
    return `${ASSET_BASE}/${h}/${s}/${s}.${ext}`;
  }

  function hathiEmbedUrl(hathitrustUrl, seq, viewMode) {
    if (!hathitrustUrl) return "";
    const clean = hathitrustUrl.split("?")[0];
    return `${clean}?urlappend=%3Bseq=${Math.max(1, seq)}%3Bui=embed%3Bview=${viewMode}`;
  }

  function hathiDirectUrl(hathitrustUrl, seq) {
    if (!hathitrustUrl) return "#";
    const clean = hathitrustUrl.split("?")[0];
    return `${clean}?urlappend=%3Bseq=${Math.max(1, seq)}`;
  }

  // ---------------------------------------------------------------------------
  // SQLite Boot (streams catalog.sqlite.gz -> DecompressionStream -> sql.js)
  // ---------------------------------------------------------------------------

  function setBoot(msg, pct) {
    $("boot-status").textContent = msg;
    $("boot-bar-fill").style.width = `${pct}%`;
  }

  async function fetchDbBytes() {
    const canGzip = typeof DecompressionStream !== "undefined";
    if (canGzip && CFG.dbUrlGz) {
      try {
        setBoot("Downloading compressed SQLite catalog…", 25);
        const resp = await fetch(CFG.dbUrlGz);
        if (resp.ok) {
          const cl = Number(resp.headers.get("content-length") || 0);
          setBoot(
            cl > 0
              ? `Decompressing catalog (${(cl / 1048576).toFixed(1)} MB) in browser…`
              : "Decompressing catalog in browser…",
            65
          );
          const ds = new DecompressionStream("gzip");
          const decompressed = resp.body.pipeThrough(ds);
          const buf = await new Response(decompressed).arrayBuffer();
          return new Uint8Array(buf);
        }
      } catch (e) {
        console.warn("Gzip catalog load failed, falling back to uncompressed SQLite:", e);
      }
    }
    setBoot("Downloading SQLite catalog…", 45);
    const resp = await fetch(CFG.dbUrlRaw || "data/catalog.sqlite");
    if (!resp.ok) throw new Error(`HTTP ${resp.status} loading catalog.sqlite`);
    return new Uint8Array(await resp.arrayBuffer());
  }

  function queryAll(sql, params = []) {
    const stmt = db.prepare(sql);
    stmt.bind(params);
    const out = [];
    while (stmt.step()) {
      out.push(stmt.getAsObject());
    }
    stmt.free();
    return out;
  }

  function queryOne(sql, params = []) {
    const rows = queryAll(sql, params);
    return rows.length ? rows[0] : null;
  }

  async function boot() {
    try {
      setBoot("Initializing WebAssembly SQLite engine…", 10);
      const SQL = await initSqlJs({
        locateFile: (file) => `vendor/${file}`,
      });
      const bytes = await fetchDbBytes();
      setBoot("Mounting database & warming indexes…", 88);
      db = new SQL.Database(bytes);

      // Load lightweight lookup maps for portraits, people & books (including stable URL keys)
      for (const row of queryAll("SELECT id, name, qid, dates, image_url, song_count FROM people")) {
        peopleById.set(row.id, row);
        if (row.qid) {
          personByQid.set(row.qid, row.id);
          if (row.image_url) portraitByQid.set(row.qid, row.image_url);
        }
        if (row.name && !personByNameLower.has(row.name.toLowerCase())) {
          personByNameLower.set(row.name.toLowerCase(), row.id);
        }
      }
      for (const b of queryAll("SELECT id, title, title_en, hathi_dir, hathitrust_id, hathitrust_url, publisher, pub_year, song_count FROM books")) {
        booksById.set(b.id, b);
        if (b.hathi_dir) bookByHathiDir.set(b.hathi_dir, b.id);
      }

      // Load curated playlists JSON and resolve rel_path -> song IDs in SQLite
      await loadPlaylists();

      // Hero & About modal stats (hydrated dynamically from SQLite)
      const st = queryOne(
        `SELECT COUNT(*) AS n_songs,
                SUM(duration_s) AS tot_dur,
                SUM(has_lrc) AS n_lrc,
                COUNT(DISTINCT book_id) AS n_books,
                SUM(CASE WHEN mode = 'combined_ensemble' THEN 1 ELSE 0 END) AS n_combined,
                MIN(collection_year) AS min_year,
                MAX(collection_year) AS max_year
         FROM songs`
      );
      const hrs = Math.round((st.tot_dur || 0) / 3600);
      const yearRange =
        st.min_year && st.max_year && st.min_year !== st.max_year
          ? `${st.min_year}–${st.max_year}`
          : String(st.max_year || "");
      $("hero-stats").textContent =
        `${st.n_songs.toLocaleString()} Synthesized Works · ${hrs.toLocaleString()} Hours`;
      document.title = `Public Domain Score Collection — ${st.n_songs.toLocaleString()} Synthesized Works`;
      if (yearRange) {
        if ($("about-badge-years")) $("about-badge-years").textContent = `Public Domain · ${yearRange}`;
        if ($("about-years-range")) $("about-years-range").textContent = yearRange;
      }
      if ($("about-badge-works")) $("about-badge-works").textContent = `${st.n_songs.toLocaleString()} Works`;
      if ($("about-count-works")) $("about-count-works").textContent = `${st.n_songs.toLocaleString()} pieces`;
      if ($("about-count-books")) $("about-count-books").textContent = `${st.n_books.toLocaleString()} volumes`;
      if ($("about-count-combined")) $("about-count-combined").textContent = Number(st.n_combined || 0).toLocaleString();

      renderFeaturedComposers();
      renderPlaylistsRibbon();
      bindEvents();
      applyStateFromUrl(false);
      setRibbonTab(state.personId && !state.playlistId ? "composers" : "playlists");
      refreshAll(false);

      // Handle deep link (#song=... or any filtered/searched URL), otherwise show About modal on startup
      let openedDeepLink = false;
      if (window.location.hash.startsWith("#song=")) {
        const rel = decodeURIComponent(window.location.hash.slice(6));
        const match = queryOne("SELECT id FROM songs WHERE rel_path = ?", [rel]);
        if (match) {
          openDetailModal(match.id);
          openedDeepLink = true;
        }
      }
      const isDirectLink =
        openedDeepLink ||
        hasActiveFilters() ||
        state.page > 1 ||
        state.sort !== "default" ||
        state.view !== "grid";

      setBoot("Ready!", 100);
      setTimeout(() => {
        $("boot-overlay").classList.add("hidden");
        if (!isDirectLink) {
          try {
            if (window.localStorage.getItem("pd_scores_hide_welcome") !== "1") {
              openAboutModal();
            }
          } catch {
            openAboutModal();
          }
        }
      }, 150);
    } catch (err) {
      console.error(err);
      $("boot-status").textContent = `Failed to load collection database: ${err.message}`;
    }
  }

  // ---------------------------------------------------------------------------
  // Curated Playlists & Featured Composers Ribbon
  // ---------------------------------------------------------------------------

  async function loadPlaylists() {
    playlists = [];
    playlistById = new Map();
    try {
      const resp = await fetch(CFG.playlistsUrl || "data/playlists.json");
      if (!resp.ok) return;
      const raw = await resp.json();
      if (!Array.isArray(raw)) return;
      for (const pl of raw) {
        const tracks = Array.isArray(pl.tracks) ? pl.tracks : [];
        if (!tracks.length) continue;
        const placeholders = tracks.map(() => "?").join(",");
        const found = queryAll(
          `SELECT id, rel_path, duration_s, has_lrc FROM songs WHERE rel_path IN (${placeholders})`,
          tracks
        );
        const byRel = new Map(found.map((r) => [r.rel_path, r]));
        const songIds = [];
        const trackPosById = new Map();
        let dur = 0;
        let lrc = 0;
        for (const rp of tracks) {
          const row = byRel.get(rp);
          if (!row) continue;
          songIds.push(row.id);
          trackPosById.set(row.id, songIds.length);
          dur += Number(row.duration_s || 0);
          if (row.has_lrc) lrc += 1;
        }
        if (!songIds.length) continue;
        const enriched = {
          ...pl,
          songIds,
          trackPosById,
          track_count: songIds.length,
          duration_s: dur,
          lrc_count: lrc,
        };
        playlists.push(enriched);
        playlistById.set(enriched.id, enriched);
      }
    } catch (err) {
      console.warn("Could not load curated playlists:", err);
    }
  }

  function setRibbonTab(tab) {
    activeRibbonTab = tab === "composers" ? "composers" : "playlists";
    const isPl = activeRibbonTab === "playlists";
    $("ribbon-tab-playlists").classList.toggle("active", isPl);
    $("ribbon-tab-playlists").setAttribute("aria-selected", String(isPl));
    $("ribbon-tab-composers").classList.toggle("active", !isPl);
    $("ribbon-tab-composers").setAttribute("aria-selected", String(!isPl));
    $("playlist-strip").hidden = !isPl;
    $("playlist-cat-bar").hidden = !isPl;
    $("composer-strip").hidden = isPl;
    $("composer-ribbon-hint").hidden = isPl;
  }

  function formatMins(sec) {
    if (!sec || !isFinite(sec)) return "";
    const mins = Math.round(sec / 60);
    if (mins >= 60) {
      const h = Math.floor(mins / 60);
      const m = mins % 60;
      return m ? `${h}h ${m}m` : `${h}h`;
    }
    return `${mins} min`;
  }

  function renderPlaylistsRibbon() {
    const cntEl = $("playlist-tab-count");
    if (cntEl) cntEl.textContent = playlists.length ? `(${playlists.length})` : "";

    const cats = ["All", ...new Set(playlists.map((p) => p.category).filter(Boolean))];
    $("playlist-cat-bar").innerHTML = cats
      .map(
        (cat) =>
          `<button class="playlist-cat-btn ${activePlaylistCategory === cat ? "active" : ""}" data-pl-cat="${escHtml(cat)}">${escHtml(cat)}</button>`
      )
      .join("");

    const visible =
      activePlaylistCategory === "All"
        ? playlists
        : playlists.filter((p) => p.category === activePlaylistCategory);

    $("playlist-strip").innerHTML = visible
      .map((pl) => {
        const isActive = state.playlistId === pl.id;
        const metaParts = [`${pl.track_count} tracks`, formatMins(pl.duration_s)];
        if (pl.lrc_count > 0) metaParts.push(`${pl.lrc_count} karaoke`);
        return `
        <button class="playlist-card ${isActive ? "active" : ""}" data-playlist-id="${escHtml(pl.id)}" title="${escHtml(pl.description || pl.title)}">
          <div class="playlist-card-cat">${escHtml(pl.category || "Playlist")}</div>
          <div class="playlist-card-title">${escHtml(pl.title)}</div>
          <div class="playlist-card-meta">${escHtml(metaParts.join(" · "))}</div>
        </button>`;
      })
      .join("");
  }

  function syncPlaylistStripActive() {
    for (const el of $("playlist-strip").querySelectorAll(".playlist-card")) {
      el.classList.toggle("active", state.playlistId === el.dataset.playlistId);
    }
  }

  function renderActivePlaylistBanner() {
    const banner = $("active-playlist-banner");
    const pl = state.playlistId ? playlistById.get(state.playlistId) : null;
    if (!pl) {
      banner.hidden = true;
      return;
    }
    banner.hidden = false;
    $("pl-banner-cat").textContent = pl.category || "Curated Playlist";
    const stats = [`${pl.track_count} tracks`, formatMins(pl.duration_s)];
    if (pl.lrc_count > 0) stats.push(`${pl.lrc_count} with karaoke lyrics`);
    $("pl-banner-stats").textContent = stats.join(" · ");
    $("pl-banner-title").textContent = pl.title;
    $("pl-banner-desc").textContent = pl.description || "";
  }

  function renderFeaturedComposers() {
    const featured = queryAll(
      `SELECT p.id, p.name, p.qid, p.image_url, p.song_count
       FROM people p
       WHERE p.image_url IS NOT NULL AND p.song_count >= 8
       ORDER BY p.song_count DESC
       LIMIT 80`
    );
    const strip = $("composer-strip");
    strip.innerHTML = featured
      .map(
        (p) => `
      <button class="composer-pill ${state.personId === p.id ? "active" : ""}" data-person-id="${p.id}" title="Filter works by ${escHtml(p.name)}">
        ${avatarHtml(p.image_url, p.name, "avatar-sm")}
        <div>
          <div class="composer-pill-name">${escHtml(p.name)}</div>
          <div class="composer-pill-cnt">${p.song_count.toLocaleString()} works</div>
        </div>
      </button>`
      )
      .join("");
  }

  function syncComposerStripActive() {
    for (const el of $("composer-strip").querySelectorAll(".composer-pill")) {
      const pid = Number(el.dataset.personId);
      el.classList.toggle("active", state.personId === pid);
    }
  }

  // ---------------------------------------------------------------------------
  // Dynamic SQL WHERE Builder (shared by results & every facet)
  // ---------------------------------------------------------------------------

  function buildWhere(omit = null) {
    const clauses = [];
    const params = [];

    const q = state.q.trim().toLowerCase();
    if (q) {
      const tokens = q.split(/\s+/).filter(Boolean).slice(0, 8);
      for (const tok of tokens) {
        clauses.push("s.search_text LIKE ?");
        params.push(`%${tok}%`);
      }
    }
    if (state.playlistId && omit !== "playlist") {
      const pl = playlistById.get(state.playlistId);
      if (pl && pl.songIds.length) {
        clauses.push(`s.id IN (${pl.songIds.map(() => "?").join(",")})`);
        params.push(...pl.songIds);
      }
    }
    if (state.onlyLrc && omit !== "lrc") {
      clauses.push("s.has_lrc = 1");
    }
    if (state.year && omit !== "year") {
      clauses.push("s.collection_year = ?");
      params.push(state.year);
    }
    if (state.kind && omit !== "kind") {
      clauses.push("s.kind = ?");
      params.push(state.kind);
    }
    if (state.mode && omit !== "mode") {
      clauses.push("s.mode = ?");
      params.push(state.mode);
    }
    if (state.language && omit !== "language") {
      clauses.push("s.language = ?");
      params.push(state.language);
    }
    if (state.keySig && omit !== "keySig") {
      clauses.push("s.key_sig = ?");
      params.push(state.keySig);
    }
    if (state.bookId && omit !== "bookId") {
      clauses.push("s.book_id = ?");
      params.push(state.bookId);
    }
    if (state.genre && omit !== "genre") {
      clauses.push("EXISTS (SELECT 1 FROM song_genres sg WHERE sg.song_id = s.id AND sg.genre = ?)");
      params.push(state.genre);
    }
    if (state.instrument && omit !== "instrument") {
      clauses.push("EXISTS (SELECT 1 FROM song_instruments si WHERE si.song_id = s.id AND si.instrument = ?)");
      params.push(state.instrument);
    }
    if (state.personId && omit !== "personId") {
      clauses.push("EXISTS (SELECT 1 FROM song_people sp WHERE sp.song_id = s.id AND sp.person_id = ?)");
      params.push(state.personId);
    }

    const sql = clauses.length ? `WHERE ${clauses.join(" AND ")}` : "";
    return { sql, params };
  }

  function getOrderBy() {
    switch (state.sort) {
      case "title_asc":
        return "ORDER BY LOWER(s.title) ASC, s.id ASC";
      case "title_desc":
        return "ORDER BY LOWER(s.title) DESC, s.id ASC";
      case "composer_asc":
        return "ORDER BY (s.primary_composer IS NULL), LOWER(s.primary_composer) ASC, LOWER(s.title) ASC";
      case "dur_desc":
        return "ORDER BY (s.duration_s IS NULL), s.duration_s DESC, s.id ASC";
      case "dur_asc":
        return "ORDER BY (s.duration_s IS NULL), s.duration_s ASC, s.id ASC";
      case "bpm_desc":
        return "ORDER BY (s.tempo_bpm IS NULL), s.tempo_bpm DESC, s.id ASC";
      case "bpm_asc":
        return "ORDER BY (s.tempo_bpm IS NULL), s.tempo_bpm ASC, s.id ASC";
      case "book_order":
        return "ORDER BY s.book_id ASC, s.song_order ASC, s.id ASC";
      default:
        if (state.playlistId) {
          const pl = playlistById.get(state.playlistId);
          if (pl && pl.songIds.length) {
            const whens = pl.songIds.map((id, idx) => `WHEN ${id} THEN ${idx}`).join(" ");
            return `ORDER BY CASE s.id ${whens} ELSE 999999 END`;
          }
        }
        // Featured default: pieces with composer portraits & synced lyrics surface gracefully, ordered by title
        return "ORDER BY (s.primary_composer_qid IS NULL), s.has_lrc DESC, LOWER(s.title) ASC";
    }
  }

  // ---------------------------------------------------------------------------
  // Shareable URL State Sync (query string for filters/sort/page + hash for modal song)
  // ---------------------------------------------------------------------------

  function buildUrlFromState() {
    const params = new URLSearchParams();
    const curAssets = new URLSearchParams(window.location.search).get("assets");
    if (curAssets) params.set("assets", curAssets);

    if (state.q.trim()) params.set("q", state.q.trim());
    if (state.playlistId) params.set("playlist", state.playlistId);
    if (state.onlyLrc) params.set("lyrics", "1");
    if (state.year) params.set("year", String(state.year));
    if (state.kind) params.set("kind", state.kind);
    if (state.mode) params.set("mode", state.mode);
    if (state.genre) params.set("genre", state.genre);
    if (state.instrument) params.set("instrument", state.instrument);
    if (state.language) params.set("lang", state.language);
    if (state.keySig) params.set("key", state.keySig);
    if (state.personId) {
      const p = peopleById.get(state.personId);
      if (p) params.set("person", p.qid || p.name);
    }
    if (state.bookId) {
      const b = booksById.get(state.bookId);
      if (b) params.set("book", b.hathi_dir);
    }
    if (state.sort && state.sort !== "default") params.set("sort", state.sort);
    if (state.view && state.view !== "grid") params.set("view", state.view);
    if (state.page > 1) params.set("page", String(state.page));

    const qs = params.toString();
    const hash = modalSong ? `#song=${encodeURIComponent(modalSong.rel_path)}` : "";
    return `${window.location.pathname}${qs ? "?" + qs : ""}${hash}`;
  }

  function syncUrlFromState(push = false) {
    if (isApplyingUrl) return;
    const nextUrl = buildUrlFromState();
    const curUrl = `${window.location.pathname}${window.location.search}${window.location.hash}`;
    if (nextUrl === curUrl) return;
    if (push) {
      window.history.pushState(null, "", nextUrl);
    } else {
      window.history.replaceState(null, "", nextUrl);
    }
  }

  function applyStateFromUrl(syncModal = true) {
    isApplyingUrl = true;
    try {
      const p = new URLSearchParams(window.location.search);
      state.q = p.get("q") || "";
      const plParam = p.get("playlist");
      state.playlistId = plParam && playlistById.has(plParam) ? plParam : null;
      state.onlyLrc = p.get("lyrics") === "1" || p.get("lyrics") === "true";
      const yrParam = parseInt(p.get("year") || "", 10);
      state.year = isFinite(yrParam) && yrParam > 0 ? yrParam : null;
      state.kind = p.get("kind") || null;
      state.mode = p.get("mode") || null;
      state.genre = p.get("genre") || null;
      state.instrument = p.get("instrument") || null;
      state.language = p.get("lang") || null;
      state.keySig = p.get("key") || null;

      const personParam = p.get("person");
      if (personParam) {
        state.personId =
          personByQid.get(personParam) ||
          personByNameLower.get(personParam.toLowerCase()) ||
          (peopleById.has(Number(personParam)) ? Number(personParam) : null);
      } else {
        state.personId = null;
      }

      const bookParam = p.get("book");
      if (bookParam) {
        state.bookId =
          bookByHathiDir.get(bookParam) ||
          (booksById.has(Number(bookParam)) ? Number(bookParam) : null);
      } else {
        state.bookId = null;
      }

      state.sort = p.get("sort") || "default";
      state.view = p.get("view") === "list" ? "list" : "grid";
      const pg = parseInt(p.get("page") || "1", 10);
      state.page = isFinite(pg) && pg >= 1 ? pg : 1;

      // Sync UI inputs to match parsed URL state
      $("search-input").value = state.q;
      $("search-clear").hidden = !state.q;
      $("filter-lrc").checked = state.onlyLrc;
      $("sort-select").value = state.sort;
      $("view-grid").classList.toggle("active", state.view === "grid");
      $("view-list").classList.toggle("active", state.view === "list");

      if (syncModal) {
        if (window.location.hash.startsWith("#song=")) {
          const rel = decodeURIComponent(window.location.hash.slice(6));
          if (!modalSong || modalSong.rel_path !== rel) {
            const match = queryOne("SELECT id FROM songs WHERE rel_path = ?", [rel]);
            if (match) openDetailModal(match.id);
          }
        } else if (modalSong) {
          closeDetailModal();
        }
      }
    } finally {
      isApplyingUrl = false;
    }
  }

  // ---------------------------------------------------------------------------
  // Refresh Results & Facets
  // ---------------------------------------------------------------------------

  function refreshAll(pushUrl = true) {
    renderActivePlaylistBanner();
    renderResults();
    renderFacets();
    renderActiveChips();
    syncComposerStripActive();
    syncPlaylistStripActive();
    syncUrlFromState(pushUrl);
  }

  function renderResults() {
    const { sql, params } = buildWhere();
    const countRow = queryOne(`SELECT COUNT(*) AS cnt FROM songs s ${sql}`, params);
    totalMatches = countRow ? countRow.cnt : 0;

    const activePl = state.playlistId ? playlistById.get(state.playlistId) : null;
    const effPageSize = activePl ? Math.max(PAGE_SIZE, activePl.songIds.length) : PAGE_SIZE;
    const totalPages = Math.max(1, Math.ceil(totalMatches / effPageSize));
    if (state.page > totalPages) state.page = totalPages;
    const offset = (state.page - 1) * effPageSize;

    currentRows = queryAll(
      `SELECT s.id, s.book_id, s.collection_year, s.hathi_dir, s.song_dir, s.rel_path, s.title, s.title_en,
              s.subtitle, s.opus, s.printed_page,
              s.kind, s.part, s.language, s.key_sig, s.tempo_bpm, s.mode, s.duration_s,
              s.has_lrc, s.primary_composer, s.primary_composer_qid, s.primary_genre,
              s.start_seq, b.title AS book_title, b.hathitrust_url
       FROM songs s
       JOIN books b ON b.id = s.book_id
       ${sql}
       ${getOrderBy()}
       LIMIT ? OFFSET ?`,
      [...params, effPageSize, offset]
    );

    $("result-count").textContent = `${totalMatches.toLocaleString()} ${totalMatches === 1 ? "piece" : "pieces"}`;

    const container = $("results-container");
    container.className = state.view === "list" ? "results-list" : "results-grid";

    if (!currentRows.length) {
      container.innerHTML = `
        <div class="empty-state">
          <h3>No matching scores found</h3>
          <p>Try clearing a filter or searching a different title, composer, or instrument.</p>
          <button class="btn btn-outline" id="empty-reset-btn">Reset all filters</button>
        </div>`;
      const btn = $("empty-reset-btn");
      if (btn) btn.addEventListener("click", resetAllFilters);
      $("pagination").innerHTML = "";
      return;
    }

    container.innerHTML = currentRows
      .map((s) => {
        const isPlaying = playingSong && playingSong.id === s.id;
        const imgUrl = s.primary_composer_qid ? portraitByQid.get(s.primary_composer_qid) : null;
        const playGlyph = isPlaying && !audioEl.paused ? "&#10074;&#10074;" : "&#9654;";
        const showEn = s.title_en && s.title_en.toLowerCase() !== s.title.toLowerCase();
        const playTitle = s.part ? `${s.title} (${s.part})` : s.title;
        const trackNum = activePl ? activePl.trackPosById.get(s.id) : null;
        return `
        <article class="song-card ${isPlaying ? "playing" : ""}" data-song-id="${s.id}">
          <div class="card-top">
            <button class="card-play" data-play-id="${s.id}" title="Play ${escHtml(playTitle)}">${playGlyph}</button>
            <div class="card-head-text">
              <h3 class="card-title">${trackNum ? `<span class="card-track-num">${trackNum}</span>` : ""}${escHtml(s.title)}</h3>
              ${showEn ? `<div class="card-title-en">${escHtml(s.title_en)}</div>` : ""}
              ${s.part ? `<div class="card-part" title="Part: ${escHtml(s.part)}"><span class="card-part-label">Part</span> ${escHtml(s.part)}</div>` : ""}
              <div class="card-composer">
                ${avatarHtml(imgUrl, s.primary_composer, "avatar-xs")}
                <span><strong>${escHtml(s.primary_composer || "Unknown / Traditional")}</strong></span>
              </div>
            </div>
          </div>
          <div class="card-book" title="${escHtml(s.book_title)}">${escHtml(s.book_title)}${s.printed_page ? ` · p. ${escHtml(s.printed_page)}` : ""}</div>
          <div class="card-badges">
            ${s.collection_year ? `<span class="badge">${escHtml(s.collection_year)}</span>` : ""}
            ${s.kind ? `<span class="badge">${escHtml(s.kind)}</span>` : ""}
            ${s.primary_genre && s.primary_genre !== s.kind ? `<span class="badge">${escHtml(s.primary_genre)}</span>` : ""}
            ${s.mode && s.mode !== "standard" ? `<span class="badge badge-orch">${escHtml(modeLabel(s.mode))}</span>` : ""}
            ${s.language ? `<span class="badge">${escHtml(langLabel(s.language))}</span>` : ""}
            ${s.key_sig ? `<span class="badge">${escHtml(s.key_sig)}</span>` : ""}
            ${s.has_lrc ? `<span class="badge badge-lrc">&#9834; Karaoke</span>` : ""}
            <span class="badge badge-dur">${formatDuration(s.duration_s)}</span>
          </div>
        </article>`;
      })
      .join("");

    renderPagination(totalPages);
  }

  function renderPagination(totalPages) {
    const nav = $("pagination");
    if (totalPages <= 1) {
      nav.innerHTML = "";
      return;
    }
    const p = state.page;
    const pages = new Set([1, totalPages, p, p - 1, p + 1, p - 2, p + 2]);
    const sorted = [...pages].filter((x) => x >= 1 && x <= totalPages).sort((a, b) => a - b);

    const parts = [];
    parts.push(`<button class="page-btn" data-page="${p - 1}" ${p <= 1 ? "disabled" : ""}>&#8592; Prev</button>`);
    let prev = 0;
    for (const num of sorted) {
      if (prev && num - prev > 1) parts.push(`<span class="facet-count">…</span>`);
      parts.push(`<button class="page-btn ${num === p ? "active" : ""}" data-page="${num}">${num}</button>`);
      prev = num;
    }
    parts.push(`<button class="page-btn" data-page="${p + 1}" ${p >= totalPages ? "disabled" : ""}>Next &#8594;</button>`);
    nav.innerHTML = parts.join("");
  }

  function renderFacetList(containerId, rows, activeVal, dataAttr, labelFn = (x) => x, avatarFn = null, moreKey = null, limit = 0) {
    const el = $(containerId);
    if (!rows.length) {
      el.innerHTML = `<div class="facet-count" style="padding:4px 7px;">No matching values</div>`;
      return;
    }
    const hasMore = Boolean(moreKey && limit > 0 && rows.length > limit);
    const visible = hasMore ? rows.slice(0, limit) : rows;
    let html = visible
      .map((r) => {
        const val = r.val;
        const isActive = String(activeVal) === String(val);
        const av = avatarFn ? avatarFn(r) : "";
        return `
        <button class="facet-item ${isActive ? "active" : ""}" data-${dataAttr}="${escHtml(val)}">
          ${av}
          <span class="facet-label" title="${escHtml(labelFn(val, r))}">${escHtml(labelFn(val, r))}</span>
          <span class="facet-count">${Number(r.cnt).toLocaleString()}</span>
        </button>`;
      })
      .join("");
    if (hasMore) {
      html += `<button class="facet-more-btn" data-facet-more="${escHtml(moreKey)}">Show more (showing ${visible.length})…</button>`;
    }
    el.innerHTML = html;
  }

  function renderFacets() {
    // Synced lyrics count
    const wLrc = buildWhere("lrc");
    const lrcRow = queryOne(
      `SELECT COUNT(*) AS cnt FROM songs s ${wLrc.sql ? wLrc.sql + " AND s.has_lrc = 1" : "WHERE s.has_lrc = 1"}`,
      wLrc.params
    );
    $("count-lrc").textContent = (lrcRow ? lrcRow.cnt : 0).toLocaleString();

    // Collection Year
    const wYear = buildWhere("year");
    const yearRows = queryAll(
      `SELECT s.collection_year AS val, COUNT(*) AS cnt FROM songs s ${wYear.sql} GROUP BY s.collection_year ORDER BY val DESC`,
      wYear.params
    );
    renderFacetList("facet-year", yearRows, state.year, "facet-year", (v) => String(v));

    // Kind
    const wKind = buildWhere("kind");
    const kindRows = queryAll(
      `SELECT s.kind AS val, COUNT(*) AS cnt FROM songs s ${wKind.sql} GROUP BY s.kind ORDER BY cnt DESC LIMIT 20`,
      wKind.params
    );
    renderFacetList("facet-kind", kindRows, state.kind, "facet-kind");

    // Mode
    const wMode = buildWhere("mode");
    const modeRows = queryAll(
      `SELECT s.mode AS val, COUNT(*) AS cnt FROM songs s ${wMode.sql} GROUP BY s.mode ORDER BY cnt DESC`,
      wMode.params
    );
    renderFacetList("facet-mode", modeRows, state.mode, "facet-mode", modeLabel);

    // People (with portraits + optional filter search)
    const wPeep = buildWhere("personId");
    const pFilter = state.peopleSearch.trim().toLowerCase();
    const pWhereExtra = pFilter ? " AND LOWER(p.name) LIKE ?" : "";
    const pParams = pFilter ? [...wPeep.params, `%${pFilter}%`] : wPeep.params;
    const pLim = state.facetLimits.people;
    const peepRows = queryAll(
      `SELECT p.id AS val, p.name, p.image_url, COUNT(DISTINCT sp.song_id) AS cnt
       FROM song_people sp
       JOIN songs s ON s.id = sp.song_id
       JOIN people p ON p.id = sp.person_id
       ${wPeep.sql ? wPeep.sql + pWhereExtra : pFilter ? "WHERE LOWER(p.name) LIKE ?" : ""}
       GROUP BY p.id
       ORDER BY cnt DESC
       LIMIT ?`,
      [...pParams, pLim + 1]
    );
    renderFacetList(
      "facet-people",
      peepRows,
      state.personId,
      "facet-person",
      (_v, r) => r.name,
      (r) => avatarHtml(r.image_url, r.name, "avatar-xs"),
      "people",
      pLim
    );

    // Genres
    const wGenre = buildWhere("genre");
    const gLim = state.facetLimits.genre;
    const genreRows = queryAll(
      `SELECT sg.genre AS val, COUNT(DISTINCT sg.song_id) AS cnt
       FROM song_genres sg
       JOIN songs s ON s.id = sg.song_id
       ${wGenre.sql}
       GROUP BY sg.genre
       ORDER BY cnt DESC
       LIMIT ?`,
      [...wGenre.params, gLim + 1]
    );
    renderFacetList("facet-genre", genreRows, state.genre, "facet-genre", (x) => x, null, "genre", gLim);

    // Instruments
    const wInst = buildWhere("instrument");
    const iFilter = state.instSearch.trim().toLowerCase();
    const iWhereExtra = iFilter ? " AND si.instrument LIKE ?" : "";
    const iParams = iFilter ? [...wInst.params, `%${iFilter}%`] : wInst.params;
    const iLim = state.facetLimits.instrument;
    const instRows = queryAll(
      `SELECT si.instrument AS val, COUNT(DISTINCT si.song_id) AS cnt
       FROM song_instruments si
       JOIN songs s ON s.id = si.song_id
       ${wInst.sql ? wInst.sql + iWhereExtra : iFilter ? "WHERE si.instrument LIKE ?" : ""}
       GROUP BY si.instrument
       ORDER BY cnt DESC
       LIMIT ?`,
      [...iParams, iLim + 1]
    );
    renderFacetList("facet-instrument", instRows, state.instrument, "facet-instrument", (x) => x, null, "instrument", iLim);

    // Language
    const wLang = buildWhere("language");
    const lLim = state.facetLimits.language;
    const langRows = queryAll(
      `SELECT s.language AS val, COUNT(*) AS cnt
       FROM songs s
       ${wLang.sql ? wLang.sql + " AND s.language IS NOT NULL" : "WHERE s.language IS NOT NULL"}
       GROUP BY s.language
       ORDER BY cnt DESC
       LIMIT ?`,
      [...wLang.params, lLim + 1]
    );
    renderFacetList("facet-language", langRows, state.language, "facet-language", langLabel, null, "language", lLim);

    // Key signature
    const wKey = buildWhere("keySig");
    const kLim = state.facetLimits.key;
    const keyRows = queryAll(
      `SELECT s.key_sig AS val, COUNT(*) AS cnt
       FROM songs s
       ${wKey.sql ? wKey.sql + " AND s.key_sig IS NOT NULL" : "WHERE s.key_sig IS NOT NULL"}
       GROUP BY s.key_sig
       ORDER BY cnt DESC
       LIMIT ?`,
      [...wKey.params, kLim + 1]
    );
    renderFacetList("facet-key", keyRows, state.keySig, "facet-key", (x) => x, null, "key", kLim);

    // Books / Volumes
    const wBook = buildWhere("bookId");
    const bFilter = state.bookSearch.trim().toLowerCase();
    const bExtra = bFilter ? " AND (LOWER(b.title) LIKE ? OR LOWER(b.hathi_dir) LIKE ?)" : "";
    const bParams = bFilter ? [...wBook.params, `%${bFilter}%`, `%${bFilter}%`] : wBook.params;
    const bLim = state.facetLimits.book;
    const bookRows = queryAll(
      `SELECT b.id AS val, b.title, COUNT(s.id) AS cnt
       FROM songs s
       JOIN books b ON b.id = s.book_id
       ${wBook.sql ? wBook.sql + bExtra : bFilter ? "WHERE (LOWER(b.title) LIKE ? OR LOWER(b.hathi_dir) LIKE ?)" : ""}
       GROUP BY b.id
       ORDER BY cnt DESC
       LIMIT ?`,
      [...bParams, bLim + 1]
    );
    renderFacetList("facet-book", bookRows, state.bookId, "facet-book", (_v, r) => r.title, null, "book", bLim);
  }

  function renderActiveChips() {
    const chips = [];
    if (state.playlistId) {
      const pl = playlistById.get(state.playlistId);
      chips.push({ k: "playlistId", label: `Playlist: ${pl ? pl.title : state.playlistId}` });
    }
    if (state.q.trim()) chips.push({ k: "q", label: `Search: “${state.q.trim()}”` });
    if (state.onlyLrc) chips.push({ k: "onlyLrc", label: "Karaoke Lyrics Only" });
    if (state.year) chips.push({ k: "year", label: `Year: ${state.year}` });
    if (state.kind) chips.push({ k: "kind", label: `Kind: ${state.kind}` });
    if (state.mode) chips.push({ k: "mode", label: `Layout: ${modeLabel(state.mode)}` });
    if (state.genre) chips.push({ k: "genre", label: `Genre: ${state.genre}` });
    if (state.instrument) chips.push({ k: "instrument", label: `Instrument: ${state.instrument}` });
    if (state.language) chips.push({ k: "language", label: `Language: ${langLabel(state.language)}` });
    if (state.keySig) chips.push({ k: "keySig", label: `Key: ${state.keySig}` });
    if (state.personId) {
      const p = peopleById.get(state.personId);
      chips.push({ k: "personId", label: `Person: ${p ? p.name : state.personId}` });
    }
    if (state.bookId) {
      const b = booksById.get(state.bookId);
      chips.push({ k: "bookId", label: `Volume: ${b ? b.title.slice(0, 36) : state.bookId}` });
    }

    $("btn-reset-all").hidden = chips.length === 0;
    $("active-chips").innerHTML = chips
      .map(
        (c) => `<span class="chip">${escHtml(c.label)} <button data-clear-chip="${c.k}" title="Remove filter">&times;</button></span>`
      )
      .join("");
  }

  function resetAllFilters() {
    state.q = "";
    state.playlistId = null;
    state.year = null;
    state.kind = null;
    state.mode = null;
    state.genre = null;
    state.instrument = null;
    state.personId = null;
    state.language = null;
    state.keySig = null;
    state.bookId = null;
    state.onlyLrc = false;
    state.page = 1;
    $("search-input").value = "";
    $("search-clear").hidden = true;
    $("filter-lrc").checked = false;
    refreshAll();
  }

  // ---------------------------------------------------------------------------
  // Song Detail Modal + Embedded HathiTrust Viewer
  // ---------------------------------------------------------------------------

  function loadSongFull(songId) {
    const song = queryOne(
      `SELECT s.*, b.title AS book_title, b.title_en AS book_title_en, b.publisher AS book_publisher,
              b.pub_year AS book_year, b.hathitrust_id, b.hathitrust_url, b.score_form, b.song_count AS book_song_count
       FROM songs s
       JOIN books b ON b.id = s.book_id
       WHERE s.id = ?`,
      [songId]
    );
    if (!song) return null;

    song.people = queryAll(
      `SELECT p.*, sp.role
       FROM song_people sp
       JOIN people p ON p.id = sp.person_id
       WHERE sp.song_id = ?
       ORDER BY CASE sp.role WHEN 'composer' THEN 1 WHEN 'lyricist' THEN 2 WHEN 'arranger' THEN 3 ELSE 4 END, p.name`,
      [songId]
    );
    song.genres = queryAll("SELECT genre FROM song_genres WHERE song_id = ? ORDER BY genre", [songId]).map((r) => r.genre);
    song.instruments = queryAll("SELECT instrument FROM song_instruments WHERE song_id = ? ORDER BY instrument", [songId]).map(
      (r) => r.instrument
    );
    song.subjects = queryAll("SELECT subject FROM song_subjects WHERE song_id = ? ORDER BY subject", [songId]).map(
      (r) => r.subject
    );
    song.parentWork = song.parent_work_qid
      ? queryOne("SELECT * FROM wikidata_works WHERE qid = ?", [song.parent_work_qid])
      : null;
    song.siblingParts = song.part
      ? queryAll(
          `SELECT id, part, mode, duration_s, has_lrc, printed_page, start_seq
           FROM songs
           WHERE book_id = ? AND LOWER(title) = LOWER(?) AND part IS NOT NULL AND part != ''
           ORDER BY CASE WHEN mode = 'combined_ensemble' THEN 0 ELSE 1 END, song_dir`,
          [song.book_id, song.title]
        )
      : [];
    return song;
  }

  function updateHathiIframe() {
    if (!modalSong || !modalSong.hathitrust_url) return;
    $("viewer-page-label").textContent =
      `Seq ${modalSeq}` + (modalSong.printed_page ? ` · p. ${modalSong.printed_page}` : "") +
      (modalSong.pdf_pages ? ` (PDF pp. ${modalSong.pdf_pages})` : "");
    $("viewer-ext-link").href = hathiDirectUrl(modalSong.hathitrust_url, modalSeq);
    $("viewer-1up").classList.toggle("active", modalViewMode === "1up");
    $("viewer-2up").classList.toggle("active", modalViewMode === "2up");
    if (modalViewerTab === "hathi") {
      $("hathi-iframe").src = hathiEmbedUrl(modalSong.hathitrust_url, modalSeq, modalViewMode);
    }
  }

  function setViewerTab(tab) {
    modalViewerTab = tab;
    const isScore = tab === "score";
    $("tab-score").classList.toggle("active", isScore);
    $("tab-score").setAttribute("aria-selected", String(isScore));
    $("tab-hathi").classList.toggle("active", !isScore);
    $("tab-hathi").setAttribute("aria-selected", String(!isScore));
    $("osmd-pane").hidden = !isScore;
    $("osmd-controls").hidden = !isScore;
    $("hathi-pane").hidden = isScore;
    $("hathi-controls").hidden = isScore;
    $("viewer-footnote").innerHTML = isScore
      ? "Generated from the public-domain OMR MusicXML file. Click <strong>HathiTrust &#8599;</strong> above to view the original scanned pages on HathiTrust."
      : "Score scans are linked via official HathiTrust embedding. If HathiTrust's bot check blocks the frame, click <strong>HathiTrust &#8599;</strong> above to view directly on HathiTrust.";

    if (isScore) {
      if (modalSong && osmdRenderedSongId !== modalSong.id) {
        renderOsmdScore(modalSong, false);
      }
    } else {
      updateHathiIframe();
    }
  }

  function sanitizeMusicXmlForOsmd(xmlText, stripGrace = false) {
    try {
      const parser = new DOMParser();
      const doc = parser.parseFromString(xmlText, "application/xml");
      if (doc.querySelector("parsererror")) return xmlText;

      const parts = Array.from(doc.querySelectorAll("score-partwise > part"));
      if (!parts.length) return xmlText;

      // 1. Clean problematic OMR artifacts inside each part (grace notes with lyrics/missing main note,
      //    zero durations, invalid time-modifications, invalid time signatures)
      let maxMeasures = 0;
      for (const part of parts) {
        const measures = Array.from(part.children).filter((el) => el.tagName === "measure");
        if (measures.length > maxMeasures) maxMeasures = measures.length;

        let activeDivisions = 10080;
        for (const m of measures) {
          const divEl = m.querySelector("attributes > divisions");
          if (divEl) {
            const dVal = parseInt(divEl.textContent, 10);
            if (isFinite(dVal) && dVal > 0) activeDivisions = dVal;
          }

          // Fix invalid <time> elements
          for (const tEl of Array.from(m.querySelectorAll("attributes > time"))) {
            const b = tEl.querySelector("beats");
            const bt = tEl.querySelector("beat-type");
            if (!b || !bt || !(parseInt(b.textContent, 10) > 0) || !(parseInt(bt.textContent, 10) > 0)) {
              tEl.remove();
            }
          }

          // Clean notes inside this measure & deduplicate overlapping multi-voice/chord lyrics
          const notes = Array.from(m.children).filter((el) => el.tagName === "note");
          let lyricVoiceInMeasure = null;
          for (let i = 0; i < notes.length; i++) {
            const n = notes[i];
            const isGrace = Boolean(n.querySelector("grace"));
            const isChord = Boolean(n.querySelector("chord"));
            const vName = (n.querySelector("voice")?.textContent || "1").trim();

            if (isGrace) {
              // Remove lyrics attached to grace notes (crashes OSMD/VexFlow)
              for (const lyr of Array.from(n.querySelectorAll("lyric"))) lyr.remove();
              const hasFollowingMain = notes.slice(i + 1).some((x) => !x.querySelector("grace"));
              if (stripGrace || !hasFollowingMain) {
                n.remove();
                continue;
              }
              const ty = n.querySelector("type");
              if (ty && !["eighth", "16th", "32nd", "64th"].includes((ty.textContent || "").trim())) {
                ty.textContent = "eighth";
              }
              continue;
            }

            // Prevent two simultaneous voices or chord notes on the same staff from printing
            // lyrics directly on top of each other at the exact same X/Y coordinate
            const lyrs = Array.from(n.querySelectorAll("lyric"));
            if (lyrs.length) {
              if (isChord) {
                for (const lyr of lyrs) lyr.remove();
              } else if (lyricVoiceInMeasure === null) {
                lyricVoiceInMeasure = vName;
                // Ensure multiple <lyric> elements on the same note have distinct verse numbers (1, 2, ...)
                const usedNums = new Set();
                for (const lyr of lyrs) {
                  let num = (lyr.getAttribute("number") || "1").trim();
                  while (usedNums.has(num)) num = String(parseInt(num, 10) + 1 || usedNums.size + 1);
                  usedNums.add(num);
                  lyr.setAttribute("number", num);
                }
              } else if (vName !== lyricVoiceInMeasure) {
                for (const lyr of lyrs) lyr.remove();
              }
            }

            // Ensure non-grace notes have positive duration
            const durEl = n.querySelector("duration");
            if (!durEl || !(parseInt(durEl.textContent, 10) > 0)) {
              if (!durEl) {
                const nd = doc.createElement("duration");
                nd.textContent = String(activeDivisions);
                n.appendChild(nd);
              } else {
                durEl.textContent = String(activeDivisions);
              }
            }

            // Fix invalid <time-modification> (0 actual/normal notes -> denominator crash)
            const tm = n.querySelector("time-modification");
            if (tm) {
              const an = parseInt(tm.querySelector("actual-notes")?.textContent || "0", 10);
              const nn = parseInt(tm.querySelector("normal-notes")?.textContent || "0", 10);
              if (!(an > 0) || !(nn > 0)) {
                tm.remove();
              } else if (stripGrace) {
                // On strict retry, also drop malformed tuplets that confuse VexFlow ticks
                tm.remove();
              }
            }
          }
        }
      }

      // 2. Pad shorter parts to maxMeasures with whole-measure rests so OSMD never indexes undefined measures
      for (const part of parts) {
        const measures = Array.from(part.children).filter((el) => el.tagName === "measure");
        if (measures.length >= maxMeasures) continue;
        const firstDiv = part.querySelector("measure > attributes > divisions");
        const divVal = firstDiv && parseInt(firstDiv.textContent, 10) > 0 ? parseInt(firstDiv.textContent, 10) : 10080;
        const barDur = String(divVal * 4);
        for (let num = measures.length + 1; num <= maxMeasures; num++) {
          const nm = doc.createElement("measure");
          nm.setAttribute("number", String(num));
          const n = doc.createElement("note");
          const rest = doc.createElement("rest");
          rest.setAttribute("measure", "yes");
          const dur = doc.createElement("duration");
          dur.textContent = barDur;
          const voice = doc.createElement("voice");
          voice.textContent = "1";
          n.appendChild(rest);
          n.appendChild(dur);
          n.appendChild(voice);
          nm.appendChild(n);
          part.appendChild(nm);
        }
      }

      return new XMLSerializer().serializeToString(doc);
    } catch {
      return xmlText;
    }
  }

  async function renderOsmdScore(song, forceLarge = false) {
    const token = ++osmdLoadToken;
    const statusEl = $("osmd-status");
    const containerEl = $("osmd-container");
    $("osmd-pane").scrollTop = 0;

    if (typeof window.opensheetmusicdisplay === "undefined") {
      containerEl.innerHTML = "";
      statusEl.hidden = false;
      statusEl.textContent = "Sheet music renderer is still loading—please try again in a moment.";
      return;
    }

    // Guard against huge multi-megabyte orchestral/opera XMLs freezing the tab unexpectedly
    if (!forceLarge && song.xml_bytes && song.xml_bytes > 1200000) {
      containerEl.innerHTML = "";
      statusEl.hidden = false;
      statusEl.innerHTML = `
        <div><strong>Large MusicXML score (${formatBytes(song.xml_bytes)})</strong></div>
        <div>Rendering very long orchestral/opera scores in the browser can take several seconds.</div>
        <button id="osmd-force-btn" class="btn btn-sm btn-accent">Render Sheet Music Anyway</button>
      `;
      const btn = $("osmd-force-btn");
      if (btn) btn.addEventListener("click", () => renderOsmdScore(song, true));
      return;
    }

    containerEl.innerHTML = "";
    statusEl.hidden = false;
    statusEl.textContent = "Rendering MusicXML sheet music…";

    try {
      const resp = await fetch(assetUrl(song, "musicxml"));
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const rawXml = await resp.text();
      if (token !== osmdLoadToken) return;

      const osmdOpts = {
        autoResize: true,
        backend: "svg",
        drawingParameters: "default",
        drawTitle: false,
        drawSubtitle: false,
        drawComposer: false,
        drawCredits: false,
        drawPartNames: true,
        drawLyricist: false,
        drawMetronomeMarks: true,
      };

      async function tryRender(xmlStr) {
        containerEl.innerHTML = "";
        osmdInstance = new window.opensheetmusicdisplay.OpenSheetMusicDisplay(containerEl, osmdOpts);
        await osmdInstance.load(xmlStr);
        if (token !== osmdLoadToken) return false;
        if (osmdInstance.EngravingRules) {
          osmdInstance.EngravingRules.PageTopMargin = 2.0;
          osmdInstance.EngravingRules.PageLeftMargin = 2.5;
          osmdInstance.EngravingRules.PageRightMargin = 2.5;
          osmdInstance.EngravingRules.LyricsYMarginToBottomOfLine = 0.8;
        }
        osmdInstance.Zoom = osmdZoom;
        $("osmd-zoom-label").textContent = `${Math.round(osmdZoom * 100)}%`;
        osmdInstance.render();
        return true;
      }

      try {
        const cleaned = sanitizeMusicXmlForOsmd(rawXml, false);
        const ok = await tryRender(cleaned);
        if (!ok) return;
      } catch (firstErr) {
        if (token !== osmdLoadToken) return;
        console.warn("OSMD initial pass failed, retrying with strict OMR cleanup:", firstErr);
        const strictCleaned = sanitizeMusicXmlForOsmd(rawXml, true);
        const ok = await tryRender(strictCleaned);
        if (!ok) return;
      }

      statusEl.hidden = true;
      osmdRenderedSongId = song.id;
    } catch (err) {
      if (token !== osmdLoadToken) return;
      console.warn("OSMD render failed:", err);
      containerEl.innerHTML = "";
      statusEl.hidden = false;
      statusEl.innerHTML = `
        <div>Could not render this MusicXML automatically (${escHtml(err.message)}).</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;justify-content:center;">
          <a class="btn btn-sm btn-outline" href="${escHtml(assetUrl(song, "musicxml"))}" download>&#8595; Download MusicXML</a>
          <a class="btn btn-sm btn-accent" href="${escHtml(hathiDirectUrl(song.hathitrust_url, modalSeq))}" target="_blank" rel="noopener">Open Original on HathiTrust &#8599;</a>
        </div>`;
    }
  }

  async function openDetailModal(songId, pushHistory = false) {
    const song = loadSongFull(songId);
    if (!song) return;
    modalSong = song;
    modalSeq = song.start_seq || 1;
    syncUrlFromState(pushHistory);

    $("detail-title").textContent = song.title;
    const subParts = [];
    if (song.title_en && song.title_en.toLowerCase() !== song.title.toLowerCase()) subParts.push(song.title_en);
    if (song.subtitle) subParts.push(song.subtitle);
    if (song.identified_as && !subParts.length) subParts.push(song.identified_as);
    $("detail-subtitle").textContent = subParts.join(" — ");

    // Badges
    const badges = [];
    if (song.collection_year) badges.push(`<span class="badge">${escHtml(song.collection_year)}</span>`);
    if (song.kind) badges.push(`<span class="badge">${escHtml(song.kind)}</span>`);
    if (song.part) badges.push(`<span class="badge badge-part">Part: ${escHtml(song.part)}</span>`);
    if (song.mode && song.mode !== "standard") badges.push(`<span class="badge badge-orch">${escHtml(modeLabel(song.mode))}</span>`);
    if (song.has_lrc) badges.push(`<span class="badge badge-lrc">&#9834; Synced Lyrics</span>`);
    if (song.opus) badges.push(`<span class="badge">${escHtml(song.opus)}</span>`);
    if (song.catalogue_number) badges.push(`<span class="badge">${escHtml(song.catalogue_number)}</span>`);
    $("detail-badges").innerHTML = badges.join("");

    // First line (hide on solo instrumental parts like Cello/Flute/Banjo that don't carry lyrics)
    const NON_SOLO_PARTS = new Set(["", "score", "full score", "vocal score", "piano score", "condensed score", "short score", "voices", "women's voices", "men's voices", "choir", "chorus"]);
    const partLow = (song.part || "").trim().toLowerCase();
    const isInstrumentalPart = Boolean(partLow && !NON_SOLO_PARTS.has(partLow));
    if (song.text_first_line && (!isInstrumentalPart || song.has_lrc)) {
      $("detail-first-line").innerHTML = `<span class="first-line-label">First line:</span> “${escHtml(song.text_first_line)}”`;
      $("detail-first-line").hidden = false;
    } else {
      $("detail-first-line").hidden = true;
    }

    // Sibling parts switcher (when the same work has multiple parts in this volume)
    const partsSec = $("detail-parts-section");
    if (song.siblingParts && song.siblingParts.length > 1) {
      partsSec.hidden = false;
      $("detail-parts-heading").textContent = `Parts in This Edition (${song.siblingParts.length})`;
      const partNameCounts = new Map();
      for (const sp of song.siblingParts) {
        partNameCounts.set(sp.part, (partNameCounts.get(sp.part) || 0) + 1);
      }
      $("detail-parts").innerHTML = song.siblingParts
        .map((sp) => {
          const isCur = sp.id === song.id;
          const dup = (partNameCounts.get(sp.part) || 0) > 1;
          const pageSuffix = dup ? ` (p. ${sp.printed_page || sp.start_seq || "?"})` : "";
          const lrcMark = sp.has_lrc ? " &#9834;" : "";
          return `<button class="part-switch-btn ${isCur ? "active" : ""}" data-switch-part="${sp.id}" ${isCur ? 'aria-current="true"' : ""}>${escHtml(sp.part + pageSuffix)}${lrcMark} <span class="part-switch-dur">${formatDuration(sp.duration_s)}</span></button>`;
        })
        .join("");
    } else {
      partsSec.hidden = true;
    }

    // Play button sync
    syncDetailPlayBtn();

    // Contributors
    const pSec = $("detail-people-section");
    if (song.people.length) {
      pSec.hidden = false;
      $("detail-people").innerHTML = song.people
        .map(
          (p) => `
        <div class="person-card">
          ${avatarHtml(p.image_url, p.name, "avatar-lg")}
          <div class="person-info">
            <div class="person-name-row">
              <span class="person-name">${escHtml(p.name)}</span>
              <span class="person-role">${escHtml(p.role)}</span>
              ${p.dates ? `<span class="person-dates">(${escHtml(p.dates)})</span>` : ""}
            </div>
            ${p.description ? `<p class="person-desc">${escHtml(p.description)}</p>` : ""}
            <div class="person-links">
              <button data-jump-person="${p.id}">Filter ${p.song_count.toLocaleString()} works in collection</button>
              ${p.wikipedia_url ? `<a href="${escHtml(p.wikipedia_url)}" target="_blank" rel="noopener">Wikipedia &#8599;</a>` : ""}
              ${p.wikidata_url ? `<a href="${escHtml(p.wikidata_url)}" target="_blank" rel="noopener">Wikidata (${escHtml(p.qid)}) &#8599;</a>` : ""}
            </div>
          </div>
        </div>`
        )
        .join("");
    } else {
      pSec.hidden = true;
    }

    // Parent Work
    const pwSec = $("detail-parent-section");
    if (song.parent_work_title || song.parentWork) {
      pwSec.hidden = false;
      const pw = song.parentWork || {};
      const title = song.parent_work_title || pw.label || "";
      $("detail-parent").innerHTML = `
        <strong>${escHtml(title)}</strong>${song.parent_work_year ? ` (${song.parent_work_year})` : ""}
        ${pw.description ? `<div class="person-desc" style="margin-top:3px;">${escHtml(pw.description)}</div>` : ""}
        <div class="person-links" style="margin-top:5px;">
          ${pw.wikipedia_url ? `<a href="${escHtml(pw.wikipedia_url)}" target="_blank" rel="noopener">Wikipedia &#8599;</a>` : ""}
          ${pw.wikidata_url ? `<a href="${escHtml(pw.wikidata_url)}" target="_blank" rel="noopener">Wikidata (${escHtml(pw.qid)}) &#8599;</a>` : ""}
        </div>`;
    } else {
      pwSec.hidden = true;
    }

    // Meta grid
    let synthList = "";
    if (song.synth_instruments) {
      try {
        synthList = JSON.parse(song.synth_instruments).join(", ");
      } catch {
        synthList = song.synth_instruments;
      }
    }
    const cells = [
      ["Duration", formatDuration(song.duration_s)],
      ["Tempo", song.tempo_text ? `${song.tempo_text}${song.tempo_bpm ? ` (~${Math.round(song.tempo_bpm)} BPM)` : ""}` : song.tempo_bpm ? `${Math.round(song.tempo_bpm)} BPM` : "—"],
      ["Key", song.key_sig || "—"],
      ["Time Signature", song.time_sig || "—"],
      ["Language", langLabel(song.language)],
      ["Pages", `${song.page_count || 1} page(s)${song.pdf_pages ? ` (pp. ${song.pdf_pages})` : ""}`],
      ["Hymn Tune", song.hymn_tune || "—"],
      ["Synthesized Parts", synthList || "—"],
    ].filter(([_k, v]) => v && v !== "—");

    $("detail-meta-grid").innerHTML = cells
      .map(([k, v]) => `<div class="meta-cell"><dt>${escHtml(k)}</dt><dd>${escHtml(v)}</dd></div>`)
      .join("");

    // Tags
    const tags = [];
    for (const g of song.genres) tags.push(`<button class="tag-btn" data-jump-genre="${escHtml(g)}">Genre: ${escHtml(g)}</button>`);
    for (const i of song.instruments) tags.push(`<button class="tag-btn" data-jump-inst="${escHtml(i)}">Inst: ${escHtml(i)}</button>`);
    for (const sub of song.subjects) tags.push(`<span class="badge">${escHtml(sub)}</span>`);
    $("detail-tags-section").hidden = tags.length === 0;
    $("detail-tags").innerHTML = tags.join("");

    // Source Volume
    $("detail-book").innerHTML = `
      <div><strong>${escHtml(song.book_title)}</strong></div>
      <div class="person-desc" style="margin-top:3px;">
        ${[song.book_publisher, song.book_year || song.collection_year, song.score_form].filter(Boolean).map(escHtml).join(" · ")}
      </div>
      <div class="person-links" style="margin-top:6px;">
        <button data-jump-book="${song.book_id}">Browse all ${song.book_song_count.toLocaleString()} pieces in this volume</button>
        ${song.hathitrust_url ? `<a href="${escHtml(hathiDirectUrl(song.hathitrust_url, modalSeq))}" target="_blank" rel="noopener">View on HathiTrust &#8599;</a>` : ""}
      </div>`;

    // Public-domain asset downloads
    const dls = [
      `<a class="btn btn-sm btn-outline" href="${escHtml(assetUrl(song, "mp3"))}" download>&#8595; MP3 (${formatBytes(song.mp3_bytes)})</a>`,
      `<a class="btn btn-sm btn-outline" href="${escHtml(assetUrl(song, "mid"))}" download>&#8595; MIDI (${formatBytes(song.mid_bytes)})</a>`,
      `<a class="btn btn-sm btn-outline" href="${escHtml(assetUrl(song, "musicxml"))}" download>&#8595; MusicXML (${formatBytes(song.xml_bytes)})</a>`,
    ];
    if (song.has_lrc) {
      dls.push(`<a class="btn btn-sm btn-outline" href="${escHtml(assetUrl(song, "lrc"))}" download>&#8595; Synced LRC</a>`);
    }
    $("detail-downloads").innerHTML = dls.join("");

    // Karaoke Lyrics inside modal
    const lyrSec = $("detail-lyrics-section");
    if (song.has_lrc) {
      lyrSec.hidden = false;
      $("detail-lyrics-box").innerHTML = `<div class="karaoke-line">Loading synced lyrics…</div>`;
      const parsed = await fetchLrc(song);
      if (modalSong && modalSong.id === song.id) {
        if (parsed.length) {
          renderKaraokeBox($("detail-lyrics-box"), parsed, song.id);
          if (playingSong && playingSong.id === song.id) {
            syncKaraokeHighlight(audioEl.currentTime, true);
          }
        } else {
          lyrSec.hidden = true;
        }
      }
    } else {
      lyrSec.hidden = true;
    }

    // Open modal first so OSMD measures real container width when rendering
    $("detail-modal").hidden = false;
    document.body.style.overflow = "hidden";
    const infoPane = document.querySelector(".detail-info");
    if (infoPane) infoPane.scrollTop = 0;
    syncDetailPlayerBar();

    // Update HathiTrust metadata/links and render active viewer tab (default: Rendered Score)
    osmdRenderedSongId = null;
    updateHathiIframe();
    setViewerTab(modalViewerTab);
  }

  function openAboutModal() {
    const chk = $("about-dont-show");
    if (chk) {
      try {
        chk.checked = window.localStorage.getItem("pd_scores_hide_welcome") === "1";
      } catch {
        chk.checked = false;
      }
    }
    $("about-modal").hidden = false;
    document.body.style.overflow = "hidden";
  }

  function closeAboutModal() {
    const chk = $("about-dont-show");
    if (chk) {
      try {
        if (chk.checked) window.localStorage.setItem("pd_scores_hide_welcome", "1");
        else window.localStorage.removeItem("pd_scores_hide_welcome");
      } catch {
        // ignore storage restrictions
      }
    }
    $("about-modal").hidden = true;
    if ($("detail-modal").hidden) {
      document.body.style.overflow = "";
    }
  }

  function closeDetailModal() {
    osmdLoadToken += 1;
    osmdRenderedSongId = null;
    $("detail-modal").hidden = true;
    $("hathi-iframe").src = "about:blank";
    $("osmd-container").innerHTML = "";
    document.body.style.overflow = "";
    modalSong = null;
    syncUrlFromState(false);
  }

  function syncDetailPlayBtn() {
    if (!modalSong) return;
    const isPlayingThis = playingSong && playingSong.id === modalSong.id && !audioEl.paused;
    $("detail-play-btn").innerHTML = isPlayingThis ? "&#10074;&#10074;" : "&#9654;";
    syncDetailPlayerBar();
  }

  function syncDetailPlayerBar() {
    if (!modalSong) return;
    const isThis = playingSong && playingSong.id === modalSong.id;
    const dur = (isThis && isFinite(audioEl.duration) && audioEl.duration > 0 ? audioEl.duration : modalSong.duration_s) || 0;
    const cur = isThis ? (audioEl.currentTime || 0) : 0;
    $("detail-time-cur").textContent = formatDuration(cur);
    $("detail-time-dur").textContent = formatDuration(dur);
    $("detail-seek").value = dur > 0 ? ((cur / dur) * 100).toFixed(2) : 0;
    $("detail-live-lyric").textContent =
      isThis && activeLyricIdx >= 0 && playingLyrics[activeLyricIdx]
        ? `♪ ${playingLyrics[activeLyricIdx].text}`
        : "";
  }

  // ---------------------------------------------------------------------------
  // Audio Playback + Real-Time Karaoke LRC Engine
  // ---------------------------------------------------------------------------

  const lrcCache = new Map();

  function parseLrc(raw) {
    const lines = [];
    const re = /\[(\d{1,2}):(\d{2}(?:\.\d{1,3})?)\](.*)/;
    for (const row of raw.split(/\r?\n/)) {
      const m = re.exec(row);
      if (!m) continue;
      const mins = parseInt(m[1], 10);
      const secs = parseFloat(m[2]);
      const text = m[3].trim();
      if (!text) continue;
      lines.push({ time: mins * 60 + secs, text });
    }
    lines.sort((a, b) => a.time - b.time);
    return lines;
  }

  async function fetchLrc(song) {
    if (!song.has_lrc) return [];
    if (lrcCache.has(song.id)) return lrcCache.get(song.id);
    try {
      const resp = await fetch(assetUrl(song, "lrc"));
      if (!resp.ok) return [];
      const parsed = parseLrc(await resp.text());
      lrcCache.set(song.id, parsed);
      return parsed;
    } catch {
      return [];
    }
  }

  function renderKaraokeBox(boxEl, lines, songId) {
    if (!lines.length) {
      boxEl.innerHTML = `<div class="karaoke-line">No timestamped lyrics found for this piece.</div>`;
      return;
    }
    boxEl.innerHTML = lines
      .map(
        (ln, idx) => `
      <div class="karaoke-line" data-lyric-idx="${idx}" data-lyric-time="${ln.time}" data-lyric-song="${songId}">
        <span class="karaoke-ts">${formatDuration(ln.time)}</span>
        <span class="karaoke-txt">${escHtml(ln.text)}</span>
      </div>`
      )
      .join("");
  }

  function syncKaraokeHighlight(curSec, force = false) {
    if (!playingSong || !playingLyrics.length) {
      $("player-live-lyric").textContent = "";
      if (modalSong && playingSong && modalSong.id === playingSong.id) {
        $("detail-live-lyric").textContent = "";
      }
      return;
    }
    // Find latest lyric line with time <= curSec + 0.15s lead
    let idx = -1;
    for (let i = 0; i < playingLyrics.length; i++) {
      if (playingLyrics[i].time <= curSec + 0.15) idx = i;
      else break;
    }
    if (!force && idx === activeLyricIdx) return;
    activeLyricIdx = idx;

    $("player-live-lyric").textContent = idx >= 0 ? `♪ ${playingLyrics[idx].text}` : "";
    if (modalSong && modalSong.id === playingSong.id) {
      $("detail-live-lyric").textContent = idx >= 0 ? `♪ ${playingLyrics[idx].text}` : "";
    }

    // Update both floating karaoke drawer and detail modal box (if showing the playing song)
    const boxes = [$("drawer-karaoke-body")];
    if (modalSong && modalSong.id === playingSong.id) {
      boxes.push($("detail-lyrics-box"));
    }
    for (const box of boxes) {
      const lineEls = box.querySelectorAll(".karaoke-line[data-lyric-idx]");
      lineEls.forEach((el) => {
        const i = Number(el.dataset.lyricIdx);
        el.classList.toggle("active", i === idx);
        el.classList.toggle("past", idx >= 0 && i < idx);
        if (i === idx) {
          const boxRect = box.getBoundingClientRect();
          const elRect = el.getBoundingClientRect();
          if (boxRect.height > 0) {
            const targetTop =
              box.scrollTop + (elRect.top - boxRect.top) - boxRect.height / 2 + elRect.height / 2;
            box.scrollTo({ top: Math.max(0, targetTop), behavior: force ? "auto" : "smooth" });
          }
        }
      });
    }
  }

  async function playSongById(songId, startTime = 0, fromSurprise = false) {
    // Toggle pause if already playing same song and no seek requested
    if (playingSong && playingSong.id === songId && startTime === 0) {
      if (audioEl.paused) {
        audioEl.play().catch(() => {});
      } else {
        audioEl.pause();
      }
      return;
    }

    const song =
      currentRows.find((r) => r.id === songId) ||
      (modalSong && modalSong.id === songId ? modalSong : null) ||
      loadSongFull(songId);
    if (!song) return;

    playingSong = song;
    playingFromSurprise = Boolean(fromSurprise);
    playingLyrics = [];
    activeLyricIdx = -1;

    $("player-bar").hidden = false;
    document.body.classList.add("has-player");

    const imgUrl = song.primary_composer_qid ? portraitByQid.get(song.primary_composer_qid) : null;
    $("player-avatar").outerHTML = avatarHtml(imgUrl, song.primary_composer, "avatar-sm").replace(
      'class="avatar avatar-sm"',
      'id="player-avatar" class="avatar avatar-sm"'
    );
    const displayTitle = song.part ? `${song.title} (${song.part})` : song.title;
    $("player-title").textContent = displayTitle;
    $("player-composer").textContent = song.primary_composer || song.book_title || "";
    $("player-live-lyric").textContent = "";
    $("player-time-cur").textContent = "0:00";
    $("player-time-dur").textContent = formatDuration(song.duration_s);
    $("player-seek").value = 0;

    audioEl.src = assetUrl(song, "mp3");
    if (startTime > 0) {
      audioEl.addEventListener(
        "loadedmetadata",
        () => {
          audioEl.currentTime = startTime;
        },
        { once: true }
      );
    }
    audioEl.play().catch((err) => console.warn("Audio playback error:", err));

    // Load karaoke lyrics if available (clear stale drawer content immediately)
    const kBtn = $("player-karaoke-btn");
    $("drawer-karaoke-title").textContent = `♪ ${displayTitle}`;
    $("drawer-karaoke-body").innerHTML = "";
    if (song.has_lrc) {
      kBtn.hidden = false;
      $("drawer-karaoke-body").innerHTML = `<div class="karaoke-line">Loading synced lyrics…</div>`;
      const lines = await fetchLrc(song);
      if (playingSong && playingSong.id === song.id) {
        playingLyrics = lines;
        if (lines.length) {
          renderKaraokeBox($("drawer-karaoke-body"), lines, song.id);
          if (modalSong && modalSong.id === song.id) {
            renderKaraokeBox($("detail-lyrics-box"), lines, song.id);
          }
          syncKaraokeHighlight(audioEl.currentTime, true);
        } else {
          kBtn.hidden = true;
          kBtn.classList.remove("active");
          $("player-karaoke-drawer").hidden = true;
        }
      }
    } else {
      kBtn.hidden = true;
      kBtn.classList.remove("active");
      $("player-karaoke-drawer").hidden = true;
    }

    syncCardPlayingState();
    syncDetailPlayBtn();
  }

  function syncCardPlayingState() {
    const isPaused = audioEl.paused;
    $("player-play").innerHTML = isPaused ? "&#9654;" : "&#10074;&#10074;";
    for (const card of $("results-container").querySelectorAll(".song-card")) {
      const id = Number(card.dataset.songId);
      const isThis = playingSong && playingSong.id === id;
      card.classList.toggle("playing", isThis);
      const btn = card.querySelector(".card-play");
      if (btn) btn.innerHTML = isThis && !isPaused ? "&#10074;&#10074;" : "&#9654;";
    }
    syncDetailPlayBtn();
  }

  function stepTrack(delta) {
    if (!playingSong || !currentRows.length) return;
    const idx = currentRows.findIndex((r) => r.id === playingSong.id);
    if (idx < 0) {
      playSongById(currentRows[0].id);
      return;
    }
    const nextIdx = (idx + delta + currentRows.length) % currentRows.length;
    playSongById(currentRows[nextIdx].id);
  }

  function hasActiveFilters() {
    return Boolean(
      state.q.trim() ||
        state.playlistId ||
        state.onlyLrc ||
        state.year ||
        state.kind ||
        state.mode ||
        state.genre ||
        state.instrument ||
        state.personId ||
        state.language ||
        state.keySig ||
        state.bookId
    );
  }

  function setAutoPlayNext(enabled) {
    autoPlayNext = Boolean(enabled);
    const btn = $("player-autonext-btn");
    if (!btn) return;
    btn.classList.toggle("active", autoPlayNext);
    btn.setAttribute("aria-pressed", String(autoPlayNext));
    btn.textContent = autoPlayNext ? "Auto-Next: On" : "Auto-Next: Off";
  }

  function playRandomFromCurrent() {
    let row = null;
    const prevId = playingSong ? playingSong.id : -1;
    const excludeMinstrelSql = `(
      NOT EXISTS (
        SELECT 1 FROM song_subjects ss
        WHERE ss.song_id = s.id AND (
          LOWER(ss.subject) LIKE '%blackface%' OR LOWER(ss.subject) LIKE '%minstrel%'
        )
      )
      AND s.search_text NOT LIKE '%blackface%'
      AND s.search_text NOT LIKE '%minstrel%'
      AND s.search_text NOT LIKE '%coon song%'
    )`;
    if (!hasActiveFilters()) {
      // Curated lively public-domain pool: dances, fox-trots, jazz, ragtime, operetta, musical theatre,
      // brass band, orchestral, combined ensembles, marches, waltzes, and upbeat chamber/folk works
      // (excludes slow hymns, exercises, and blackface/minstrel music)
      row = queryOne(
        `
        SELECT s.id FROM songs s
        WHERE s.id != ?
          AND s.duration_s BETWEEN 25 AND 420
          AND COALESCE(s.kind, '') NOT IN ('hymn', 'recitative', 'exercise')
          AND ${excludeMinstrelSql}
          AND NOT EXISTS (
            SELECT 1 FROM song_genres sg
            WHERE sg.song_id = s.id AND sg.genre IN (
              'hymn','gospel song','psalm','chant','liturgical music',
              'chorale','mass','motet','oratorio','exercises','requiem'
            )
          )
          AND (
            s.mode IN ('brass_band', 'orchestral', 'combined_ensemble')
            OR EXISTS (
              SELECT 1 FROM song_genres sg
              WHERE sg.song_id = s.id AND sg.genre IN (
                'dance','popular song','fox-trot','musical theatre','operetta','waltz','march',
                'tango','jazz','ragtime','blues','polka','scherzo','caprice','film music',
                'drinking song','ballet','mazurka','tarantella','minuet','student song'
              )
            )
            OR (s.tempo_bpm >= 116 AND EXISTS (
              SELECT 1 FROM song_genres sg
              WHERE sg.song_id = s.id AND sg.genre IN (
                'character piece','string quartet','folk song arrangement','sonata','concerto','symphony'
              )
            ))
          )
        ORDER BY RANDOM() LIMIT 1
      `,
        [prevId]
      );
    }
    if (!row) {
      const { sql, params } = buildWhere();
      const whereWithExcl = sql
        ? `${sql} AND s.id != ? AND ${excludeMinstrelSql}`
        : `WHERE s.id != ? AND ${excludeMinstrelSql}`;
      row = queryOne(`SELECT s.id FROM songs s ${whereWithExcl} ORDER BY RANDOM() LIMIT 1`, [...params, prevId]);
      if (!row) {
        row = queryOne(`SELECT s.id FROM songs s ${sql} ORDER BY RANDOM() LIMIT 1`, params);
      }
    }
    if (row) {
      // Truncate any forward branch if user stepped back in Surprise Me history
      if (surpriseIdx >= 0 && surpriseIdx < surpriseHistory.length - 1) {
        surpriseHistory = surpriseHistory.slice(0, surpriseIdx + 1);
      }
      surpriseHistory.push(row.id);
      surpriseIdx = surpriseHistory.length - 1;
      playSongById(row.id, 0, true);
      openDetailModal(row.id, true);
    }
  }

  function stepSurpriseHistory(delta) {
    const nextIdx = surpriseIdx + delta;
    if (nextIdx >= 0 && nextIdx < surpriseHistory.length) {
      surpriseIdx = nextIdx;
      const targetId = surpriseHistory[surpriseIdx];
      playSongById(targetId, 0, true);
      openDetailModal(targetId, false);
      return true;
    }
    return false;
  }

  // ---------------------------------------------------------------------------
  // Event Wiring
  // ---------------------------------------------------------------------------

  function bindEvents() {
    // Live search (debounced 140ms)
    let searchTimer = null;
    $("search-input").addEventListener("input", (e) => {
      const val = e.target.value;
      $("search-clear").hidden = !val;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.q = val;
        state.page = 1;
        refreshAll(false);
      }, 140);
    });
    $("search-clear").addEventListener("click", () => {
      $("search-input").value = "";
      $("search-clear").hidden = true;
      state.q = "";
      state.page = 1;
      refreshAll();
    });

    $("btn-playlists").addEventListener("click", () => {
      setRibbonTab("playlists");
      const rib = $("discovery-ribbon");
      if (rib) rib.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });

    $("ribbon-tab-playlists").addEventListener("click", () => setRibbonTab("playlists"));
    $("ribbon-tab-composers").addEventListener("click", () => setRibbonTab("composers"));

    $("playlist-cat-bar").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-pl-cat]");
      if (!btn) return;
      activePlaylistCategory = btn.dataset.plCat;
      renderPlaylistsRibbon();
    });

    $("playlist-strip").addEventListener("click", (e) => {
      const card = e.target.closest("[data-playlist-id]");
      if (!card) return;
      const pid = card.dataset.playlistId;
      state.playlistId = state.playlistId === pid ? null : pid;
      if (state.playlistId) {
        state.sort = "default";
        $("sort-select").value = "default";
      }
      state.page = 1;
      refreshAll();
    });

    $("pl-play-all").addEventListener("click", () => {
      if (!currentRows.length) return;
      setAutoPlayNext(true);
      playSongById(currentRows[0].id, 0, false);
    });

    $("pl-shuffle").addEventListener("click", () => {
      if (!currentRows.length) return;
      setAutoPlayNext(true);
      playRandomFromCurrent();
    });

    $("pl-close").addEventListener("click", () => {
      state.playlistId = null;
      state.page = 1;
      refreshAll();
    });

    $("btn-about").addEventListener("click", openAboutModal);
    $("about-backdrop").addEventListener("click", closeAboutModal);
    $("about-close").addEventListener("click", closeAboutModal);
    $("about-start").addEventListener("click", closeAboutModal);
    $("about-surprise").addEventListener("click", () => {
      closeAboutModal();
      setAutoPlayNext(true);
      playRandomFromCurrent();
    });

    $("btn-random").addEventListener("click", () => {
      setAutoPlayNext(true);
      playRandomFromCurrent();
    });
    $("btn-reset-all").addEventListener("click", resetAllFilters);

    $("btn-mobile-filters").addEventListener("click", () => {
      $("sidebar").classList.toggle("mobile-open");
    });

    // Featured composer ribbon
    $("composer-strip").addEventListener("click", (e) => {
      const pill = e.target.closest(".composer-pill");
      if (!pill) return;
      const pid = Number(pill.dataset.personId);
      state.playlistId = null;
      state.personId = state.personId === pid ? null : pid;
      state.page = 1;
      refreshAll();
    });

    // Sidebar facets
    $("filter-lrc").addEventListener("change", (e) => {
      state.onlyLrc = e.target.checked;
      state.page = 1;
      refreshAll();
    });

    $("people-filter-input").addEventListener("input", (e) => {
      state.peopleSearch = e.target.value;
      renderFacets();
    });
    $("inst-filter-input").addEventListener("input", (e) => {
      state.instSearch = e.target.value;
      renderFacets();
    });
    $("book-filter-input").addEventListener("input", (e) => {
      state.bookSearch = e.target.value;
      renderFacets();
    });

    $("sidebar").addEventListener("click", (e) => {
      const moreBtn = e.target.closest("[data-facet-more]");
      if (moreBtn) {
        const key = moreBtn.dataset.facetMore;
        if (state.facetLimits[key]) {
          state.facetLimits[key] += 100;
          renderFacets();
        }
        return;
      }
      const btn = e.target.closest(".facet-item");
      if (!btn) return;
      if (btn.dataset.facetYear !== undefined) {
        const yr = Number(btn.dataset.facetYear);
        state.year = state.year === yr ? null : yr;
      } else if (btn.dataset.facetKind !== undefined) {
        state.kind = state.kind === btn.dataset.facetKind ? null : btn.dataset.facetKind;
      } else if (btn.dataset.facetMode !== undefined) {
        state.mode = state.mode === btn.dataset.facetMode ? null : btn.dataset.facetMode;
      } else if (btn.dataset.facetGenre !== undefined) {
        state.genre = state.genre === btn.dataset.facetGenre ? null : btn.dataset.facetGenre;
      } else if (btn.dataset.facetInstrument !== undefined) {
        state.instrument = state.instrument === btn.dataset.facetInstrument ? null : btn.dataset.facetInstrument;
      } else if (btn.dataset.facetLanguage !== undefined) {
        state.language = state.language === btn.dataset.facetLanguage ? null : btn.dataset.facetLanguage;
      } else if (btn.dataset.facetKey !== undefined) {
        state.keySig = state.keySig === btn.dataset.facetKey ? null : btn.dataset.facetKey;
      } else if (btn.dataset.facetPerson !== undefined) {
        const pid = Number(btn.dataset.facetPerson);
        state.personId = state.personId === pid ? null : pid;
      } else if (btn.dataset.facetBook !== undefined) {
        const bid = Number(btn.dataset.facetBook);
        state.bookId = state.bookId === bid ? null : bid;
      } else {
        return;
      }
      state.page = 1;
      $("sidebar").classList.remove("mobile-open");
      refreshAll();
    });

    // Active filter chips
    $("active-chips").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-clear-chip]");
      if (!btn) return;
      const k = btn.dataset.clearChip;
      if (k === "q") {
        state.q = "";
        $("search-input").value = "";
        $("search-clear").hidden = true;
      } else if (k === "onlyLrc") {
        state.onlyLrc = false;
        $("filter-lrc").checked = false;
      } else {
        state[k] = null;
      }
      state.page = 1;
      refreshAll();
    });

    // Sort & View toggle
    $("sort-select").addEventListener("change", (e) => {
      state.sort = e.target.value;
      state.page = 1;
      renderResults();
      syncUrlFromState(true);
    });
    $("view-grid").addEventListener("click", () => {
      state.view = "grid";
      $("view-grid").classList.add("active");
      $("view-list").classList.remove("active");
      renderResults();
      syncUrlFromState(false);
    });
    $("view-list").addEventListener("click", () => {
      state.view = "list";
      $("view-list").classList.add("active");
      $("view-grid").classList.remove("active");
      renderResults();
      syncUrlFromState(false);
    });

    // Result cards click (play vs open detail)
    $("results-container").addEventListener("click", (e) => {
      const playBtn = e.target.closest("[data-play-id]");
      if (playBtn) {
        e.stopPropagation();
        playSongById(Number(playBtn.dataset.playId));
        return;
      }
      const card = e.target.closest(".song-card");
      if (card) {
        openDetailModal(Number(card.dataset.songId));
      }
    });

    // Pagination
    $("pagination").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-page]");
      if (!btn || btn.disabled) return;
      state.page = Number(btn.dataset.page);
      renderResults();
      syncUrlFromState(true);
      window.scrollTo({ top: 0, behavior: "smooth" });
    });

    // Browser Back/Forward restores shared URL filter state cleanly
    window.addEventListener("popstate", () => {
      applyStateFromUrl(true);
      refreshAll(false);
    });

    // Modal controls
    $("modal-backdrop").addEventListener("click", closeDetailModal);
    $("modal-close").addEventListener("click", closeDetailModal);
    $("detail-play-btn").addEventListener("click", () => {
      if (modalSong) playSongById(modalSong.id);
    });
    $("detail-seek").addEventListener("input", (e) => {
      if (!modalSong) return;
      const pct = parseFloat(e.target.value) / 100;
      if (playingSong && playingSong.id === modalSong.id) {
        if (isFinite(audioEl.duration) && audioEl.duration > 0) {
          audioEl.currentTime = pct * audioEl.duration;
        }
      } else {
        const targetSec = pct * (modalSong.duration_s || 0);
        playSongById(modalSong.id, targetSec);
      }
    });
    $("tab-score").addEventListener("click", () => setViewerTab("score"));
    $("tab-hathi").addEventListener("click", () => setViewerTab("hathi"));
    $("osmd-zoom-out").addEventListener("click", () => {
      osmdZoom = Math.max(0.45, Math.round((osmdZoom - 0.1) * 100) / 100);
      $("osmd-zoom-label").textContent = `${Math.round(osmdZoom * 100)}%`;
      if (osmdInstance && osmdRenderedSongId === (modalSong && modalSong.id)) {
        osmdInstance.Zoom = osmdZoom;
        osmdInstance.render();
      }
    });
    $("osmd-zoom-in").addEventListener("click", () => {
      osmdZoom = Math.min(1.5, Math.round((osmdZoom + 0.1) * 100) / 100);
      $("osmd-zoom-label").textContent = `${Math.round(osmdZoom * 100)}%`;
      if (osmdInstance && osmdRenderedSongId === (modalSong && modalSong.id)) {
        osmdInstance.Zoom = osmdZoom;
        osmdInstance.render();
      }
    });
    $("viewer-1up").addEventListener("click", () => {
      modalViewMode = "1up";
      updateHathiIframe();
    });
    $("viewer-2up").addEventListener("click", () => {
      modalViewMode = "2up";
      updateHathiIframe();
    });
    $("viewer-prev-page").addEventListener("click", () => {
      if (modalSeq > 1) {
        modalSeq -= 1;
        updateHathiIframe();
      }
    });
    $("viewer-next-page").addEventListener("click", () => {
      modalSeq += 1;
      updateHathiIframe();
    });

    // Click inside modal to switch sibling part, jump-filter by person/genre/inst/book, or click karaoke line
    $("detail-modal").addEventListener("click", (e) => {
      const spBtn = e.target.closest("[data-switch-part]");
      if (spBtn) {
        const nextId = Number(spBtn.dataset.switchPart);
        if (!modalSong || modalSong.id !== nextId) {
          openDetailModal(nextId);
        }
        return;
      }
      const kLine = e.target.closest(".karaoke-line[data-lyric-time]");
      if (kLine) {
        const t = parseFloat(kLine.dataset.lyricTime);
        const sid = Number(kLine.dataset.lyricSong);
        if (playingSong && playingSong.id === sid) {
          audioEl.currentTime = t;
          if (audioEl.paused) audioEl.play().catch(() => {});
        } else {
          playSongById(sid, t);
        }
        return;
      }
      const jp = e.target.closest("[data-jump-person]");
      if (jp) {
        state.personId = Number(jp.dataset.jumpPerson);
        state.page = 1;
        closeDetailModal();
        refreshAll();
        return;
      }
      const jg = e.target.closest("[data-jump-genre]");
      if (jg) {
        state.genre = jg.dataset.jumpGenre;
        state.page = 1;
        closeDetailModal();
        refreshAll();
        return;
      }
      const ji = e.target.closest("[data-jump-inst]");
      if (ji) {
        state.instrument = ji.dataset.jumpInst;
        state.page = 1;
        closeDetailModal();
        refreshAll();
        return;
      }
      const jb = e.target.closest("[data-jump-book]");
      if (jb) {
        state.bookId = Number(jb.dataset.jumpBook);
        state.page = 1;
        closeDetailModal();
        refreshAll();
      }
    });

    // Floating karaoke drawer click to seek
    $("drawer-karaoke-body").addEventListener("click", (e) => {
      const kLine = e.target.closest(".karaoke-line[data-lyric-time]");
      if (!kLine) return;
      audioEl.currentTime = parseFloat(kLine.dataset.lyricTime);
      if (audioEl.paused) audioEl.play().catch(() => {});
    });
    $("drawer-karaoke-close").addEventListener("click", () => {
      $("player-karaoke-drawer").hidden = true;
      $("player-karaoke-btn").classList.remove("active");
    });

    // Bottom player controls
    $("player-play").addEventListener("click", () => {
      if (!playingSong) return;
      if (audioEl.paused) audioEl.play().catch(() => {});
      else audioEl.pause();
    });
    $("player-prev").addEventListener("click", () => {
      if (playingFromSurprise) {
        if (!stepSurpriseHistory(-1) && playingSong) {
          audioEl.currentTime = 0;
          openDetailModal(playingSong.id, false);
        }
      } else {
        stepTrack(-1);
      }
    });
    $("player-next").addEventListener("click", () => {
      if (playingFromSurprise) {
        if (!stepSurpriseHistory(1)) {
          playRandomFromCurrent();
        }
      } else {
        stepTrack(1);
      }
    });
    $("player-track-click").addEventListener("click", () => {
      if (playingSong) openDetailModal(playingSong.id);
    });
    $("player-score-btn").addEventListener("click", () => {
      if (playingSong) openDetailModal(playingSong.id);
    });
    $("player-autonext-btn").addEventListener("click", () => {
      setAutoPlayNext(!autoPlayNext);
    });
    $("player-karaoke-btn").addEventListener("click", () => {
      const dr = $("player-karaoke-drawer");
      dr.hidden = !dr.hidden;
      $("player-karaoke-btn").classList.toggle("active", !dr.hidden);
      if (!dr.hidden) {
        syncKaraokeHighlight(audioEl.currentTime, true);
      }
    });
    $("player-seek").addEventListener("input", (e) => {
      if (isFinite(audioEl.duration) && audioEl.duration > 0) {
        audioEl.currentTime = (parseFloat(e.target.value) / 100) * audioEl.duration;
      }
    });
    $("player-vol").addEventListener("input", (e) => {
      audioEl.volume = parseFloat(e.target.value);
    });

    // Audio element events
    audioEl.volume = 0.9;
    audioEl.addEventListener("play", syncCardPlayingState);
    audioEl.addEventListener("pause", syncCardPlayingState);
    audioEl.addEventListener("ended", () => {
      if (autoPlayNext) {
        if (playingFromSurprise) {
          playRandomFromCurrent();
        } else {
          stepTrack(1);
        }
      } else {
        syncCardPlayingState();
      }
    });
    audioEl.addEventListener("timeupdate", () => {
      const cur = audioEl.currentTime || 0;
      const dur = audioEl.duration || (playingSong ? playingSong.duration_s : 0) || 0;
      $("player-time-cur").textContent = formatDuration(cur);
      if (dur > 0) {
        $("player-time-dur").textContent = formatDuration(dur);
        $("player-seek").value = ((cur / dur) * 100).toFixed(2);
      }
      syncKaraokeHighlight(cur);
      if (modalSong && playingSong && modalSong.id === playingSong.id) {
        syncDetailPlayerBar();
      }
    });

    // Keyboard shortcuts
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !$("about-modal").hidden) {
        closeAboutModal();
        return;
      }
      if (e.key === "Escape" && !$("detail-modal").hidden) {
        closeDetailModal();
        return;
      }
      if (e.key === " " && !["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(document.activeElement.tagName)) {
        if (playingSong) {
          e.preventDefault();
          if (audioEl.paused) audioEl.play().catch(() => {});
          else audioEl.pause();
        }
      }
    });
  }

  boot();
})();
