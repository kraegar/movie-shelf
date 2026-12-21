(() => {
  const state = {
    movies: [],
    genres: [],
    filtered: [],
    search: "",
    mediaType: "",
    stateFilter: "",
    format: "",
    genre: "",
    decade: "",
    sort: "title",
    activeMovieId: null,
    openedViaRandom: false,
  };

  const els = {
    homeLink: document.getElementById("homeLink"),
    siteTitle: document.getElementById("siteTitle"),
    liveCount: document.getElementById("liveCount"),
    searchInput: document.getElementById("searchInput"),
    typePills: Array.from(document.querySelectorAll(".pill[data-type]")),
    statePills: Array.from(document.querySelectorAll(".pill[data-state]")),
    formatPills: Array.from(document.querySelectorAll(".pill[data-format]")),
    genreFilter: document.getElementById("genreFilter"),
    decadeFilter: document.getElementById("decadeFilter"),
    sortSelect: document.getElementById("sortSelect"),
    randomBtn: document.getElementById("randomBtn"),
    mobileRandomBtn: document.getElementById("mobileRandomBtn"),
    clearAllBtn: document.getElementById("clearAllBtn"),
    emptyResetBtn: document.getElementById("emptyResetBtn"),
    activeChips: document.getElementById("activeChips"),
    movieGrid: document.getElementById("movieGrid"),
    emptyState: document.getElementById("emptyState"),
    footerMeta: document.getElementById("footerMeta"),
    filterBar: document.getElementById("filterBar"),
    topbarInner: document.querySelector(".topbar-inner"),
    mobileFilterBtn: document.getElementById("mobileFilterBtn"),
    mobileFilterBadge: document.getElementById("mobileFilterBadge"),
    mobileDrawer: document.getElementById("mobileDrawer"),
    mobileDrawerBackdrop: document.getElementById("mobileDrawerBackdrop"),
    mobileDrawerBody: document.getElementById("mobileDrawerBody"),
    closeMobileDrawerBtn: document.getElementById("closeMobileDrawerBtn"),
    mobileClearBtn: document.getElementById("mobileClearBtn"),
    mobileApplyBtn: document.getElementById("mobileApplyBtn"),
    modalBackdrop: document.getElementById("modalBackdrop"),
    modalCloseBtn: document.getElementById("modalCloseBtn"),
    modalPrevBtn: document.getElementById("modalPrevBtn"),
    modalNextBtn: document.getElementById("modalNextBtn"),
    modalPoster: document.getElementById("modalPoster"),
    modalPosterFallback: document.getElementById("modalPosterFallback"),
    modalPlexBadge: document.getElementById("modalPlexBadge"),
    modalFormats: document.getElementById("modalFormats"),
    modalTitle: document.getElementById("modalTitle"),
    modalMetaLine: document.getElementById("modalMetaLine"),
    modalGenres: document.getElementById("modalGenres"),
    modalSeriesWrap: document.getElementById("modalSeriesWrap"),
    modalSeriesSummary: document.getElementById("modalSeriesSummary"),
    modalSeasonsList: document.getElementById("modalSeasonsList"),
    modalOverview: document.getElementById("modalOverview"),
    modalNotesWrap: document.getElementById("modalNotesWrap"),
    modalNotes: document.getElementById("modalNotes"),
    modalTmdbLink: document.getElementById("modalTmdbLink"),
    modalRollAgainBtn: document.getElementById("modalRollAgainBtn"),
    modalCopyLinkBtn: document.getElementById("modalCopyLinkBtn"),
  };

  function stateLabel(avail) {
    if (avail === "both") return "Both";
    if (avail === "plex_only") return "Only on Plex";
    if (avail === "disc_only") return "Only on Disc";
    return "Unassigned";
  }

  function movieAvailability(m) {
    if (m.availability) return m.availability;
    const hasDisc = Array.isArray(m.formats) && m.formats.length > 0;
    const onPlex = m.in_plex === "yes" || m.in_plex === "partial";
    if (hasDisc && onPlex) return "both";
    if (onPlex) return "plex_only";
    if (hasDisc) return "disc_only";
    return "none";
  }

  function syncHash() {
    const p = new URLSearchParams();
    if (state.search) p.set("q", state.search);
    if (state.mediaType) p.set("type", state.mediaType);
    if (state.stateFilter) p.set("state", state.stateFilter);
    if (state.format) p.set("fmt", state.format);
    if (state.genre) p.set("genre", state.genre);
    if (state.decade) p.set("decade", state.decade);
    if (state.sort && state.sort !== "title") p.set("sort", state.sort);
    if (state.activeMovieId) p.set("movie", state.activeMovieId);
    const str = p.toString();
    const target = str ? `#${str}` : window.location.pathname + window.location.search;
    if ((str ? `#${str}` : "") !== window.location.hash) {
      history.replaceState(null, "", target);
    }
  }

  function readHash() {
    const p = new URLSearchParams(window.location.hash.replace(/^#/, ""));
    state.search = p.get("q") || "";
    state.mediaType = p.get("type") || "";
    state.stateFilter = p.get("state") || "";
    state.format = p.get("fmt") || "";
    state.genre = p.get("genre") || "";
    state.decade = p.get("decade") || "";
    state.sort = p.get("sort") || "title";
    state.activeMovieId = p.get("movie") || null;
  }

  function syncControls() {
    els.searchInput.value = state.search;
    els.typePills.forEach((btn) => btn.classList.toggle("active", btn.dataset.type === state.mediaType));
    els.statePills.forEach((btn) => btn.classList.toggle("active", btn.dataset.state === state.stateFilter));
    els.formatPills.forEach((btn) => btn.classList.toggle("active", btn.dataset.format === state.format));
    els.genreFilter.value = state.genre;
    els.decadeFilter.value = state.decade;
    els.sortSelect.value = state.sort;
    renderChips();
  }

  function renderChips() {
    const chips = [];
    if (state.search) chips.push({ label: `Search: "${state.search}"`, clear: () => { state.search = ""; } });
    if (state.mediaType) chips.push({ label: state.mediaType === "tv" ? "TV Shows" : "Movies", clear: () => { state.mediaType = ""; } });
    if (state.stateFilter) chips.push({ label: stateLabel(state.stateFilter), clear: () => { state.stateFilter = ""; } });
    if (state.format) chips.push({ label: `Format: ${state.format}`, clear: () => { state.format = ""; } });
    if (state.genre) chips.push({ label: `Genre: ${state.genre}`, clear: () => { state.genre = ""; } });
    if (state.decade) chips.push({ label: `Decade: ${state.decade}s`, clear: () => { state.decade = ""; } });

    els.clearAllBtn.hidden = chips.length === 0;
    els.mobileFilterBadge.hidden = chips.length === 0;
    els.mobileFilterBadge.textContent = String(chips.length);

    els.activeChips.innerHTML = "";
    els.activeChips.hidden = chips.length === 0;
    for (const c of chips) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "active-chip";
      btn.textContent = `${c.label} ×`;
      btn.addEventListener("click", () => {
        c.clear();
        syncControls();
        onFiltersChanged();
      });
      els.activeChips.appendChild(btn);
    }
  }

  function filterAndSort() {
    const q = state.search.trim().toLowerCase();
    const list = state.movies.filter((m) => {
      if (state.mediaType && (m.media_type || "movie") !== state.mediaType) return false;
      const avail = movieAvailability(m);
      if (state.stateFilter && avail !== state.stateFilter) return false;
      if (state.format && !(m.formats || []).includes(state.format)) return false;
      if (state.genre && !(m.genres || []).includes(state.genre)) return false;
      if (state.decade) {
        const d = Number(state.decade);
        const y = Number(m.year || 0);
        if (!(y >= d && y < d + 10)) return false;
      }
      if (q) {
        const hay = `${m.title} ${m.year || ""} ${(m.genres || []).join(" ")} ${m.director || ""} ${m.notes || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const availOrder = { both: 0, plex_only: 1, disc_only: 2, none: 3 };
    list.sort((a, b) => {
      switch (state.sort) {
        case "year_desc":
          return (b.year || 0) - (a.year || 0) || a.title.localeCompare(b.title);
        case "year_asc":
          return (a.year || 9999) - (b.year || 9999) || a.title.localeCompare(b.title);
        case "plex":
          return (availOrder[movieAvailability(a)] ?? 3) - (availOrder[movieAvailability(b)] ?? 3) || a.title.localeCompare(b.title);
        case "date_added":
          return String(b.date_added || "").localeCompare(String(a.date_added || "")) || a.title.localeCompare(b.title);
        case "title":
        default:
          return a.title.localeCompare(b.title);
      }
    });

    state.filtered = list;
  }

  function renderGrid() {
    els.liveCount.textContent = `Showing ${state.filtered.length} of ${state.movies.length}`;
    els.movieGrid.innerHTML = "";
    els.emptyState.hidden = state.filtered.length > 0;

    const frag = document.createDocumentFragment();
    for (const m of state.filtered) {
      const card = document.createElement("article");
      card.className = "movie-card";
      card.tabIndex = 0;

      const frame = document.createElement("div");
      frame.className = "poster-frame";

      const fallback = document.createElement("div");
      fallback.className = "art-fallback";
      fallback.textContent = m.title;
      fallback.hidden = true;

      const img = document.createElement("img");
      img.src = m.poster;
      img.alt = m.title;
      img.loading = "lazy";
      img.addEventListener("error", () => {
        img.hidden = true;
        fallback.hidden = false;
      });

      const avail = movieAvailability(m);
      const pBadge = document.createElement("span");
      pBadge.className = `plex-badge ${avail}`;
      pBadge.textContent = stateLabel(avail);

      const fmtWrap = document.createElement("div");
      fmtWrap.className = "format-badges";
      for (const f of m.formats || []) {
        const chip = document.createElement("span");
        chip.className = "fmt-chip";
        chip.textContent = f;
        fmtWrap.appendChild(chip);
      }

      frame.append(img, fallback, pBadge, fmtWrap);
      if ((m.media_type || "movie") === "tv" && m.tv_summary) {
        const tvBadge = document.createElement("span");
        const isFull = m.tv_summary.complete_on_both || m.tv_summary.complete_on_disc || m.tv_summary.complete_on_plex;
        tvBadge.className = `tv-badge${isFull ? " complete" : ""}`;
        tvBadge.textContent = `TV · ${m.tv_summary.badge_label}`;
        frame.appendChild(tvBadge);
      }

      const titleEl = document.createElement("div");
      titleEl.className = "card-title";
      titleEl.textContent = m.title;

      const metaParts = [];
      if (m.year) metaParts.push(String(m.year));
      if ((m.media_type || "movie") === "tv" && m.tv_summary) {
        if (m.tv_summary.disc_seasons.length) metaParts.push(`Disc: ${m.tv_summary.disc_label}`);
        if (m.tv_summary.plex_seasons.length) metaParts.push(`Plex: ${m.tv_summary.plex_label}`);
      } else if (m.runtime) {
        metaParts.push(`${m.runtime}m`);
      }
      const metaEl = document.createElement("div");
      metaEl.className = "card-meta";
      metaEl.textContent = metaParts.join(" · ");

      card.append(frame, titleEl, metaEl);
      const open = () => {
        state.openedViaRandom = false;
        openModal(m.id);
      };
      card.addEventListener("click", open);
      card.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          open();
        }
      });
      frag.appendChild(card);
    }
    els.movieGrid.appendChild(frag);
  }

  function openModal(movieId) {
    const m = state.movies.find((x) => x.id === movieId);
    if (!m) return;
    state.activeMovieId = m.id;
    syncHash();

    els.modalPosterFallback.hidden = true;
    els.modalPosterFallback.textContent = m.title;
    els.modalPoster.hidden = false;
    els.modalPoster.src = m.poster;
    els.modalPoster.alt = m.title;
    els.modalPoster.onerror = () => {
      els.modalPoster.hidden = true;
      els.modalPosterFallback.hidden = false;
    };

    const avail = movieAvailability(m);
    els.modalPlexBadge.className = `status-badge ${avail}`;
    els.modalPlexBadge.textContent = stateLabel(avail);

    els.modalFormats.innerHTML = "";
    for (const f of m.formats || []) {
      const s = document.createElement("span");
      s.className = "fmt-chip";
      s.textContent = f;
      els.modalFormats.appendChild(s);
    }

    els.modalTitle.textContent = m.title;
    const meta = [];
    if (m.year) meta.push(String(m.year));
    if (m.runtime) meta.push(`${m.runtime} min`);
    if (m.director) meta.push(`Dir. ${m.director}`);
    els.modalMetaLine.textContent = meta.join(" · ");

    els.modalGenres.innerHTML = "";
    for (const g of m.genres || []) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "genre-pill";
      btn.textContent = g;
      btn.addEventListener("click", () => {
        state.genre = g;
        closeModal();
        syncControls();
        onFiltersChanged();
      });
      els.modalGenres.appendChild(btn);
    }

    if (m.media_type === "tv" && m.tv_summary) {
      els.modalSeriesWrap.hidden = false;
      const ts = m.tv_summary;
      els.modalSeriesSummary.innerHTML = `
        <span class="series-pill ${ts.complete_on_disc ? "complete" : ""}">Disc: ${ts.disc_label}</span>
        <span class="series-pill ${ts.complete_on_plex ? "complete" : ""}">Plex: ${ts.plex_label}</span>
      `;
      els.modalSeasonsList.innerHTML = "";
      for (const s of m.seasons || []) {
        const row = document.createElement("div");
        row.className = "season-row";
        const sFmts = (s.formats || []).map((f) => `<span class="fmt-chip">${f}</span>`).join("");
        row.innerHTML = `
          <strong>Season ${s.season}</strong>
          <div class="season-row-right">
            ${sFmts}
            <span class="status-badge ${s.availability}">${stateLabel(s.availability)}</span>
          </div>
        `;
        els.modalSeasonsList.appendChild(row);
      }
    } else {
      els.modalSeriesWrap.hidden = true;
    }

    els.modalOverview.textContent = m.overview || "";
    els.modalNotesWrap.hidden = !m.notes;
    els.modalNotes.textContent = m.notes || "";

    if (m.tmdb_id) {
      els.modalTmdbLink.hidden = false;
      els.modalTmdbLink.href = `https://www.themoviedb.org/${m.media_type === "tv" ? "tv" : "movie"}/${m.tmdb_id}`;
    } else {
      els.modalTmdbLink.hidden = true;
    }

    els.modalRollAgainBtn.hidden = !state.openedViaRandom || state.filtered.length < 2;
    els.modalBackdrop.hidden = false;
    document.body.classList.add("modal-open");
  }

  function closeModal() {
    state.activeMovieId = null;
    els.modalBackdrop.hidden = true;
    document.body.classList.remove("modal-open");
    syncHash();
  }

  function stepModal(delta) {
    if (!state.activeMovieId || state.filtered.length === 0) return;
    const idx = state.filtered.findIndex((m) => m.id === state.activeMovieId);
    const nextIdx = idx === -1 ? 0 : (idx + delta + state.filtered.length) % state.filtered.length;
    state.openedViaRandom = false;
    openModal(state.filtered[nextIdx].id);
  }

  function pickRandom() {
    if (state.filtered.length === 0) return;
    const pick = state.filtered[Math.floor(Math.random() * state.filtered.length)];
    state.openedViaRandom = true;
    openModal(pick.id);
  }

  function resetFilters() {
    state.search = "";
    state.mediaType = "";
    state.stateFilter = "";
    state.format = "";
    state.genre = "";
    state.decade = "";
    state.sort = "title";
    syncControls();
    onFiltersChanged();
  }

  function onFiltersChanged() {
    filterAndSort();
    renderGrid();
    syncHash();
  }

  function syncMobileFilterPlacement() {
    const mobile = window.innerWidth <= 760;
    if (mobile && els.filterBar.parentElement !== els.mobileDrawerBody) {
      els.mobileDrawerBody.appendChild(els.filterBar);
    } else if (!mobile && els.filterBar.parentElement !== els.topbarInner) {
      els.topbarInner.insertBefore(els.filterBar, els.activeChips);
      els.mobileDrawer.classList.remove("open");
      els.mobileDrawerBackdrop.hidden = true;
    }
  }

  function populateDropdowns() {
    const genres = new Set(state.genres);
    const decades = new Set();
    for (const m of state.movies) {
      for (const g of m.genres || []) genres.add(g);
      if (m.year && m.year >= 1900) decades.add(Math.floor(m.year / 10) * 10);
    }
    Array.from(genres).sort().forEach((g) => {
      const opt = document.createElement("option");
      opt.value = g;
      opt.textContent = g;
      els.genreFilter.appendChild(opt);
    });
    Array.from(decades).sort((a, b) => b - a).forEach((d) => {
      const opt = document.createElement("option");
      opt.value = String(d);
      opt.textContent = `${d}s`;
      els.decadeFilter.appendChild(opt);
    });
  }

  els.searchInput.addEventListener("input", () => { state.search = els.searchInput.value; syncControls(); onFiltersChanged(); });
  els.typePills.forEach((btn) => btn.addEventListener("click", () => {
    state.mediaType = btn.dataset.type || "";
    syncControls();
    onFiltersChanged();
  }));
  els.statePills.forEach((btn) => btn.addEventListener("click", () => {
    state.stateFilter = btn.dataset.state || "";
    syncControls();
    onFiltersChanged();
  }));
  els.formatPills.forEach((btn) => btn.addEventListener("click", () => {
    state.format = btn.dataset.format || "";
    syncControls();
    onFiltersChanged();
  }));
  els.genreFilter.addEventListener("change", () => { state.genre = els.genreFilter.value; syncControls(); onFiltersChanged(); });
  els.decadeFilter.addEventListener("change", () => { state.decade = els.decadeFilter.value; syncControls(); onFiltersChanged(); });
  els.sortSelect.addEventListener("change", () => { state.sort = els.sortSelect.value; onFiltersChanged(); });
  els.clearAllBtn.addEventListener("click", resetFilters);
  els.emptyResetBtn.addEventListener("click", resetFilters);
  els.randomBtn.addEventListener("click", pickRandom);
  els.mobileRandomBtn.addEventListener("click", pickRandom);

  els.mobileFilterBtn.addEventListener("click", () => {
    els.mobileDrawerBackdrop.hidden = false;
    els.mobileDrawer.classList.add("open");
    els.mobileDrawer.setAttribute("aria-hidden", "false");
  });
  const closeDrawer = () => {
    els.mobileDrawer.classList.remove("open");
    els.mobileDrawerBackdrop.hidden = true;
    els.mobileDrawer.setAttribute("aria-hidden", "true");
  };
  els.closeMobileDrawerBtn.addEventListener("click", closeDrawer);
  els.mobileApplyBtn.addEventListener("click", closeDrawer);
  els.mobileDrawerBackdrop.addEventListener("click", closeDrawer);
  els.mobileClearBtn.addEventListener("click", resetFilters);

  els.modalCloseBtn.addEventListener("click", closeModal);
  els.modalBackdrop.addEventListener("click", (e) => { if (e.target === els.modalBackdrop) closeModal(); });
  els.modalPrevBtn.addEventListener("click", () => stepModal(-1));
  els.modalNextBtn.addEventListener("click", () => stepModal(1));
  els.modalRollAgainBtn.addEventListener("click", pickRandom);
  els.modalCopyLinkBtn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(window.location.href);
      els.modalCopyLinkBtn.textContent = "Copied!";
      setTimeout(() => { els.modalCopyLinkBtn.textContent = "Copy Link"; }, 1600);
    } catch {}
  });

  document.addEventListener("keydown", (e) => {
    if (els.modalBackdrop.hidden) return;
    if (e.key === "Escape") closeModal();
    else if (e.key === "ArrowLeft") stepModal(-1);
    else if (e.key === "ArrowRight") stepModal(1);
  });

  window.addEventListener("resize", syncMobileFilterPlacement);
  window.addEventListener("hashchange", () => {
    readHash();
    syncControls();
    filterAndSort();
    renderGrid();
    if (state.activeMovieId) openModal(state.activeMovieId);
  });

  async function init() {
    syncMobileFilterPlacement();
    readHash();
    const resp = await fetch("movies.json", { cache: "no-store" });
    const data = await resp.json();
    state.movies = data.movies || [];
    state.genres = data.genres || [];
    if (data.site_title) {
      document.title = data.site_title;
      els.siteTitle.textContent = data.site_title;
    }
    if (data.home_url) els.homeLink.href = data.home_url;
    if (data.generated_at) {
      els.footerMeta.textContent = `Updated ${new Date(data.generated_at).toLocaleDateString()} · ${state.movies.length} movies`;
    }
    populateDropdowns();
    syncControls();
    filterAndSort();
    renderGrid();
    if (state.activeMovieId) openModal(state.activeMovieId);
  }

  init().catch((err) => {
    els.liveCount.textContent = "Failed to load movies.json";
    console.error(err);
  });
})();
