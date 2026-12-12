// California Atlas: Sentinel-2 rasters (web/tiles) + county data (web/data/atlas.json).
const CA = [[-124.6, 32.4], [-114.0, 42.1]];
const NDVI_STOPS = [[-0.3, "#2c3a42"], [0, "#2c3a42"], [0.05, "#d6cfbe"], [0.2, "#beb084"],
  [0.35, "#929c5f"], [0.5, "#5c7d46"], [0.7, "#2e5932"], [0.9, "#14321e"]];
const VTI_STOPS = [[3.5, "#f2f1ee"], [5.5, "#c9c6bf"], [7.5, "#8a8780"], [9.5, "#3d3b37"], [10.5, "#111111"]];

const money = (v) => v >= 1e6 ? `$${(v / 1e6).toFixed(2)}M` : `$${Math.round(v / 1e3)}k`;
const pct = (v) => `${Math.round(v * 100)}%`;
const $ = (s) => document.querySelector(s);

const state = { layer: "false", year: "2024", hover: null, selected: null };

fetch("data/atlas.json").then((r) => r.json()).then((atlas) => {
  const years = atlas.meta.acs_years.map(String);
  state.year = years.at(-1);
  // Flatten per-year values so map styles can read them directly.
  const features = atlas.features.map((f) => {
    const props = { ...f.properties };
    for (const y of years) props[`vti_${y}`] = f.properties.years[y]?.vti ?? null;
    delete props.years;
    return { ...f, properties: props, _full: f.properties };
  });
  const byFips = new Map(features.map((f) => [f.properties.fips, f]));

  const map = new maplibregl.Map({
    container: "map",
    style: { version: 8, sources: {}, layers: [{ id: "bg", type: "background", paint: { "background-color": "#ffffff" } }] },
    bounds: CA, fitBoundsOptions: { padding: 30 }, maxBounds: [[-130, 29], [-108, 45]],
    minZoom: 4.5, maxZoom: 12, dragRotate: false, pitchWithRotate: false, attributionControl: false,
  });
  map.touchZoomRotate.disableRotation();
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
  map.addControl(new maplibregl.ScaleControl({ unit: "metric" }), "bottom-right");
  map.addControl(new maplibregl.AttributionControl({ compact: false,
    customAttribution: "Sentinel-2: ESA Copernicus via Element 84 · ACS: U.S. Census Bureau" }), "bottom-right");

  map.on("load", () => {
    for (const name of ["false", "ndvi"]) {
      map.addSource(name, { type: "raster", tiles: [`tiles/${name}/{z}/{x}/{y}.webp`], tileSize: 256,
        minzoom: 5, maxzoom: 10, bounds: [...CA[0], ...CA[1]] });
      map.addLayer({ id: name, type: "raster", source: name,
        layout: { visibility: name === state.layer ? "visible" : "none" },
        paint: { "raster-fade-duration": 200, "raster-resampling": "linear" } });
    }
    map.addSource("counties", { type: "geojson", data: { type: "FeatureCollection", features }, promoteId: "fips" });
    map.addLayer({ id: "vti", type: "fill", source: "counties", layout: { visibility: "none" },
      paint: { "fill-color": vtiColor(), "fill-color-transition": { duration: 300 } } });
    map.addLayer({ id: "hit", type: "fill", source: "counties", paint: { "fill-color": "#000", "fill-opacity": 0 } });
    map.addLayer({ id: "edges", type: "line", source: "counties",
      paint: { "line-color": "#ffffff", "line-opacity": 0.55, "line-width": 0.6 } });
    map.addLayer({ id: "focus", type: "line", source: "counties",
      paint: { "line-color": "#111", "line-width": ["case",
        ["boolean", ["feature-state", "selected"], false], 2,
        ["boolean", ["feature-state", "hover"], false], 1.2, 0] } });
    setLayer(state.layer);
  });

  function vtiColor() {
    return ["case", ["==", ["get", `vti_${state.year}`], null], "#eee",
      ["interpolate", ["linear"], ["get", `vti_${state.year}`], ...VTI_STOPS.flat()]];
  }

  // ---- Hover + select ----
  const tip = $(".tip");
  map.on("mousemove", "hit", (e) => {
    const f = e.features[0];
    if (state.hover !== f.id) {
      if (state.hover) map.setFeatureState({ source: "counties", id: state.hover }, { hover: false });
      state.hover = f.id;
      map.setFeatureState({ source: "counties", id: f.id }, { hover: true });
    }
    map.getCanvas().style.cursor = "pointer";
    const p = byFips.get(f.id).properties;
    const v = state.layer === "vti" ? `${p[`vti_${state.year}`].toFixed(1)}×`
      : state.layer === "ndvi" ? `NDVI ${p.ndvi.toFixed(2)}` : `${pct(p.vegetated)} vegetated`;
    tip.innerHTML = `${p.name}<small>${v}</small>`;
    tip.style.display = "block";
    tip.style.left = `${e.originalEvent.clientX + 12}px`;
    tip.style.top = `${e.originalEvent.clientY + 12}px`;
  });
  map.on("mouseleave", "hit", () => {
    if (state.hover) map.setFeatureState({ source: "counties", id: state.hover }, { hover: false });
    state.hover = null; tip.style.display = "none"; map.getCanvas().style.cursor = "";
  });
  map.on("click", "hit", (e) => select(e.features[0].id, false));

  function select(fips, fly = true) {
    if (state.selected) map.setFeatureState({ source: "counties", id: state.selected }, { selected: false });
    state.selected = fips;
    map.setFeatureState({ source: "counties", id: fips }, { selected: true });
    const f = byFips.get(fips);
    if (fly) map.fitBounds(bbox(f.geometry), { padding: 60, duration: 900, maxZoom: 9.5 });
    readout(f);
    drawScatter();
  }

  function readout(f) {
    const p = f._full, y = p.years[state.year];
    $(".c-name").textContent = p.name;
    $(".c-vti").textContent = y ? `${y.vti.toFixed(1)}×` : "—";
    $(".c-value").textContent = y ? money(y.value) : "—";
    $(".c-income").textContent = y ? money(y.income) : "—";
    $(".c-veg").textContent = pct(p.vegetated);
    $(".c-ndvi").textContent = p.ndvi.toFixed(2);
    $(".c-img").textContent = p.imagery.includes("to") ? "Multi-date" : p.imagery;
  }

  // ---- Search ----
  const list = $("#county-list");
  features.map((f) => f.properties.name).sort().forEach((n) => list.append(new Option(n)));
  $("#q").addEventListener("change", (e) => {
    const hit = features.find((f) => f.properties.name.toLowerCase() === e.target.value.trim().toLowerCase());
    if (hit) { select(hit.properties.fips); e.target.blur(); }
  });

  // ---- Layer + year controls ----
  document.querySelectorAll(".layers button").forEach((b) => b.addEventListener("click", () => setLayer(b.dataset.layer)));
  const yearBox = $(".years");
  years.forEach((y) => {
    const b = document.createElement("button");
    b.textContent = y; b.classList.toggle("on", y === state.year);
    b.addEventListener("click", () => {
      state.year = y;
      yearBox.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x.textContent === y));
      map.setPaintProperty("vti", "fill-color", vtiColor());
      if (state.selected) readout(byFips.get(state.selected));
      drawLegend();
    });
    yearBox.append(b);
  });

  function setLayer(layer) {
    state.layer = layer;
    document.querySelectorAll(".layers button").forEach((b) => b.setAttribute("aria-checked", b.dataset.layer === layer));
    if (map.getLayer("vti")) for (const id of ["false", "ndvi", "vti"]) map.setLayoutProperty(id, "visibility", id === layer ? "visible" : "none");
    yearBox.hidden = layer !== "vti";
    drawLegend();
  }

  function drawLegend() {
    const el = $(".legend");
    if (state.layer === "false") {
      el.innerHTML = `<div class="keys">
        <div><b style="background:#b4413a"></b>Vegetation (NIR high)</div>
        <div><b style="background:#a9b6b8"></b>Urban, bare, dry grass</div>
        <div><b style="background:#1c2a30"></b>Water</div></div>`;
    } else if (state.layer === "ndvi") {
      el.innerHTML = ramp(NDVI_STOPS.slice(1), ["0", "0.3", "0.6", "0.9"]);
    } else {
      el.innerHTML = ramp(VTI_STOPS, ["3.5×", "", "", "10.5×"]) + `<div class="ticks"><span>ACS ${+state.year - 4}–${state.year}</span></div>`;
    }
  }
  function ramp(stops, ticks) {
    const lo = stops[0][0], hi = stops.at(-1)[0];
    const g = stops.map(([v, c]) => `${c} ${((v - lo) / (hi - lo)) * 100}%`).join(",");
    return `<div class="ramp" style="background:linear-gradient(90deg,${g})"></div>
      <div class="ticks">${ticks.map((t) => `<span>${t}</span>`).join("")}</div>`;
  }

  // ---- Scatter (latest ACS year) ----
  function drawScatter() {
    const W = 280, H = 130, m = { l: 22, r: 6, t: 6, b: 18 };
    const x = (v) => m.l + v * (W - m.l - m.r);
    const y = (v) => H - m.b - ((v - 3) / 8) * (H - m.t - m.b);
    const latest = years.at(-1);
    let s = `<line x1="${m.l}" x2="${W - m.r}" y1="${H - m.b}" y2="${H - m.b}"/><line x1="${m.l}" x2="${m.l}" y1="${m.t}" y2="${H - m.b}"/>`;
    s += `<text x="${m.l}" y="${H - 4}">0%</text><text x="${W - m.r}" y="${H - 4}" text-anchor="end">100% vegetated</text>`;
    s += `<text x="${m.l - 4}" y="${y(10) + 3}" text-anchor="end">10×</text><text x="${m.l - 4}" y="${y(4) + 3}" text-anchor="end">4×</text>`;
    for (const f of features) {
      const p = f._full, on = f.properties.fips === state.selected;
      s += `<circle cx="${x(p.vegetated).toFixed(1)}" cy="${y(p.years[latest].vti).toFixed(1)}" r="2.5" class="${on ? "on" : ""}"><title>${p.name}</title></circle>`;
    }
    $("#scatter").innerHTML = s;
  }
  $(".rho").textContent = atlas.meta.spearman_rho.toFixed(2);
  $(".pval").textContent = atlas.meta.permutation_p.toFixed(2);
  drawScatter();

  // ---- Method sheet ----
  const sheet = $("#method"), btn = $("#method-btn");
  btn.addEventListener("click", () => { sheet.hidden = !sheet.hidden; btn.setAttribute("aria-expanded", !sheet.hidden); });
  sheet.querySelector(".close").addEventListener("click", () => { sheet.hidden = true; btn.setAttribute("aria-expanded", "false"); });
});

function bbox(geom) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  const walk = (c) => typeof c[0] === "number"
    ? (x0 = Math.min(x0, c[0]), y0 = Math.min(y0, c[1]), x1 = Math.max(x1, c[0]), y1 = Math.max(y1, c[1]))
    : c.forEach(walk);
  walk(geom.coordinates);
  return [[x0, y0], [x1, y1]];
}
