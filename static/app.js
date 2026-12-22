/* RentLens — Frontend Application */
(() => {
  const $ = (id) => document.getElementById(id);
  const exactInputForSlider = (id) => document.querySelector(`[data-slider="${id}"]`);
  const getAssumptionValue = (id) => {
    const input = exactInputForSlider(id);
    return Number((input ? input.value : $(id).value) || 0);
  };
  const setAssumptionValue = (id, value) => {
    const input = exactInputForSlider(id);
    if (input) input.value = value;
    $(id).value = value;
  };
  const syncExactValueFromSlider = (id) => {
    const input = exactInputForSlider(id);
    if (input) {
      const value = $(id).value;
      input.value = id === "inRate" ? Number(value).toFixed(2) : value;
    }
  };

  let state = {
    report: null,
    recomputeTimer: null,
    annualTaxOverride: null,
    settings: null,
  };

  // --- Formatters ---
  const fmtMoney = (v, decimals = 0) => {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    const sign = n < 0 ? "-" : "";
    return `${sign}$${Math.abs(n).toLocaleString("en-US", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    })}`;
  };
  const fmtSignedMoney = (v) => {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    if (n === 0) return "$0";
    return `${n > 0 ? "+" : "-"}$${Math.abs(n).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
  };
  const fmtPct = (v, dec = 2) => (v === null || v === undefined ? "—" : `${Number(v).toFixed(dec)}%`);
  const escapeHtml = (s) =>
    String(s ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));

  const toast = (msg) => {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.add("hidden"), 2800);
  };

  const api = async (path, options = {}) => {
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    if (!res.ok) {
      let msg = `Request failed (${res.status})`;
      try {
        const j = await res.json();
        if (j.error) msg = j.error;
      } catch (_) {}
      throw new Error(msg);
    }
    return res.json();
  };

  // --- Modals ---
  const openModal = (id) => $(id).classList.remove("hidden");
  const closeModal = (id) => $(id).classList.add("hidden");
  document.querySelectorAll(".modal [data-close]").forEach((el) => {
    el.addEventListener("click", () => el.closest(".modal").classList.add("hidden"));
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      document.querySelectorAll(".modal:not(.hidden)").forEach((m) => m.classList.add("hidden"));
    }
  });

  // --- Theme ---
  if (localStorage.getItem("rentlens_theme") === "dark") document.body.classList.add("dark");
  $("themeBtn").addEventListener("click", () => {
    document.body.classList.toggle("dark");
    localStorage.setItem("rentlens_theme", document.body.classList.contains("dark") ? "dark" : "light");
    if (state.report) renderProjections(state.report.financials.projections);
  });

  // --- Load Settings / Status Pill ---
  const refreshSettings = async () => {
    try {
      const s = await api("/api/settings");
      state.settings = s;
      const publicDemo = s.public_demo_mode === true;
      const syntheticMode = s.public_synthetic_mode === true;
      ["savedBtn", "settingsBtn", "saveReportBtn"].forEach((id) => {
        $(id).classList.toggle("hidden", publicDemo);
      });
      $("refreshLiveBtn").textContent = syntheticMode ? "Refresh Demo Data" : "Refresh Live Data";
      $("emptyConnectBtn")?.classList.toggle("hidden", publicDemo);
      if (syntheticMode) {
        $("welcomeLead").textContent = "Enter a U.S. property address to try the underwriting workflow. Property details and rental comps are synthetic; results are for testing only.";
        $("dataFeatureTitle").textContent = "Public Demo · Synthetic Data";
        $("dataFeatureText").textContent = "No live property records or rental comps are fetched. Address lookup may use public Census or OpenStreetMap geocoding. Settings and saved deals are disabled.";
      } else if (publicDemo) {
        const liveProviderAvailable = s.homeharvest_available || s.rentcast_configured;
        $("welcomeLead").textContent = liveProviderAvailable
          ? "Search a U.S. property address for live property records and rental comps where available. Adjust the assumptions and comps on this page; shared settings and saved deals are disabled."
          : "Live property data is temporarily unavailable. You can still explore the analysis controls, but no synthetic property details or comps will be substituted.";
        $("dataFeatureTitle").textContent = liveProviderAvailable
          ? "Public Demo · Live Property Data"
          : "Public Demo · Live Data Unavailable";
        $("dataFeatureText").textContent = liveProviderAvailable
          ? `Property lookups use HomeHarvest when available; records and photos may be incomplete or unavailable. Address searches are sent to the data provider. ${s.census_key_configured ? "Census ACS neighborhood data is configured." : "Neighborhood statistics require a server-side Census API key, which is not configured."} Settings and saved deals are disabled.`
          : "No live property provider is currently available. No synthetic property details or comps are substituted. Settings and saved deals are disabled.";
      }
      updateDataModePill(state.report?.data_mode || null);
      $("rcKeyStatus").textContent = s.rentcast_configured ? `Connected (${s.rentcast_key_preview})` : "Not set";
      $("rcKeyStatus").className = `tag ${s.rentcast_configured ? "tag-leased" : "tag-inactive"}`;
      $("csKeyStatus").textContent = s.census_key_configured ? "Configured" : "Server-side key not configured";
      $("cacheStatsText").textContent = `${s.cache?.total_entries || 0} cached API response(s) stored locally.`;
    } catch (_) {}
  };

  const updateDataModePill = (mode) => {
    const pill = $("dataModePill");
    if (state.settings?.public_synthetic_mode) {
      pill.textContent = "Public Demo · Synthetic Property Data";
      pill.className = "pill pill-amber";
    } else if (mode === "homeharvest_live") {
      pill.textContent = "Live HomeHarvest Data";
      pill.className = "pill pill-green";
    } else if (mode === "rentcast_live") {
      pill.textContent = "Live RentCast + Census";
      pill.className = "pill pill-green";
    } else if (mode === "live_census_manual_comps") {
      pill.textContent = "Live Census · Needs Comps";
      pill.className = "pill pill-blue";
    } else if (mode === "manual_only") {
      pill.textContent = "Manual Mode · Needs Comps";
      pill.className = "pill pill-amber";
    } else if (mode === "census_plus_sample") {
      pill.textContent = "DEMO: Census + Sample";
      pill.className = "pill pill-amber";
    } else if (mode === "sample_demo") {
      pill.textContent = "DEMO: Sample Data";
      pill.className = "pill pill-amber";
    } else if (state.settings?.homeharvest_available) {
      pill.textContent = "HomeHarvest Live Ready";
      pill.className = "pill pill-green";
    } else if (state.settings?.rentcast_configured) {
      pill.textContent = "RentCast Ready";
      pill.className = "pill pill-green";
    } else if (state.settings?.public_demo_mode) {
      pill.textContent = "Live Data Unavailable";
      pill.className = "pill pill-amber";
    } else {
      pill.textContent = "Needs RentCast Key";
      pill.className = "pill pill-blue";
    }
  };

  // --- Core Analyze & Recompute ---
  const runAnalyze = async (address, priceOverride = null, forceDemo = false, bypassCache = false) => {
    if (!address || !address.trim()) return;
    $("errorBanner").classList.add("hidden");
    $("loadingBanner").classList.remove("hidden");
    $("loadingText").textContent = forceDemo || state.settings?.public_synthetic_mode
      ? "Loading demo market..."
      : "Fetching live property record, direct rental comps, and sold comps via HomeHarvest...";
    $("analyzeBtn").disabled = true;
    state.annualTaxOverride = null;

    try {
      const overrides = {};
      if (priceOverride && Number(priceOverride) > 0) overrides.purchase_price = Number(priceOverride);
      const report = await api("/api/analyze", {
        method: "POST",
        body: JSON.stringify({ address: address.trim(), overrides, force_demo: forceDemo, bypass_cache: bypassCache }),
      });
      state.report = report;
      $("welcomeState").classList.add("hidden");
      $("reportRoot").classList.remove("hidden");
      syncInputsFromReport(report);
      renderReport(report);
      refreshSettings();
    } catch (err) {
      $("errorBanner").textContent = err.message;
      $("errorBanner").classList.remove("hidden");
    } finally {
      $("loadingBanner").classList.add("hidden");
      $("analyzeBtn").disabled = false;
    }
  };

  const collectAssumptionsFromUI = () => {
    const numOrNull = (id) => {
      const raw = $(id).value.trim();
      return raw === "" ? null : Number(raw);
    };
    return {
      down_payment_pct: getAssumptionValue("inDown"),
      interest_rate_pct: getAssumptionValue("inRate"),
      loan_term_years: getAssumptionValue("inTerm"),
      closing_costs_pct: getAssumptionValue("inClosing"),
      rehab_budget: getAssumptionValue("inRehab"),
      property_tax_rate_pct: getAssumptionValue("inTaxRate"),
      annual_insurance: getAssumptionValue("inInsurance"),
      monthly_hoa: getAssumptionValue("inHoa"),
      monthly_utilities: getAssumptionValue("inUtilities"),
      vacancy_pct: getAssumptionValue("inVacancy"),
      maintenance_pct: getAssumptionValue("inMaint"),
      capex_pct: getAssumptionValue("inCapex"),
      management_pct: getAssumptionValue("inMgmt"),
      selling_costs_pct: getAssumptionValue("inSellingCosts"),
      target_coc_pct: getAssumptionValue("inTargetCoc"),
      target_dscr: getAssumptionValue("inTargetDscr"),
      annual_appreciation_pct: getAssumptionValue("inApprec"),
      annual_rent_growth_pct: getAssumptionValue("inRentGrowth"),
      annual_expense_growth_pct: getAssumptionValue("inExpGrowth"),
      max_radius_miles: Number($("ctrlRadius").value || 2.0),
      max_days_old: Number($("ctrlDays").value || 180),
      include_inactive: $("ctrlIncludeInactive").checked,
      bed_adjustment: numOrNull("ctrlBedAdj"),
      bath_adjustment: numOrNull("ctrlBathAdj"),
      sqft_adjustment: numOrNull("ctrlSqftAdj"),
      annual_tax_override: state.annualTaxOverride,
    };
  };

  const refreshDownPaymentAmount = () => {
    const price = Number($("inPrice").value);
    const percentage = getAssumptionValue("inDown");
    $("inDown").value = String(percentage);
    const amount = price > 0 ? Math.round(price * percentage / 100) : 0;
    $("inDownAmount").value = String(amount);
    $("inDownAmount").max = price > 0 ? String(price) : "";
  };

  const updateDownPaymentFromAmount = (commit = false) => {
    const input = $("inDownAmount");
    const price = Number($("inPrice").value);
    const raw = input.value.trim();
    if (!raw && !commit) return false;
    if (!Number.isFinite(Number(raw)) || price <= 0) return false;

    const amount = Math.max(0, Math.min(price, Number(raw)));
    setAssumptionValue("inDown", ((amount / price) * 100).toFixed(6));
    if (commit) {
      input.value = String(Math.round(price * getAssumptionValue("inDown") / 100));
    }
    return true;
  };

  const scheduleRecompute = (delay = 140) => {
    clearTimeout(state.recomputeTimer);
    state.recomputeTimer = setTimeout(doRecompute, delay);
  };

  const doRecompute = async () => {
    if (!state.report) return;
    const assumptions = collectAssumptionsFromUI();
    const subj = { ...state.report.subject };
    const priceVal = Number($("inPrice").value);
    if (priceVal > 0) subj.purchase_price = priceVal;

    try {
      const updated = await api("/api/recompute", {
        method: "POST",
        body: JSON.stringify({
          ...state.report,
          subject: subj,
          comps: state.report.comp_analysis.comps,
          assumptions,
        }),
      });
      state.report = updated;
      renderReport(updated);
    } catch (err) {
      toast(`Recalculate error: ${err.message}`);
    }
  };

  const syncInputsFromReport = (report) => {
    const fin = report.financials;
    const a = fin.assumptions;
    const ca = report.comp_analysis;
    $("inPrice").value = Math.round(fin.base.purchase_price || 0);
    setAssumptionValue("inRehab", a.rehab_budget ?? 0);
    setAssumptionValue("inDown", a.down_payment_pct ?? 20);
    refreshDownPaymentAmount();
    setAssumptionValue("inRate", a.interest_rate_pct ?? 6.75);
    setAssumptionValue("inTerm", a.loan_term_years ?? 30);
    setAssumptionValue("inClosing", a.closing_costs_pct ?? 3);
    setAssumptionValue("inTaxRate", a.property_tax_rate_pct ?? 1.25);
    $("inTax").value = Math.round(fin.annual_tax_used || 0);
    setAssumptionValue("inInsurance", a.annual_insurance ?? 1650);
    setAssumptionValue("inHoa", a.monthly_hoa ?? 0);
    setAssumptionValue("inUtilities", a.monthly_utilities ?? 0);
    setAssumptionValue("inVacancy", a.vacancy_pct ?? 6);
    setAssumptionValue("inMaint", a.maintenance_pct ?? 6);
    setAssumptionValue("inCapex", a.capex_pct ?? 6);
    setAssumptionValue("inMgmt", a.management_pct ?? 0);
    setAssumptionValue("inSellingCosts", a.selling_costs_pct ?? 6);
    setAssumptionValue("inTargetCoc", a.target_coc_pct ?? 8);
    setAssumptionValue("inTargetDscr", a.target_dscr ?? 1.25);
    setAssumptionValue("inApprec", a.annual_appreciation_pct ?? 3.2);
    setAssumptionValue("inRentGrowth", a.annual_rent_growth_pct ?? 3.0);
    setAssumptionValue("inExpGrowth", a.annual_expense_growth_pct ?? 2.5);

    $("ctrlRadius").value = a.max_radius_miles ?? 2.0;
    $("lblRadius").textContent = `${Number(a.max_radius_miles ?? 2.0).toFixed(2).replace(/\.00$/, ".0")} mi`;
    $("ctrlDays").value = a.max_days_old ?? 180;
    $("lblDays").textContent = `${a.max_days_old ?? 180} d`;
    $("ctrlIncludeInactive").checked = a.include_inactive !== false;
    $("ctrlBedAdj").value = a.bed_adjustment !== null && a.bed_adjustment !== undefined ? a.bed_adjustment : ca.adjustment_rates.bed_adjustment;
    $("ctrlBathAdj").value = a.bath_adjustment !== null && a.bath_adjustment !== undefined ? a.bath_adjustment : ca.adjustment_rates.bath_adjustment;
    $("ctrlSqftAdj").value = a.sqft_adjustment !== null && a.sqft_adjustment !== undefined ? a.sqft_adjustment : ca.adjustment_rates.sqft_adjustment;
  };

  // --- Render Full Report ---
  const renderReport = (report) => {
    const s = report.subject;
    const ca = report.comp_analysis;
    const fin = report.financials;
    const base = fin.base;
    const k = base.kpis;
    const v = fin.verdict;
    const mao = fin.max_allowable_offer;

    updateDataModePill(report.data_mode);

    // Notices
    const nb = $("noticesBar");
    if (report.notices && report.notices.length) {
      nb.innerHTML = report.notices.map((n) => `<div class="notice-item">⚠ ${escapeHtml(n)}</div>`).join("");
      nb.classList.remove("hidden");
    } else {
      nb.classList.add("hidden");
    }

    // Hero
    const vb = $("verdictBadge");
    vb.textContent = v.rating;
    vb.className = `verdict-badge verdict-${v.color}`;
    $("heroSourceTag").textContent =
      report.data_mode === "homeharvest_live" ? "Live HomeHarvest (Realtor/MLS)" :
      report.data_mode === "rentcast_live" ? "Live Property + Comps" :
      report.data_mode === "live_census_manual_comps" ? "Real Census · Add Comps" :
      report.data_mode === "manual_only" ? "Manual Entry · No Fake Data" :
      report.data_mode === "census_plus_sample" ? "DEMO: Live Census + Sample Comps" : "DEMO: Sample Data";
    $("heroAddress").textContent = s.formatted_address || s.address;
    $("heroSpecs").textContent = [
      s.property_type,
      `${s.bedrooms} bd / ${s.bathrooms} ba`,
      `${Number(s.square_footage || 0).toLocaleString()} sq ft`,
      s.year_built ? `Built ${s.year_built}` : null,
      s.list_price ? `List ${fmtMoney(s.list_price)}${s.listing_status ? ` (${s.listing_status})` : ""}` : null,
      s.estimated_value ? `Est. Value ${fmtMoney(s.estimated_value)}` : null,
      s.last_sale_price ? `Last Sold ${fmtMoney(s.last_sale_price)}${s.last_sale_date ? ` (${s.last_sale_date})` : ""}` : null,
      s.mls_id ? `MLS #${s.mls_id}` : null,
    ].filter(Boolean).join("  ·  ");
    $("heroSummary").textContent = v.summary;

    const viewLink = $("viewSubjectLink");
    if (s.property_url) {
      viewLink.href = s.property_url;
      viewLink.classList.remove("hidden");
    } else {
      viewLink.classList.add("hidden");
    }

    const photoWrap = $("heroPhotoWrap");
    const photoImg = $("heroPhoto");
    photoImg.onerror = () => photoWrap.classList.add("hidden");
    if (s.primary_photo) {
      photoImg.src = s.primary_photo;
      photoWrap.classList.remove("hidden");
    } else {
      photoImg.removeAttribute("src");
      photoWrap.classList.add("hidden");
    }

    renderScoreGauge(v.score, v.color);

    $("kpiRent").textContent = `${fmtMoney(ca.estimated_rent)}/mo`;
    $("kpiRentRange").textContent = `Range ${fmtMoney(ca.rent_low)} – ${fmtMoney(ca.rent_high)}`;

    const cfEl = $("kpiCashFlow");
    cfEl.textContent = `${fmtSignedMoney(base.monthly.cash_flow)}/mo`;
    cfEl.className = `hkpi-value ${base.monthly.cash_flow >= 0 ? "text-green" : "text-red"}`;
    $("kpiCashFlowYr").textContent = `${fmtSignedMoney(base.annual.cash_flow)}/yr net`;

    const cocEl = $("kpiCoC");
    cocEl.textContent = fmtPct(k.cash_on_cash_pct, 1);
    cocEl.className = `hkpi-value ${k.cash_on_cash_pct >= fin.assumptions.target_coc_pct ? "text-green" : k.cash_on_cash_pct >= 0 ? "" : "text-red"}`;
    $("kpiCashNeeded").textContent = `${fmtMoney(base.total_cash_needed)} cash needed`;

    $("kpiCapRate").textContent = fmtPct(k.cap_rate_pct, 2);
    $("kpiNoi").textContent = `NOI ${fmtMoney(base.annual.noi)}/yr`;

    const dscrEl = $("kpiDscr");
    dscrEl.textContent = `${k.dscr.toFixed(2)}x`;
    dscrEl.className = `hkpi-value ${k.dscr >= fin.assumptions.target_dscr ? "text-green" : k.dscr >= 1.0 ? "text-amber" : "text-red"}`;
    $("kpiOnePct").textContent = `1% Rule: ${k.one_percent_ratio_pct.toFixed(2)}%`;

    $("kpiMao").textContent = mao.for_target_coc ? fmtMoney(mao.for_target_coc) : "N/A";
    if (mao.for_target_coc) {
      const diff = base.purchase_price - mao.for_target_coc;
      $("kpiPriceDelta").textContent = diff <= 0 ? `${fmtMoney(Math.abs(diff))} below target` : `${fmtMoney(diff)} above target`;
    } else {
      $("kpiPriceDelta").textContent = `For ${fin.assumptions.target_coc_pct}% CoC target`;
    }

    // Score Breakdown
    $("scoreBreakdown").innerHTML = v.breakdown.map((b) => {
      const pct = Math.max(0, Math.min(100, (b.score / b.max) * 100));
      const color = pct >= 75 ? "var(--green)" : pct >= 50 ? "var(--primary)" : pct >= 30 ? "var(--amber)" : "var(--red)";
      return `
        <div>
          <div class="bd-row-head"><span>${escapeHtml(b.label)}</span><span>${b.score.toFixed(1)} / ${b.max}</span></div>
          <div class="bd-track"><div class="bd-fill" style="width:${pct}%;background:${color};"></div></div>
        </div>
      `;
    }).join("");

    $("prosList").innerHTML = v.pros.map((p) => `<li>${escapeHtml(p)}</li>`).join("");
    $("risksList").innerHTML = v.risks.map((r) => `<li>${escapeHtml(r)}</li>`).join("");

    // Comp Summary
    $("csWeighted").textContent = `${fmtMoney(ca.weighted_adjusted_rent)}/mo`;
    const bench = report.provider_benchmark;
    $("csBench").textContent = bench?.rent ? `RentCast AVM: ${fmtMoney(bench.rent)}/mo` : `Auto blend: ${fmtMoney(ca.estimated_rent)}/mo`;
    $("csMedians").textContent = `${fmtMoney(ca.median_raw_rent)} → ${fmtMoney(ca.median_adjusted_rent)}`;
    $("csPpsf").textContent = `Estimated $${ca.rent_per_sqft.toFixed(2)} / sq ft`;
    $("csRange").textContent = `${fmtMoney(ca.rent_low)} – ${fmtMoney(ca.rent_high)}`;
    $("csSpread").textContent = `${ca.spread_pct}% spread (${ca.dispersion_cv_pct || 0}% CV)`;
    $("csConfidence").textContent = `${ca.confidence_score}/100 (${ca.confidence_label})`;
    $("csActiveCount").textContent = `${ca.active_comp_count} active / ${ca.total_comp_count} total${ca.outlier_count ? ` (${ca.outlier_count} outlier)` : ""}`;
    $("confFactors").innerHTML = (ca.confidence_factors || []).map((f) => `<span class="conf-chip">${escapeHtml(f)}</span>`).join("");

    // Tax source badge
    const taxSourceBadge = $("taxSourceBadge");
    taxSourceBadge.textContent = fin.tax_source;
    taxSourceBadge.classList.toggle("hidden", fin.tax_source.startsWith("Estimated"));

    renderCompsRadar(s, ca.comps, Number($("ctrlRadius").value || 2.0));
    renderCompsTable(ca.comps);
    renderPnl(base);
    renderSensitivity(fin.sensitivity);
    renderMao(mao, base.purchase_price, fin.assumptions);
    renderMarket(report.market, ca.estimated_rent, v.rent_to_income_pct);
    renderSaleComps(s, report.sale_comps, base.purchase_price);
    renderProjections(fin.projections);
  };

  // --- SVG Deal Score Gauge ---
  const renderScoreGauge = (score, colorKey) => {
    const colorMap = { green: "#059669", teal: "#0d9488", amber: "#d97706", red: "#dc2626" };
    const col = colorMap[colorKey] || "#1d4ed8";
    const r = 62;
    const circ = 2 * Math.PI * r;
    const offset = circ * (1 - Math.max(0, Math.min(100, score)) / 100);
    $("scoreGauge").innerHTML = `
      <circle cx="80" cy="80" r="${r}" fill="none" stroke="var(--border)" stroke-width="14" />
      <circle cx="80" cy="80" r="${r}" fill="none" stroke="${col}" stroke-width="14"
        stroke-linecap="round" stroke-dasharray="${circ}" stroke-dashoffset="${offset}"
        transform="rotate(-90 80 80)" style="transition:stroke-dashoffset 0.45s ease;" />
      <text x="80" y="79" text-anchor="middle" fill="var(--text)" font-size="38" font-weight="800" font-family="inherit">${score}</text>
      <text x="80" y="100" text-anchor="middle" fill="var(--text-soft)" font-size="13" font-weight="600">/ 100</text>
    `;
  };

  // --- Interactive SVG Comp Proximity Radar ---
  const renderCompsRadar = (subject, comps, maxRadius) => {
    const svg = $("compRadar");
    const tip = $("radarTooltip");
    const W = 380, H = 280, cx = W / 2, cy = H / 2, maxPx = 114;
    const plotRadius = Math.max(maxRadius, ...comps.map((c) => c.distance_miles || 0), 1.0);
    const scaleRadius = Math.min(Math.max(maxRadius * 1.15, 1.5), Math.max(plotRadius * 1.05, 1.5));

    const rings = [0.25, 0.5, 0.75, 1.0].map((f) => {
      const rPx = maxPx * f;
      const mi = (scaleRadius * f).toFixed(2).replace(/\.00$/, "");
      return `
        <circle cx="${cx}" cy="${cy}" r="${rPx}" fill="none" stroke="var(--border-strong)" stroke-dasharray="${f === 1 ? "none" : "3 3"}" stroke-width="1" />
        <text x="${cx + 4}" y="${cy - rPx + 11}" fill="var(--text-soft)" font-size="9.5" font-weight="600">${mi} mi</text>
      `;
    }).join("");

    const activeRingPx = Math.min(maxPx, (maxRadius / scaleRadius) * maxPx);
    const activeRing = `<circle cx="${cx}" cy="${cy}" r="${activeRingPx}" fill="rgba(29,78,216,0.05)" stroke="var(--primary)" stroke-width="1.2" stroke-dasharray="5 3" />`;

    const cross = `
      <line x1="${cx - maxPx - 8}" y1="${cy}" x2="${cx + maxPx + 8}" y2="${cy}" stroke="var(--border)" stroke-width="1"/>
      <line x1="${cx}" y1="${cy - maxPx - 8}" x2="${cx}" y2="${cy + maxPx + 8}" stroke="var(--border)" stroke-width="1"/>
      <text x="${cx}" y="${cy - maxPx - 12}" text-anchor="middle" fill="var(--text-soft)" font-size="10" font-weight="700">N</text>
      <text x="${cx}" y="${cy + maxPx + 19}" text-anchor="middle" fill="var(--text-soft)" font-size="10" font-weight="700">S</text>
      <text x="${cx + maxPx + 16}" y="${cy + 3}" text-anchor="middle" fill="var(--text-soft)" font-size="10" font-weight="700">E</text>
      <text x="${cx - maxPx - 16}" y="${cy + 3}" text-anchor="middle" fill="var(--text-soft)" font-size="10" font-weight="700">W</text>
    `;

    const cosLat = subject.latitude ? Math.cos((subject.latitude * Math.PI) / 180) : 0.8;
    const pins = comps.map((c, i) => {
      let dx = 0, dy = 0;
      if (subject.latitude != null && subject.longitude != null && c.latitude != null && c.longitude != null) {
        const eastMi = (c.longitude - subject.longitude) * 69.0 * cosLat;
        const northMi = (c.latitude - subject.latitude) * 69.0;
        dx = (eastMi / scaleRadius) * maxPx;
        dy = -(northMi / scaleRadius) * maxPx;
      } else {
        const ang = (i * 2.39996) % (2 * Math.PI);
        const rad = ((c.distance_miles || 0.4) / scaleRadius) * maxPx;
        dx = Math.cos(ang) * rad;
        dy = Math.sin(ang) * rad;
      }
      const d = Math.hypot(dx, dy);
      if (d > maxPx) {
        dx = (dx / d) * maxPx;
        dy = (dy / d) * maxPx;
      }
      const px = cx + dx;
      const py = cy + dy;
      const inactive = Boolean(c.filtered_out_reason) || c.is_outlier;
      let fill = "#2563eb";
      if (inactive) fill = "#94a3b8";
      else if (c.source === "manual") fill = "#7c3aed";
      else if ((c.status || "").toLowerCase() === "leased") fill = "#059669";
      const radPx = inactive ? 5 : Math.max(5.5, Math.min(11, 5 + (c.weight_pct || 0) * 0.25));
      return `<circle class="radar-pin" data-cid="${escapeHtml(c.id)}" cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="${radPx.toFixed(1)}" fill="${fill}" fill-opacity="${inactive ? 0.55 : 0.9}" stroke="#fff" stroke-width="1.5" style="cursor:pointer;" />`;
    }).join("");

    const subjPin = `
      <circle cx="${cx}" cy="${cy}" r="9" fill="#ef4444" fill-opacity="0.22" />
      <circle cx="${cx}" cy="${cy}" r="5.5" fill="#ef4444" stroke="#fff" stroke-width="1.8" />
    `;

    svg.innerHTML = cross + activeRing + rings + pins + subjPin;

    svg.querySelectorAll(".radar-pin").forEach((pin) => {
      const cid = pin.getAttribute("data-cid");
      const comp = comps.find((x) => x.id === cid);
      if (!comp) return;
      pin.addEventListener("mouseenter", (e) => {
        const rect = svg.parentElement.getBoundingClientRect();
        tip.innerHTML = `
          <strong>${escapeHtml(comp.address)}</strong><br/>
          ${comp.bedrooms}bd/${comp.bathrooms}ba · ${Number(comp.square_footage).toLocaleString()} sf · ${comp.distance_miles == null ? "Distance unavailable" : `${comp.distance_miles.toFixed(2)} mi`}<br/>
          Raw: ${fmtMoney(comp.rent)} → Adj: <b>${fmtMoney(comp.adjusted_rent)}</b> (${comp.weight_pct.toFixed(1)}% wt)
        `;
        tip.style.left = `${Math.min(rect.width - 230, Math.max(8, e.clientX - rect.left + 12))}px`;
        tip.style.top = `${Math.max(8, e.clientY - rect.top - 52)}px`;
        tip.classList.remove("hidden");
        const row = document.querySelector(`tr[data-cid="${CSS.escape(cid)}"]`);
        if (row) row.classList.add("is-highlight");
      });
      pin.addEventListener("mouseleave", () => {
        tip.classList.add("hidden");
        const row = document.querySelector(`tr[data-cid="${CSS.escape(cid)}"]`);
        if (row) row.classList.remove("is-highlight");
      });
    });
  };

  // --- Direct Comps Table ---
  const renderCompsTable = (comps) => {
    const tbody = $("compsTbody");
    if (!comps.length) {
      const s = state.report?.subject || {};
      const publicDemo = state.settings?.public_demo_mode === true;
      const q = encodeURIComponent(s.formatted_address || s.address || "");
      const area = encodeURIComponent([s.city, s.state, s.zip_code].filter(Boolean).join(" ") || s.address || "");
      const zipQ = encodeURIComponent(s.zip_code || s.city || s.address || "");
      const connectButton = publicDemo
        ? ""
        : `<button type="button" class="btn btn-sm btn-primary" id="emptyConnectBtn">Connect RentCast Key</button>`;
      const compGuidance = publicDemo
        ? "No live rental comps were returned for this address and search window. Try a wider Max Radius or add/import comps below. No comps are fabricated."
        : `No live comps were returned. Connect a RentCast API key in Settings or look up active rentals nearby and add/paste them below.`;
      tbody.innerHTML = `
        <tr>
          <td colspan="13" style="padding:26px 20px;">
            <div style="max-width:760px;margin:0 auto;text-align:center;">
              <div style="font-weight:800;font-size:15px;margin-bottom:6px;">No Direct Comps Loaded Yet (Zero Fake Data Shown)</div>
              <p class="card-sub" style="margin-bottom:14px;">
                ${escapeHtml(compGuidance)}
              </p>
              <div style="display:flex;flex-wrap:wrap;gap:8px;justify-content:center;margin-bottom:14px;">
                ${connectButton}
                <button type="button" class="btn btn-sm btn-outline" id="emptyAddCompBtn">+ Add Direct Comp</button>
                <button type="button" class="btn btn-sm btn-outline" id="emptyImportCsvBtn">Paste / Import CSV</button>
                <button type="button" class="btn btn-sm btn-outline" id="emptyEditSpecsBtn">Edit Real Specs (Beds/Baths/SqFt)</button>
              </div>
              <div class="comp-meta">
                Quick research links:
                <a class="link-btn" target="_blank" rel="noopener" href="https://www.zillow.com/homes/for_rent/${zipQ}_rb/">Zillow Rentals (${escapeHtml(s.zip_code || "Area")})</a> ·
                <a class="link-btn" target="_blank" rel="noopener" href="https://www.redfin.com/zipcode/${zipQ}/apartments-for-rent">Redfin Rentals</a> ·
                <a class="link-btn" target="_blank" rel="noopener" href="https://www.google.com/search?q=${q}+redfin+OR+zillow">Look Up Subject Specs</a> ·
                <a class="link-btn" target="_blank" rel="noopener" href="https://www.apartments.com/${area}/">Apartments.com</a>
              </div>
            </div>
          </td>
        </tr>
      `;
      $("emptyConnectBtn")?.addEventListener("click", () => $("settingsBtn").click());
      $("emptyAddCompBtn")?.addEventListener("click", () => $("addCompBtn").click());
      $("emptyImportCsvBtn")?.addEventListener("click", () => $("importCsvBtn").click());
      $("emptyEditSpecsBtn")?.addEventListener("click", () => $("editSubjectBtn").click());
      return;
    }

    const adjPill = (label, val) => {
      if (!val || Math.abs(val) < 1) return "";
      const cls = val > 0 ? "adj-pos" : "adj-neg";
      return `<span class="adj-pill ${cls}">${label} ${val > 0 ? "+" : ""}${Math.round(val)}</span>`;
    };

    tbody.innerHTML = comps.map((c) => {
      const a = c.adjustments || {};
      const pills = [
        adjPill("Bd", a.bedrooms),
        adjPill("Ba", a.bathrooms),
        adjPill("SF", a.sqft),
        adjPill("Type", a.property_type),
        adjPill("Age", a.age),
      ].filter(Boolean).join("");
      const stLower = (c.status || "").toLowerCase();
      const stClass = c.source === "manual" ? "tag-manual" : stLower === "leased" ? "tag-leased" : stLower === "active" ? "tag-active" : "tag-inactive";
      const excluded = Boolean(c.filtered_out_reason) || c.is_outlier;
      const reason = c.is_outlier ? `<span class="tag tag-outlier" title="${escapeHtml(c.outlier_reason)}">Outlier</span>` :
                     c.filtered_out_reason && c.filtered_out_reason !== "Excluded by user" ? `<div class="comp-meta">${escapeHtml(c.filtered_out_reason)}</div>` : "";
      const checked = c.included !== false ? "checked" : "";
      const delBtn = c.source === "manual" ? `<button type="button" class="link-btn text-red" data-del-comp="${escapeHtml(c.id)}" title="Remove manual comp">✕</button>` : "";

      const urlLink = c.property_url ? `<a class="comp-link" href="${escapeHtml(c.property_url)}" target="_blank" rel="noopener">Listing ↗</a>` : "";
      return `
        <tr data-cid="${escapeHtml(c.id)}" class="${excluded ? "is-excluded" : ""}">
          <td class="col-check"><input type="checkbox" data-toggle-comp="${escapeHtml(c.id)}" ${checked} /></td>
          <td>
            <div class="comp-addr">${escapeHtml(c.address)}${urlLink}</div>
            <div class="comp-meta">${escapeHtml(c.property_type)}${c.year_built ? ` · ${c.year_built}` : ""}${c.notes ? ` · ${escapeHtml(c.notes)}` : ""}</div>
            ${reason}
          </td>
          <td><span class="tag ${stClass}">${escapeHtml(c.source === "manual" ? "Manual" : c.status)}</span></td>
          <td class="num">${c.distance_miles == null ? "—" : `${Number(c.distance_miles).toFixed(2)} mi`}</td>
          <td class="num">${c.bedrooms} / ${c.bathrooms}</td>
          <td class="num">${Number(c.square_footage || 0).toLocaleString()}</td>
          <td class="num">${c.days_old || 0}d</td>
          <td class="num">${fmtMoney(c.rent)}</td>
          <td><div class="adj-pills">${pills || '<span class="adj-zero">Exact match</span>'}</div></td>
          <td class="num"><strong>${fmtMoney(c.adjusted_rent)}</strong></td>
          <td class="num">$${Number(c.rent_per_sqft || 0).toFixed(2)}</td>
          <td class="num">
            <div class="wt-bar-wrap">
              <span>${c.weight_pct.toFixed(1)}%</span>
              <span class="wt-bar"><span style="width:${Math.min(100, c.weight_pct * 2.5)}%"></span></span>
            </div>
          </td>
          <td class="col-act">${delBtn}</td>
        </tr>
      `;
    }).join("");

    tbody.querySelectorAll("[data-toggle-comp]").forEach((cb) => {
      cb.addEventListener("change", () => {
        const cid = cb.getAttribute("data-toggle-comp");
        const comp = state.report.comp_analysis.comps.find((x) => x.id === cid);
        if (comp) {
          comp.included = cb.checked;
          doRecompute();
        }
      });
    });

    tbody.querySelectorAll("[data-del-comp]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const cid = btn.getAttribute("data-del-comp");
        state.report.comp_analysis.comps = state.report.comp_analysis.comps.filter((x) => x.id !== cid);
        doRecompute();
      });
    });
  };

  // --- Monthly P&L + Flow Bar ---
  const renderPnl = (base) => {
    const m = base.monthly;
    const rent = Math.max(1, m.gross_rent);
    const segs = [
      { label: "Mortgage P&I", val: m.mortgage_pi, color: "#1d4ed8" },
      { label: "Property Tax", val: m.property_tax, color: "#0284c7" },
      { label: "Insurance + HOA + Util", val: m.insurance + m.hoa + m.utilities, color: "#0ea5e9" },
      { label: "Vacancy", val: m.vacancy, color: "#d97706" },
      { label: "Maint + CapEx", val: m.maintenance + m.capex, color: "#f59e0b" },
      { label: "Management", val: m.management, color: "#7c3aed" },
    ];
    if (m.cash_flow > 0) segs.push({ label: "Net Cash Flow", val: m.cash_flow, color: "#059669" });
    const denom = Math.max(rent, segs.reduce((acc, s) => acc + s.val, 0));

    $("flowBar").innerHTML = segs
      .filter((s) => s.val > 0)
      .map((s) => `<div class="flow-seg" title="${s.label}: ${fmtMoney(s.val)}/mo" style="width:${(s.val / denom) * 100}%;background:${s.color};"></div>`)
      .join("");

    const rows = [
      ["Gross Comp Rent", fmtMoney(m.gross_rent), null, ""],
      ["− Vacancy Reserve", `-${fmtMoney(m.vacancy)}`, "#d97706", ""],
      ["Effective Gross Income", fmtMoney(m.effective_gross_income), null, "subtotal"],
      ["− Property Tax", `-${fmtMoney(m.property_tax)}`, "#0284c7", ""],
      ["− Insurance", `-${fmtMoney(m.insurance)}`, "#0ea5e9", ""],
      m.hoa > 0 ? ["− HOA Dues", `-${fmtMoney(m.hoa)}`, "#0ea5e9", ""] : null,
      m.utilities > 0 ? ["− Utilities / Lawn", `-${fmtMoney(m.utilities)}`, "#0ea5e9", ""] : null,
      ["− Maintenance & Repairs", `-${fmtMoney(m.maintenance)}`, "#f59e0b", ""],
      ["− CapEx Reserve", `-${fmtMoney(m.capex)}`, "#f59e0b", ""],
      ["− Property Management", `-${fmtMoney(m.management)}`, "#7c3aed", ""],
      ["Net Operating Income (NOI)", fmtMoney(m.noi), null, "subtotal"],
      ["− Mortgage P&I", `-${fmtMoney(m.mortgage_pi)}`, "#1d4ed8", ""],
      ["Monthly Cash Flow", fmtSignedMoney(m.cash_flow), m.cash_flow >= 0 ? "#059669" : "#dc2626", "total"],
    ].filter(Boolean);

    $("pnlTableWrap").innerHTML = rows.map(([lbl, val, sw, cls]) => `
      <div class="pnl-row ${cls}">
        <span class="pnl-lbl">${sw ? `<i class="pnl-swatch" style="background:${sw};"></i>` : ""}${lbl}</span>
        <strong class="${cls === "total" ? (m.cash_flow >= 0 ? "text-green" : "text-red") : ""}">${val}</strong>
      </div>
    `).join("") + `
      <div class="comp-meta mt-8">Break-even occupancy: <strong>${base.kpis.break_even_occupancy_pct}%</strong> · OpEx ratio: <strong>${base.kpis.opex_ratio_pct}%</strong> · GRM: <strong>${base.kpis.grm}x</strong></div>
    `;
  };

  // --- Sensitivity & MAO ---
  const renderSensitivity = (sens) => {
    $("sensitivityTbody").innerHTML = ["conservative", "target", "optimistic"].map((key) => {
      const r = sens[key];
      const cls = key === "target" ? 'style="font-weight:700;background:var(--surface-2);"' : "";
      return `
        <tr ${cls}>
          <td>${escapeHtml(r.label)}</td>
          <td class="num">${fmtMoney(r.monthly_rent)}</td>
          <td class="num ${r.cash_flow_monthly >= 0 ? "text-green" : "text-red"}">${fmtSignedMoney(r.cash_flow_monthly)}</td>
          <td class="num">${fmtPct(r.cash_on_cash_pct, 1)}</td>
          <td class="num">${fmtPct(r.cap_rate_pct, 2)}</td>
          <td class="num">${r.dscr.toFixed(2)}x</td>
        </tr>
      `;
    }).join("");
  };

  const renderMao = (mao, price, assumptions) => {
    const items = [
      ["Breakeven Cash Flow", mao.for_breakeven],
      [`Target ${assumptions.target_coc_pct}% CoC`, mao.for_target_coc],
      [`Target ${assumptions.target_dscr}x DSCR`, mao.for_target_dscr],
      ["1% Rule Benchmark", mao.for_one_percent_rule],
    ];
    $("maoGrid").innerHTML = items.map(([lbl, val]) => {
      const sub = val ? (price <= val ? `<div class="comp-meta text-green">Price meets target</div>` : `<div class="comp-meta text-amber">−${fmtMoney(price - val)} discount needed</div>`) : `<div class="comp-meta">Not feasible at terms</div>`;
      return `<div class="mao-box"><span>${escapeHtml(lbl)}</span><strong>${val ? fmtMoney(val) : "N/A"}</strong>${sub}</div>`;
    }).join("");
  };

  // --- Market Context ---
  const renderMarket = (mkt, estRent, rentToIncomePct) => {
    const zipMedRent = state.report?.subject?.zip_median_rent || null;
    const medRent = mkt.median_gross_rent || zipMedRent;
    $("marketGeoLabel").textContent = mkt.geography_name || (zipMedRent ? `ZIP ${state.report?.subject?.zip_code || ""} Benchmark` : "Neighborhood demographics");
    $("marketSourcePill").textContent = mkt.source === "us_census_acs" ? (mkt.data_year || "US Census ACS") : (zipMedRent ? "Realtor/HomeHarvest ZIP" : "Census Unavailable");
    $("marketSourcePill").title = mkt.notes || "";
    $("marketSourcePill").className = `pill ${(mkt.source === "us_census_acs" || zipMedRent) ? "pill-green" : "pill-amber"}`;

    const stats = [
      ["Median Gross Rent", medRent ? fmtMoney(medRent) : "N/A"],
      ["Median Home Value", mkt.median_home_value ? fmtMoney(mkt.median_home_value) : "N/A"],
      ["Median HH Income", mkt.median_household_income ? fmtMoney(mkt.median_household_income) : "N/A"],
      ["Renter-Occupied", mkt.renter_share_pct != null ? `${mkt.renter_share_pct}%` : "N/A"],
      ["Rental Vacancy", mkt.rental_vacancy_rate_pct != null ? `${mkt.rental_vacancy_rate_pct}%` : "N/A"],
      ["Rent-to-Income", rentToIncomePct != null ? `${rentToIncomePct}%` : "N/A"],
    ];
    $("marketStatsGrid").innerHTML = stats.map(([l, v]) => `<div class="mkt-box"><span>${l}</span><strong>${v}</strong></div>`).join("");

    let affText = "Add income benchmarks to gauge local renter affordability.";
    if (rentToIncomePct != null) {
      if (rentToIncomePct <= 30) {
        affText = `<strong>Strong Affordability:</strong> Target rent (${fmtMoney(estRent)}/mo) is <strong>${rentToIncomePct}%</strong> of local median household income — comfortably inside the 30% rent-burden rule.`;
      } else if (rentToIncomePct <= 37) {
        affText = `<strong>Moderate Affordability:</strong> Target rent (${fmtMoney(estRent)}/mo) equals <strong>${rentToIncomePct}%</strong> of median household income. Reasonable for larger single-family rentals, but monitor renewal pushback.`;
      } else {
        affText = `<strong>Stretched Affordability:</strong> Target rent (${fmtMoney(estRent)}/mo) takes <strong>${rentToIncomePct}%</strong> of local median household income. Verify tenant pool strength and competing concessions.`;
      }
    }
    $("affordabilityCallout").innerHTML = affText;
  };

  // --- Sale Comps ---
  const renderSaleComps = (s, saleComps, purchasePrice) => {
    $("valRangeLabel").textContent = s.estimated_value
      ? `Estimated value ${fmtMoney(s.estimated_value)} (Range: ${fmtMoney(s.value_low)} – ${fmtMoney(s.value_high)}) · Your price: ${fmtMoney(purchasePrice)}`
      : `Purchase price: ${fmtMoney(purchasePrice)}`;

    if (!saleComps || !saleComps.length) {
      $("saleCompsWrap").innerHTML = `<div class="callout">Connect a RentCast API key in Settings to pull live comparable home sales alongside your purchase price.</div>`;
      return;
    }

    $("saleCompsWrap").innerHTML = `
      <div class="table-wrap">
        <table class="data-table compact">
          <thead>
            <tr>
              <th>Sold / Active Comp</th>
              <th class="num">Dist</th>
              <th class="num">Bd/Ba</th>
              <th class="num">SqFt</th>
              <th class="num">Price</th>
              <th class="num">$/SF</th>
            </tr>
          </thead>
          <tbody>
            ${saleComps.map((c) => `
              <tr>
                <td><div class="comp-addr">${escapeHtml(c.address)}${c.property_url ? `<a class="comp-link" href="${escapeHtml(c.property_url)}" target="_blank" rel="noopener">↗</a>` : ""}</div><div class="comp-meta">${escapeHtml(c.status)} · ${c.days_old}d ago</div></td>
                <td class="num">${c.distance_miles == null ? "—" : Number(c.distance_miles).toFixed(2)}</td>
                <td class="num">${c.bedrooms}/${c.bathrooms}</td>
                <td class="num">${Number(c.square_footage || 0).toLocaleString()}</td>
                <td class="num"><strong>${fmtMoney(c.price)}</strong></td>
                <td class="num">$${Number(c.price_per_sqft || 0).toFixed(0)}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    `;
  };

  // --- 10-Year Projection SVG Chart + Table ---
  const renderProjections = (rows) => {
    if (!rows || !rows.length) return;
    const svg = $("projChart");
    const W = 680, H = 260, padL = 62, padR = 20, padT = 20, padB = 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const maxVal = Math.max(10000, ...rows.map((r) => Math.max(r.equity, r.equity + Math.max(0, r.cumulative_cash_flow))));
    const minVal = Math.min(0, ...rows.map((r) => r.cumulative_cash_flow));
    const span = maxVal - minVal;
    const yPx = (v) => padT + plotH * (1 - (v - minVal) / span);
    const xPx = (i) => padL + (plotW / rows.length) * (i + 0.5);
    const barW = Math.min(34, (plotW / rows.length) * 0.58);

    // Y gridlines
    const gridLines = [0, 0.25, 0.5, 0.75, 1.0].map((f) => {
      const val = minVal + span * f;
      const y = yPx(val);
      return `
        <line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="var(--border)" stroke-width="1" />
        <text x="${padL - 8}" y="${y + 4}" text-anchor="end" fill="var(--text-soft)" font-size="10.5">${fmtMoney(val / 1000)}k</text>
      `;
    }).join("");

    const bars = rows.map((r, i) => {
      const x = xPx(i) - barW / 2;
      const y0 = yPx(0);
      const yEqTop = yPx(r.equity);
      const eqH = Math.max(0, y0 - yEqTop);
      const cfPos = Math.max(0, r.cumulative_cash_flow);
      const cfNeg = Math.min(0, r.cumulative_cash_flow);
      const yCfTop = yPx(r.equity + cfPos);
      const cfPosH = Math.max(0, yEqTop - yCfTop);
      const cfNegH = Math.max(0, yPx(cfNeg) - y0);
      return `
        <g>
          <title>Year ${r.year}: Equity ${fmtMoney(r.equity)}, Cum. CF ${fmtMoney(r.cumulative_cash_flow)}, Total Profit ${fmtMoney(r.total_wealth_gain)}</title>
          <rect x="${x}" y="${yEqTop}" width="${barW}" height="${eqH}" rx="3" fill="#2563eb" fill-opacity="0.88" />
          ${cfPosH > 0 ? `<rect x="${x}" y="${yCfTop}" width="${barW}" height="${cfPosH}" rx="3" fill="#059669" fill-opacity="0.9" />` : ""}
          ${cfNegH > 0 ? `<rect x="${x}" y="${y0}" width="${barW}" height="${cfNegH}" rx="2" fill="#dc2626" fill-opacity="0.85" />` : ""}
          <text x="${xPx(i)}" y="${H - 12}" text-anchor="middle" fill="var(--text-soft)" font-size="11">Y${r.year}</text>
        </g>
      `;
    }).join("");

    const legend = `
      <g transform="translate(${padL}, 6)">
        <rect width="10" height="10" rx="2" fill="#2563eb"/><text x="14" y="9" fill="var(--text-muted)" font-size="11">Equity</text>
        <rect x="64" width="10" height="10" rx="2" fill="#059669"/><text x="78" y="9" fill="var(--text-muted)" font-size="11">Cumulative Cash Flow (+)</text>
        <rect x="228" width="10" height="10" rx="2" fill="#dc2626"/><text x="242" y="9" fill="var(--text-muted)" font-size="11">Cum. Cash Flow (−)</text>
      </g>
    `;

    svg.innerHTML = gridLines + bars + legend;

    const y5 = rows[4] || rows[rows.length - 1];
    const y10 = rows[rows.length - 1];
    $("projSummaryCards").innerHTML = `
      <div class="ps-box"><span>Year 5 Total Profit</span><strong class="${y5.total_wealth_gain >= 0 ? "text-green" : "text-red"}">${fmtSignedMoney(y5.total_wealth_gain)}</strong><div class="comp-meta">${fmtPct(y5.total_roi_pct, 1)} ROI · Eq ${fmtMoney(y5.equity)}</div></div>
      <div class="ps-box"><span>Year 10 Total Profit</span><strong class="${y10.total_wealth_gain >= 0 ? "text-green" : "text-red"}">${fmtSignedMoney(y10.total_wealth_gain)}</strong><div class="comp-meta">${fmtPct(y10.total_roi_pct, 1)} ROI · Eq ${fmtMoney(y10.equity)}</div></div>
      <div class="ps-box"><span>Year 10 Cum. Cash Flow</span><strong class="${y10.cumulative_cash_flow >= 0 ? "text-green" : "text-red"}">${fmtSignedMoney(y10.cumulative_cash_flow)}</strong><div class="comp-meta">Est. rent ${fmtMoney(y10.gross_rent / 12)}/mo</div></div>
    `;

    $("projTbody").innerHTML = rows.map((r) => `
      <tr>
        <td><strong>Year ${r.year}</strong></td>
        <td class="num">${fmtMoney(r.property_value)}</td>
        <td class="num">${fmtMoney(r.gross_rent)}</td>
        <td class="num">${fmtMoney(r.noi)}</td>
        <td class="num ${r.annual_cash_flow >= 0 ? "text-green" : "text-red"}">${fmtSignedMoney(r.annual_cash_flow)}</td>
        <td class="num">${fmtSignedMoney(r.cumulative_cash_flow)}</td>
        <td class="num">${fmtMoney(r.loan_balance)}</td>
        <td class="num">${fmtMoney(r.equity)}</td>
        <td class="num ${r.total_wealth_gain >= 0 ? "text-green" : "text-red"}"><strong>${fmtSignedMoney(r.total_wealth_gain)}</strong></td>
        <td class="num">${fmtPct(r.total_roi_pct, 1)}</td>
      </tr>
    `).join("");
  };

  // --- Wire Events ---
  $("searchForm").addEventListener("submit", (e) => {
    e.preventDefault();
    runAnalyze($("addressInput").value, $("priceInput").value);
  });

  document.querySelectorAll(".chip[data-addr]").forEach((chip) => {
    chip.addEventListener("click", () => {
      const addr = chip.getAttribute("data-addr");
      const price = chip.getAttribute("data-price");
      $("addressInput").value = addr;
      $("priceInput").value = price || "";
      runAnalyze(addr, price, true);
    });
  });

  // Live underwriting inputs
  [
    "inPrice", "inRehab", "inDown", "inRate", "inTerm", "inClosing",
    "inTaxRate", "inInsurance", "inHoa", "inUtilities", "inVacancy", "inMaint",
    "inCapex", "inMgmt", "inSellingCosts", "inTargetCoc", "inTargetDscr",
    "inApprec", "inRentGrowth", "inExpGrowth",
    "ctrlBedAdj", "ctrlBathAdj", "ctrlSqftAdj", "ctrlIncludeInactive",
  ].forEach((id) => {
    $(id).addEventListener("input", () => {
      if ($(id).type === "range") syncExactValueFromSlider(id);
      if (id === "inDown") refreshDownPaymentAmount();
      if (id === "inPrice") refreshDownPaymentAmount();
      scheduleRecompute(140);
    });
    $(id).addEventListener("change", () => scheduleRecompute(60));
  });

  document.querySelectorAll(".assumption-value").forEach((input) => {
    const sliderId = input.dataset.slider;
    input.addEventListener("input", () => {
      if (input.value.trim() === "" || !Number.isFinite(Number(input.value))) return;
      const min = input.min === "" ? -Infinity : Number(input.min);
      const max = input.max === "" ? Infinity : Number(input.max);
      const typedValue = sliderId === "inTerm" ? Math.round(Number(input.value)) : Number(input.value);
      const value = Math.max(min, Math.min(max, typedValue));
      input.value = String(value);
      $(sliderId).value = String(value);
      if (sliderId === "inDown") refreshDownPaymentAmount();
      scheduleRecompute(140);
    });
    input.addEventListener("change", () => {
      if (input.value.trim() === "") input.value = $(sliderId).value;
      if (sliderId === "inDown") refreshDownPaymentAmount();
      scheduleRecompute(60);
    });
  });

  document.querySelectorAll("[data-rate-step]").forEach((button) => {
    button.addEventListener("click", () => {
      const input = exactInputForSlider("inRate");
      const current = Number(input.value || $("inRate").value);
      const min = Number(input.min);
      const max = Number(input.max);
      const next = Math.round(Math.max(min, Math.min(max, current + Number(button.dataset.rateStep))) * 100) / 100;
      input.value = next.toFixed(2);
      $("inRate").value = String(next);
      scheduleRecompute(140);
    });
  });

  $("inDownAmount").addEventListener("input", () => {
    if (updateDownPaymentFromAmount()) scheduleRecompute(140);
  });
  $("inDownAmount").addEventListener("change", () => {
    if (updateDownPaymentFromAmount(true)) scheduleRecompute(60);
  });

  $("inTax").addEventListener("input", () => {
    const val = Number($("inTax").value);
    state.annualTaxOverride = val > 0 ? val : null;
    scheduleRecompute(160);
  });

  $("ctrlRadius").addEventListener("input", () => {
    $("lblRadius").textContent = `${Number($("ctrlRadius").value).toFixed(2).replace(/\.00$/, ".0")} mi`;
    scheduleRecompute(80);
  });
  $("ctrlDays").addEventListener("input", () => {
    $("lblDays").textContent = `${$("ctrlDays").value} d`;
    scheduleRecompute(80);
  });

  $("resetAdjBtn").addEventListener("click", () => {
    $("ctrlBedAdj").value = "";
    $("ctrlBathAdj").value = "";
    $("ctrlSqftAdj").value = "";
    doRecompute().then(() => {
      if (state.report) {
        const rates = state.report.comp_analysis.adjustment_rates;
        $("ctrlBedAdj").value = rates.bed_adjustment;
        $("ctrlBathAdj").value = rates.bath_adjustment;
        $("ctrlSqftAdj").value = rates.sqft_adjustment;
        toast("Adjustment rates reset to local market auto-scale.");
      }
    });
  });

  // Add Direct Comp
  $("addCompBtn").addEventListener("click", () => {
    if (state.report) {
      const f = $("addCompForm");
      f.bedrooms.value = state.report.subject.bedrooms;
      f.bathrooms.value = state.report.subject.bathrooms;
      f.square_footage.value = Math.round(state.report.subject.square_footage);
      f.property_type.value = state.report.subject.property_type;
    }
    openModal("addCompModal");
  });

  $("addCompForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const comp = {
      id: `manual_${Date.now()}`,
      address: String(fd.get("address")).trim(),
      rent: Number(fd.get("rent")),
      distance_miles: Number(fd.get("distance_miles") || 0.4),
      bedrooms: Number(fd.get("bedrooms") || 3),
      bathrooms: Number(fd.get("bathrooms") || 2),
      square_footage: Number(fd.get("square_footage") || 1450),
      property_type: String(fd.get("property_type") || "Single Family"),
      status: String(fd.get("status") || "Leased"),
      days_old: Number(fd.get("days_old") || 14),
      notes: String(fd.get("notes") || "").trim(),
      source: "manual",
      included: true,
    };
    state.report.comp_analysis.comps.unshift(comp);
    closeModal("addCompModal");
    e.target.reset();
    doRecompute();
    toast("Direct comp added & rent recalculated.");
  });

  // Import CSV
  $("importCsvBtn").addEventListener("click", () => {
    $("csvImportErr").classList.add("hidden");
    openModal("importCsvModal");
  });
  $("fillSampleCsvBtn").addEventListener("click", () => {
    const baseRent = state.report?.comp_analysis?.estimated_rent || 1850;
    $("csvTextarea").value = [
      "address,rent,beds,baths,sqft,distance,type,status,days_old,notes",
      `1420 Oak St,${Math.round(baseRent * 0.98)},3,2,1460,0.28,Single Family,Leased,18,Clean interior`,
      `1512 Maple Ave,${Math.round(baseRent * 1.04)},3,2,1550,0.41,Single Family,Active,9,Updated kitchen`,
      `1688 Cedar Ln,${Math.round(baseRent * 0.93)},3,1.5,1380,0.55,Single Family,Leased,32,Older baths`,
      `1740 Birch Dr,${Math.round(baseRent * 1.11)},4,2,1720,0.68,Single Family,Active,15,Extra bedroom`,
    ].join("\n");
  });
  $("csvFileInput").addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => { $("csvTextarea").value = String(reader.result || ""); };
    reader.readAsText(file);
  });
  $("doImportCsvBtn").addEventListener("click", async () => {
    const text = $("csvTextarea").value.trim();
    $("csvImportErr").classList.add("hidden");
    try {
      const res = await api("/api/comps/parse-csv", { method: "POST", body: JSON.stringify({ csv_text: text }) });
      if ($("csvReplaceMode").checked) {
        state.report.comp_analysis.comps = res.comps;
      } else {
        state.report.comp_analysis.comps = [...res.comps, ...state.report.comp_analysis.comps];
      }
      closeModal("importCsvModal");
      await doRecompute();
      toast(`Imported ${res.count} direct comp(s) & recalculated.`);
    } catch (err) {
      $("csvImportErr").textContent = err.message;
      $("csvImportErr").classList.remove("hidden");
    }
  });

  // Edit Subject Property
  $("editSubjectBtn").addEventListener("click", () => {
    if (!state.report) return;
    const s = state.report.subject;
    const f = $("editSubjectForm");
    f.property_type.value = s.property_type || "Single Family";
    f.year_built.value = s.year_built || "";
    f.bedrooms.value = s.bedrooms;
    f.bathrooms.value = s.bathrooms;
    f.square_footage.value = s.square_footage;
    f.estimated_value.value = s.estimated_value || "";
    openModal("editSubjectModal");
  });
  $("editSubjectForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const s = state.report.subject;
    s.property_type = String(fd.get("property_type"));
    s.year_built = fd.get("year_built") ? Number(fd.get("year_built")) : null;
    s.bedrooms = Number(fd.get("bedrooms"));
    s.bathrooms = Number(fd.get("bathrooms"));
    s.square_footage = Number(fd.get("square_footage"));
    s.estimated_value = fd.get("estimated_value") ? Number(fd.get("estimated_value")) : null;
    s.source = "user_entered";
    closeModal("editSubjectModal");
    doRecompute();
    toast("Subject specs updated — comps re-adjusted.");
  });

  $("refreshLiveBtn").addEventListener("click", () => {
    if (state.report) {
      const addr = state.report.subject.formatted_address || state.report.subject.address;
      const price = $("priceInput").value || null;
      runAnalyze(addr, price, false, true);
    }
  });

  // Save, Export CSV, Print
  $("saveReportBtn").addEventListener("click", async () => {
    if (!state.report) return;
    try {
      await api("/api/saved", { method: "POST", body: JSON.stringify(state.report) });
      toast("Deal saved to local database.");
    } catch (err) {
      toast(`Save failed: ${err.message}`);
    }
  });

  $("exportCsvBtn").addEventListener("click", async () => {
    if (!state.report) return;
    try {
      const res = await fetch("/api/comps/export-csv", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ comps: state.report.comp_analysis.comps }),
      });
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "direct_rental_comps.csv";
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      toast(`Export failed: ${err.message}`);
    }
  });

  $("printBtn").addEventListener("click", () => window.print());

  // Settings Modal
  $("settingsBtn").addEventListener("click", async () => {
    await refreshSettings();
    $("rcKeyInput").value = "";
    $("csKeyInput").value = "";
    openModal("settingsModal");
  });
  $("settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {};
    if ($("rcKeyInput").value.trim()) payload.rentcast_api_key = $("rcKeyInput").value.trim();
    if ($("csKeyInput").value.trim()) payload.census_api_key = $("csKeyInput").value.trim();
    try {
      await api("/api/settings", { method: "POST", body: JSON.stringify(payload) });
      await refreshSettings();
      toast("Settings saved locally.");
      closeModal("settingsModal");
    } catch (err) {
      toast(`Error saving settings: ${err.message}`);
    }
  });
  $("clearRcKeyBtn").addEventListener("click", async () => {
    await api("/api/settings", { method: "POST", body: JSON.stringify({ rentcast_api_key: "__CLEAR__" }) });
    await refreshSettings();
    toast("RentCast key removed.");
  });
  $("clearCacheBtn").addEventListener("click", async () => {
    const res = await api("/api/cache/clear", { method: "POST", body: "{}" });
    await refreshSettings();
    toast(`Cleared ${res.cleared} cached entries.`);
  });

  // Saved Modal
  const loadSavedList = async () => {
    const res = await api("/api/saved");
    const list = $("savedList");
    if (!res.items || !res.items.length) {
      list.innerHTML = `<div class="callout">No saved analyses yet. Analyze a property and click <strong>Save Deal</strong> to bookmark it here.</div>`;
      return;
    }
    list.innerHTML = res.items.map((it) => `
      <div class="saved-item">
        <div class="saved-item-main" data-load-saved="${escapeHtml(it.id)}">
          <div class="saved-item-addr">${escapeHtml(it.address)}</div>
          <div class="saved-item-meta">
            <strong>${escapeHtml(it.rating)} (${it.score}/100)</strong> ·
            Rent ${fmtMoney(it.estimated_rent)}/mo ·
            Price ${fmtMoney(it.purchase_price)} ·
            CF <span class="${it.cash_flow_monthly >= 0 ? "text-green" : "text-red"}">${fmtSignedMoney(it.cash_flow_monthly)}/mo</span>
          </div>
        </div>
        <button type="button" class="btn btn-sm btn-outline" data-load-saved="${escapeHtml(it.id)}">Open</button>
        <button type="button" class="link-btn text-red" data-del-saved="${escapeHtml(it.id)}">Delete</button>
      </div>
    `).join("");

    list.querySelectorAll("[data-load-saved]").forEach((el) => {
      el.addEventListener("click", async () => {
        const id = el.getAttribute("data-load-saved");
        const report = await api(`/api/saved/${id}`);
        state.report = report;
        $("addressInput").value = report.subject.formatted_address || report.subject.address;
        $("priceInput").value = Math.round(report.financials.base.purchase_price || 0);
        $("welcomeState").classList.add("hidden");
        $("reportRoot").classList.remove("hidden");
        syncInputsFromReport(report);
        renderReport(report);
        closeModal("savedModal");
      });
    });

    list.querySelectorAll("[data-del-saved]").forEach((el) => {
      el.addEventListener("click", async () => {
        const id = el.getAttribute("data-del-saved");
        await api(`/api/saved/${id}`, { method: "DELETE" });
        loadSavedList();
      });
    });
  };
  $("savedBtn").addEventListener("click", async () => {
    await loadSavedList();
    openModal("savedModal");
  });

  // Init
  refreshSettings();
})();
