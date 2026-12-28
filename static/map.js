"use strict";

const MAP_COLORS = {
  review: "#cf3d32",
  pending: "#d99212",
  active: "#1d6fd6",
  previous: "#0d8a64",
  none: "#9aaab0",
};
const MAP_LABELS = {
  review: "Needs review",
  pending: "Potential matches",
  active: "Active or recently issued",
  previous: "Previous work",
  none: "No company records",
};
const TILE_SIZE = 256;
const MAX_TILE_CACHE = 260;
const OVERLAY_META_GRID = 4;
const MAX_OVERLAY_CACHE = 32;
const MAP_OVERLAY_MIN_ZOOM = { flood: 15 };
const LOCAL_GIS_LAYERS = new Set(["flood", "wetlands", "easements"]);
const METERS_TO_FEET = 3.2808399;
const MAP_ATTRIBUTION = {
  road: "© OpenStreetMap contributors",
  satellite: "Imagery © Esri, Maxar, Earthstar Geographics",
};
const PARCEL_TILE_ZOOM = 15;
const LOT_MIN_ZOOM_CANVAS = 14.0;
const LOT_MIN_ZOOM_LIBRE = 13.0;
const lotMinZoom = st => (st?.map ? LOT_MIN_ZOOM_LIBRE : LOT_MIN_ZOOM_CANVAS);
const MAX_PARCEL_TILES = 320;
const MAX_PARCEL_INFLIGHT = 6;
const MVT_PREFETCH_MS = 200;
const MVT_PREFETCH_MAX = 2;
const MAP_OVERLAY_META = [
  ["flood", "Flood zones (FEMA)"],
  ["wetlands", "Wetlands (MD DNR)"],
  ["contours", "Contours (USGS)"],
  ["easements", "Easements (MD)"],
];
const MAP_OVERLAY_ATTR = {
  flood: "FEMA NFHL",
  wetlands: "MD DNR Wetlands",
  contours: "USGS Contours",
  easements: "MD Protected Lands",
};

let mapState = null;
const mapBgCache = new Map();

const parcelKey = p => p && (p.county_slug || "calvert") + "/" + p.parcel_id;
const shapeKey = p => p.county + "/" + p.id;
const cacheOnly = st => st.offline || st.basemap === "plain";
const offlineFlag = st => cacheOnly(st) ? "1" : "0";
function parcelLink(st, parcel) {
  if (mapState !== st) return;
  const hash = parcel ? "#map/" + parcelKey(parcel) : "#map";
  history.replaceState(null, "", hash);
}


function mapDestroy() {
  if (!mapState) return;
  clearTimeout(mapState.fetchTimer);
  clearTimeout(mapState.searchTimer);
  clearTimeout(mapState.cacheTimer);
  clearTimeout(mapState.countyTimer);
  clearTimeout(mapState.gisTimer);
  clearTimeout(mapState.glSyncTimer);
  clearTimeout(mapState.glParcelTimer);
  clearTimeout(mapState._hoverTimer);
  clearTimeout(mapState._warmTimer);
  if (mapState._mvtPrefetch) mapState._mvtPrefetch.clear();
  mapState._mvtPrefetchQueue = [];
  mapState.viewportCtrl?.abort();
  for (const ctrl of mapState._mvtPrefetchCtrls || []) ctrl.abort();
  for (const ctrl of mapState.bgCtrls?.values() || []) ctrl.abort();
  for (const ctrl of mapState.gisCtrls?.values() || []) ctrl.abort();
  window.removeEventListener("resize", mapState.onResize);
  if (mapState.map) {
    try { mapState.map.remove(); } catch { /* ignore */ }
    mapState.map = null;
  }
  mapState = null;
}

function mapPref(key, fallback) {
  try {
    const v = localStorage.getItem(key);
    if (v !== null) return v;
    if (key.startsWith("filemapmd_")) {
      const legacy = localStorage.getItem("sitefile_" + key.slice("filemapmd_".length));
      if (legacy !== null) return legacy;
    }
    return fallback;
  } catch {
    return fallback;
  }
}

function mapSetPref(key, val) {
  try { localStorage.setItem(key, val); } catch { /* ignore */ }
}

function mapFormatCoord(val, pos, neg) {
  if (val === "" || val === null || val === undefined) return "—";
  const num = Number(val);
  return Math.abs(num).toFixed(5) + "° " + (num >= 0 ? pos : neg);
}

// --- Exact Web Mercator (EPSG:3857) projection matching OSM & Esri tiles ---
function lonToWorldX(lon, zoom) {
  return ((lon + 180) / 360) * TILE_SIZE * Math.pow(2, zoom);
}
function latToNormY(lat) {
  const clamped = Math.max(-85.05112878, Math.min(85.05112878, lat));
  const rad = (clamped * Math.PI) / 180;
  return (1 - Math.log(Math.tan(Math.PI / 4 + rad / 2)) / Math.PI) / 2;
}
function mapPreprojectBg(buf) {
  const raw = new Float32Array(buf);
  const out = new Float64Array(raw.length);
  for (let i = 0; i < raw.length; i += 2) {
    out[i] = (raw[i] + 180) / 360;
    out[i + 1] = latToNormY(raw[i + 1]);
  }
  return out;
}
function mapPrepPoints(list) {
  for (const p of list) {
    if (p._mx === undefined) {
      p._mx = (p.lon + 180) / 360;
      p._my = latToNormY(p.lat);
    }
  }
  return list;
}
function latToWorldY(lat, zoom) {
  return latToNormY(lat) * TILE_SIZE * Math.pow(2, zoom);
}
function worldXToLon(wx, zoom) {
  return (wx / (TILE_SIZE * Math.pow(2, zoom))) * 360 - 180;
}
function worldYToLat(wy, zoom) {
  const n = Math.PI - (2 * Math.PI * wy) / (TILE_SIZE * Math.pow(2, zoom));
  return (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
}
function mapPxPerFoot(st) {
  const lat = st.map ? st.map.getCenter().lat : st.centerLat;
  const zoom = st.map ? st.map.getZoom() : st.zoom;
  const metersPerPx = ((st.map ? 78271.51696 : 156543.03392) * Math.cos((lat * Math.PI) / 180)) / Math.pow(2, zoom);
  return 1 / (metersPerPx * METERS_TO_FEET);
}

function mapProject(st, lon, lat) {
  const cx = lonToWorldX(st.centerLon, st.zoom);
  const cy = latToWorldY(st.centerLat, st.zoom);
  return [
    lonToWorldX(lon, st.zoom) - cx + st.width / 2,
    latToWorldY(lat, st.zoom) - cy + st.height / 2,
  ];
}

function mapUnproject(st, x, y) {
  const cx = lonToWorldX(st.centerLon, st.zoom);
  const cy = latToWorldY(st.centerLat, st.zoom);
  return [
    worldXToLon(cx + (x - st.width / 2), st.zoom),
    worldYToLat(cy + (y - st.height / 2), st.zoom),
  ];
}

function mapViewBounds(st) {
  if (st.map) {
    try {
      const b = st.map.getBounds();
      return { minLat: b.getSouth(), maxLat: b.getNorth(), minLon: b.getWest(), maxLon: b.getEast() };
    } catch { /* fall through to canvas projection */ }
  }
  const [minLon, maxLat] = mapUnproject(st, 0, 0);
  const [maxLon, minLat] = mapUnproject(st, st.width, st.height);
  return { minLat, maxLat, minLon, maxLon };
}

// Camera window covering Maryland with padding past every state border, including
// Garrett / Allegany / Washington in the west, the Eastern Shore, and Southern MD.
const MD_VIEW_BOUNDS = { minLat: 37.0, maxLat: 40.7, minLon: -80.4, maxLon: -74.1 };
const MD_QUERY_BOUNDS = { minLat: 36.51, maxLat: 41.49, minLon: -80.49, maxLon: -73.51 };

function mapClampCenter(st) {
  st.centerLat = Math.max(MD_VIEW_BOUNDS.minLat, Math.min(MD_VIEW_BOUNDS.maxLat, st.centerLat));
  st.centerLon = Math.max(MD_VIEW_BOUNDS.minLon, Math.min(MD_VIEW_BOUNDS.maxLon, st.centerLon));
}

function mapSyncZoomButtons(st) {
  const zoom = st.map ? st.map.getZoom() : st.zoom;
  const zin = $('[data-zoom="in"]', st.root);
  const zout = $('[data-zoom="out"]', st.root);
  if (zin) zin.disabled = zoom >= st.maxZoom - 0.01;
  if (zout) zout.disabled = zoom <= st.minZoom + 0.01;
}

function mapFitBounds(st, bounds, pad = 0.08) {
  st.centerLat = (bounds.minLat + bounds.maxLat) / 2;
  st.centerLon = (bounds.minLon + bounds.maxLon) / 2;
  const xSpan = Math.max(0.001, lonToWorldX(bounds.maxLon, 0) - lonToWorldX(bounds.minLon, 0));
  const ySpan = Math.max(0.001, latToWorldY(bounds.minLat, 0) - latToWorldY(bounds.maxLat, 0));
  const zx = Math.log2((st.width * (1 - pad * 2)) / xSpan);
  const zy = Math.log2((st.height * (1 - pad * 2)) / ySpan);
  st.zoom = Math.max(st.minZoom, Math.min(st.maxZoom, Math.min(zx, zy)));
  mapClampCenter(st);
  if (st.map) {
    st.map.fitBounds(
      [[bounds.minLon, bounds.minLat], [bounds.maxLon, bounds.maxLat]],
      { padding: Math.round(Math.min(st.width, st.height) * pad), duration: 0, maxZoom: st.maxZoom },
    );
    mapReadCamera(st);
  }
  mapSyncZoomButtons(st);
}

// --- Local cached tile loader (same-origin /api/map/tile/...) ---
function mapGetTile(st, layer, z, x, y) {
  const key = `${layer}/${z}/${x}/${y}?offline=${offlineFlag(st)}`;
  const entry = st.tiles.get(key);
  if (entry) {
    // Refresh LRU order
    st.tiles.delete(key);
    st.tiles.set(key, entry);
    return entry;
  }
  const failAt = st.failedTiles.get(key);
  if (failAt && Date.now() - failAt < 30000) return null;

  const img = new Image();
  const record = { img, ready: false, failed: false };
  st.tiles.set(key, record);
  if (st.tiles.size > MAX_TILE_CACHE) {
    const oldest = st.tiles.keys().next().value;
    st.tiles.delete(oldest);
  }
  img.onload = () => {
    record.ready = true;
    st.failedTiles.delete(key);
    mapUpdateStatus(st);
    mapRequestDraw(st);
  };
  img.onerror = () => {
    record.failed = true;
    st.tiles.delete(key);
    st.failedTiles.set(key, Date.now());
    mapUpdateStatus(st);
  };
  img.src = `${apiBase}map/tile/${layer}/${z}/${x}/${y}?offline=${offlineFlag(st)}`;
  return record;
}

function mapDrawTileLayer(st, ctx, layer, alpha = 1) {
  const z = Math.max(7, Math.min(19, Math.round(st.zoom)));
  const n = 1 << z;
  const scale = Math.pow(2, st.zoom - z);
  const tilePx = TILE_SIZE * scale;
  const cx = lonToWorldX(st.centerLon, z);
  const cy = latToWorldY(st.centerLat, z);
  const halfW = (st.width / 2) / scale;
  const halfH = (st.height / 2) / scale;
  const minX = Math.max(0, Math.floor((cx - halfW) / TILE_SIZE));
  const maxX = Math.min(n - 1, Math.floor((cx + halfW) / TILE_SIZE));
  const minY = Math.max(0, Math.floor((cy - halfH) / TILE_SIZE));
  const maxY = Math.min(n - 1, Math.floor((cy + halfH) / TILE_SIZE));

  ctx.save();
  ctx.globalAlpha = alpha;
  for (let ty = minY; ty <= maxY; ty++) {
    for (let tx = minX; tx <= maxX; tx++) {
      // Skip tiles outside the Maryland proxy allowlist to avoid HTTP 403 warnings.
      const tMinLon = (tx / n) * 360 - 180;
      const tMaxLon = ((tx + 1) / n) * 360 - 180;
      const tMaxLat = worldYToLat(ty * TILE_SIZE, z);
      const tMinLat = worldYToLat((ty + 1) * TILE_SIZE, z);
      if (tMaxLat < 36.5 || tMinLat > 41.5 || tMaxLon < -80.5 || tMinLon > -73.5) continue;
      const dx = (tx * TILE_SIZE - cx) * scale + st.width / 2;
      const dy = (ty * TILE_SIZE - cy) * scale + st.height / 2;
      const tile = mapGetTile(st, layer, z, tx, ty);
      if (tile?.ready) {
        ctx.drawImage(tile.img, dx, dy, tilePx + 0.5, tilePx + 0.5);
      } else if (layer === "road" || layer === "satellite") {
        // Fallback to cached parent tile while zooming for smooth transitions.
        for (let dz = 1; dz <= 5 && z - dz >= 7; dz++) {
          const pz = z - dz;
          const ptx = tx >> dz, pty = ty >> dz;
          const parent = st.tiles.get(`${layer}/${pz}/${ptx}/${pty}?offline=${offlineFlag(st)}`);
          if (parent?.ready) {
            const sub = TILE_SIZE / (1 << dz);
            const sx = (tx % (1 << dz)) * sub;
            const sy = (ty % (1 << dz)) * sub;
            ctx.drawImage(parent.img, sx, sy, sub, sub, dx, dy, tilePx + 0.5, tilePx + 0.5);
            break;
          }
        }
      }
    }
  }
  ctx.restore();
}

function mapRequestDraw(st) {
  if (st.map) {
    mapLibreScheduleSync(st);
    return;
  }
  if (st.raf) return;
  st.raf = requestAnimationFrame(() => {
    st.raf = 0;
    mapDraw(st);
  });
}

const MAP_POLY_RGB = {
  review: "207,61,50",
  pending: "217,146,18",
  active: "29,111,214",
  previous: "13,138,100",
};
// Maryland-flag red lot lines. Brighter on satellite so they stay crisp over imagery.
const MAP_LOT_LINE = {
  plain: "rgba(214, 40, 57, 0.94)",
  road: "rgba(200, 16, 46, 0.92)",
  satellite: "rgba(255, 77, 90, 0.96)",
};
const MAP_LOT_HOVER = {
  plain: "#F04455",
  road: "#E23A4A",
  satellite: "#FF6B76",
};
const MAP_LOT_SELECTED = {
  plain: "#FF3B4A",
  road: "#FF3B4A",
  satellite: "#FF6B76",
};

function mapLotStroke(st, kind) {
  const key = st.basemap === "satellite" ? "satellite" : st.basemap === "road" ? "road" : "plain";
  if (kind === "hover") return MAP_LOT_HOVER[key];
  if (kind === "selected") return MAP_LOT_SELECTED[key];
  return MAP_LOT_LINE[key];
}

function mapGetOverlayMeta(st, layer, z, mx, my) {
  const key = `ovm/${layer}/${z}/${mx}/${my}?offline=${offlineFlag(st)}`;
  const entry = st.overlayTiles.get(key);
  if (entry) {
    st.overlayTiles.delete(key);
    st.overlayTiles.set(key, entry);
    return entry;
  }
  const failAt = st.failedTiles.get(key);
  if (failAt && Date.now() - failAt < 30000) return null;
  const img = new Image();
  const record = { img, ready: false, failed: false };
  st.overlayTiles.set(key, record);
  if (st.overlayTiles.size > MAX_OVERLAY_CACHE) {
    st.overlayTiles.delete(st.overlayTiles.keys().next().value);
  }
  img.onload = () => { record.ready = true; st.failedTiles.delete(key); mapUpdateStatus(st); mapRequestDraw(st); };
  img.onerror = () => { record.failed = true; st.overlayTiles.delete(key); st.failedTiles.set(key, Date.now()); mapUpdateStatus(st); };
  img.src = `${apiBase}map/overlay-meta/${layer}/${z}/${mx}/${my}?offline=${offlineFlag(st)}`;
  return record;
}

function mapDrawOverlayLayer(st, ctx, layer, alpha = 0.72) {
  if (demo) return;
  const z = Math.max(8, Math.min(19, Math.round(st.zoom)));
  const minZoom = MAP_OVERLAY_MIN_ZOOM[layer] || 8;
  if (z < minZoom) return;
  const grid = OVERLAY_META_GRID;
  const metaSize = TILE_SIZE * grid;
  const n = 1 << z;
  const metaN = n / grid;
  const scale = Math.pow(2, st.zoom - z);
  const drawPx = metaSize * scale;
  const cx = lonToWorldX(st.centerLon, z);
  const cy = latToWorldY(st.centerLat, z);
  const halfW = (st.width / 2) / scale;
  const halfH = (st.height / 2) / scale;
  const minMX = Math.max(0, Math.floor((cx - halfW) / metaSize));
  const maxMX = Math.min(metaN - 1, Math.floor((cx + halfW) / metaSize));
  const minMY = Math.max(0, Math.floor((cy - halfH) / metaSize));
  const maxMY = Math.min(metaN - 1, Math.floor((cy + halfH) / metaSize));
  ctx.save();
  ctx.globalAlpha = alpha;
  for (let my = minMY; my <= maxMY; my++) {
    for (let mx = minMX; mx <= maxMX; mx++) {
      // Skip meta-tiles outside the Maryland proxy allowlist to avoid HTTP 403 warnings.
      const x0 = mx * grid, y0 = my * grid;
      const tMinLon = (x0 / n) * 360 - 180;
      const tMaxLon = ((x0 + grid) / n) * 360 - 180;
      const tMaxLat = worldYToLat(y0 * TILE_SIZE, z);
      const tMinLat = worldYToLat((y0 + grid) * TILE_SIZE, z);
      if (tMaxLat < 36.5 || tMinLat > 41.5 || tMaxLon < -80.5 || tMinLon > -73.5) continue;
      const dx = (x0 * TILE_SIZE - cx) * scale + st.width / 2;
      const dy = (y0 * TILE_SIZE - cy) * scale + st.height / 2;
      const tile = mapGetOverlayMeta(st, layer, z, mx, my);
      if (tile?.ready) {
        ctx.drawImage(tile.img, dx, dy, drawPx + 0.5, drawPx + 0.5);
      } else {
        // Fallback to cached parent meta-tile while zooming so overlays don't flash blank.
        for (let dz = 1; dz <= 4 && z - dz >= minZoom; dz++) {
          const pz = z - dz;
          const factor = 1 << dz;
          const pmx = mx >> dz, pmy = my >> dz;
          const parent = st.overlayTiles.get(`ovm/${layer}/${pz}/${pmx}/${pmy}?offline=${offlineFlag(st)}`);
          if (parent?.ready) {
            const sub = metaSize / factor;
            const sx = (mx % factor) * sub;
            const sy = (my % factor) * sub;
            ctx.drawImage(parent.img, sx, sy, sub, sub, dx, dy, drawPx + 0.5, drawPx + 0.5);
            break;
          }
        }
      }
    }
  }
  ctx.restore();
}

function mapGisStyle(layer, kind, isSat) {
  if (layer === "flood") {
    if (kind === "VE" || kind === "V") return { fill: isSat ? "rgba(235,64,52,0.34)" : "rgba(214,48,49,0.28)", stroke: "rgba(183,28,28,0.78)" };
    if (kind === "X") return { fill: isSat ? "rgba(245,176,55,0.26)" : "rgba(245,166,35,0.22)", stroke: "rgba(196,128,12,0.62)" };
    return { fill: isSat ? "rgba(56,142,240,0.34)" : "rgba(29,111,214,0.26)", stroke: "rgba(21,80,165,0.72)" };
  }
  if (layer === "wetlands") {
    if (kind === "SSC") return { fill: isSat ? "rgba(26,188,136,0.36)" : "rgba(13,138,100,0.32)", stroke: "rgba(8,102,74,0.82)" };
    if (kind === "DNR") return { fill: isSat ? "rgba(32,190,156,0.32)" : "rgba(22,160,133,0.28)", stroke: "rgba(16,118,98,0.72)" };
    return { fill: isSat ? "rgba(64,210,175,0.24)" : "rgba(46,184,152,0.22)", stroke: "rgba(24,128,105,0.60)" };
  }
  if (kind === "DNR") return { fill: isSat ? "rgba(76,175,80,0.28)" : "rgba(46,125,50,0.24)", stroke: "rgba(27,94,32,0.72)" };
  if (kind === "Rural Legacy") return { fill: isSat ? "rgba(150,190,60,0.28)" : "rgba(106,142,35,0.24)", stroke: "rgba(74,102,22,0.68)" };
  if (kind === "MET") return { fill: isSat ? "rgba(170,80,210,0.24)" : "rgba(123,31,162,0.20)", stroke: "rgba(90,20,120,0.64)" };
  if (kind === "FCA") return { fill: isSat ? "rgba(50,180,120,0.30)" : "rgba(27,138,90,0.25)", stroke: "rgba(18,96,62,0.74)" };
  if (kind === "MALPF") return { fill: isSat ? "rgba(220,170,50,0.28)" : "rgba(180,130,30,0.24)", stroke: "rgba(130,92,16,0.66)" };
  return { fill: isSat ? "rgba(60,165,135,0.26)" : "rgba(34,120,98,0.22)", stroke: "rgba(22,86,70,0.64)" };
}

function mapCountyHasLocalGis(st, layer) {
  if (demo || !LOCAL_GIS_LAYERS.has(layer)) return false;
  return (st.countyMeta || []).some(c => st.counties.has(c.slug) && (c.gis_counts?.[layer] || 0) > 0);
}

function mapPreprojectGis(items, dropRaw = false) {
  for (const item of items) {
    if (item._g) continue;
    let minMx = Infinity, maxMx = -Infinity, minMy = Infinity, maxMy = -Infinity;
    const rings = [];
    for (const ring of item.g || []) {
      if (ring.length < 2) continue;
      const out = new Float64Array(ring.length * 2);
      for (let i = 0; i < ring.length; i++) {
        const mx = (ring[i][0] + 180) / 360;
        const my = latToNormY(ring[i][1]);
        out[i * 2] = mx;
        out[i * 2 + 1] = my;
        if (mx < minMx) minMx = mx;
        if (mx > maxMx) maxMx = mx;
        if (my < minMy) minMy = my;
        if (my > maxMy) maxMy = my;
      }
      rings.push(out);
    }
    item._g = rings;
    item._b = [minMx, maxMx, minMy, maxMy];
    if (dropRaw) delete item.g;
  }
  return items;
}

async function mapFetchGisLayer(st, layer) {
  if (!st || !st.canvas?.isConnected || demo || !LOCAL_GIS_LAYERS.has(layer)) return;
  if (!st.overlays.has(layer)) return;
  const bounds = mapViewBounds(st);
  const minLat = Math.max(MD_QUERY_BOUNDS.minLat, bounds.minLat);
  const maxLat = Math.min(MD_QUERY_BOUNDS.maxLat, bounds.maxLat);
  const minLon = Math.max(MD_QUERY_BOUNDS.minLon, bounds.minLon);
  const maxLon = Math.min(MD_QUERY_BOUNDS.maxLon, bounds.maxLon);
  if (minLat >= maxLat || minLon >= maxLon) return;
  const counties = [...st.counties].join(",") || "calvert";
  const key = `${layer}|${counties}|${st.gisVersion}|${minLat.toFixed(4)}|${maxLat.toFixed(4)}|${minLon.toFixed(4)}|${maxLon.toFixed(4)}`;
  const prev = st.gisLayers.get(layer);
  if (prev && prev.key === key) return;
  st.gisCtrls.get(layer)?.abort();
  const ctrl = new AbortController();
  st.gisCtrls.set(layer, ctrl);
  const params = new URLSearchParams({
    layer, counties,
    minLat: minLat.toFixed(5), maxLat: maxLat.toFixed(5),
    minLon: minLon.toFixed(5), maxLon: maxLon.toFixed(5),
  });
  try {
    const res = await fetch(apiBase + "map/gis-layer?" + params, { signal: ctrl.signal });
    if (!res.ok) throw new Error();
    const data = await res.json();
    if (mapState !== st || !st.overlays.has(layer)) return;
    st.gisLayers.set(layer, {
      key,
      items: Array.isArray(data.items) ? mapPreprojectGis(data.items) : [],
      covered: data.covered || [],
      uncovered: data.uncovered || [],
      savedAt: data.saved_at || {},
      truncated: Boolean(data.truncated),
    });
    mapUpdateStatus(st);
    mapRequestDraw(st);
  } catch (err) {
    if (err.name === "AbortError") return;
  }
}

function mapScheduleGisLayers(st) {
  if (demo) return;
  clearTimeout(st.gisTimer);
  const active = [...st.overlays].filter(k => LOCAL_GIS_LAYERS.has(k));
  if (!active.length) return;
  st.gisTimer = setTimeout(() => {
    for (const layer of active) mapFetchGisLayer(st, layer);
  }, 120);
}

function mapDrawGisVectors(st, ctx, layer, w, h, isSat) {
  const entry = st.gisLayers.get(layer);
  if (!entry || !entry.items.length) return false;
  const worldScale = TILE_SIZE * Math.pow(2, st.zoom);
  const ox = lonToWorldX(st.centerLon, st.zoom) - w / 2;
  const oy = latToWorldY(st.centerLat, st.zoom) - h / 2;
  const minMx = ox / worldScale;
  const maxMx = (ox + w) / worldScale;
  const minMy = oy / worldScale;
  const maxMy = (oy + h) / worldScale;
  ctx.save();
  ctx.lineWidth = st.zoom >= 15 ? 1.2 : 0.85;
  for (const item of entry.items) {
    if (!st.counties.has(item.c)) continue;
    const b = item._b;
    if (b && (b[1] < minMx || b[0] > maxMx || b[3] < minMy || b[2] > maxMy)) continue;
    const style = mapGisStyle(layer, item.k, isSat);
    mapTraceShape(st, ctx, item, w, h, worldScale, ox, oy);
    ctx.fillStyle = style.fill;
    ctx.fill();
    ctx.strokeStyle = style.stroke;
    ctx.stroke();
  }
  ctx.restore();
  return entry.covered.length > 0;
}

function mapUpdateGisLegend(st) {
  const el = $(".mapGisLegend", st.root);
  if (!el) return;
  const chips = [];
  if (st.overlays.has("flood")) {
    chips.push(
      '<span><i style="background:#d63031"></i>VE/V</span>',
      '<span><i style="background:#1d6fd6"></i>AE/A</span>',
      '<span><i style="background:#f5a623"></i>0.2% X</span>',
    );
  }
  if (st.overlays.has("wetlands")) {
    chips.push(
      '<span><i style="background:#0d8a64"></i>SSC</span>',
      '<span><i style="background:#16a085"></i>DNR</span>',
      '<span><i style="background:#2eb898"></i>NWI</span>',
    );
  }
  if (st.overlays.has("easements")) {
    chips.push(
      '<span><i style="background:#2e7d32"></i>DNR</span>',
      '<span><i style="background:#1b8a5a"></i>FCA</span>',
      '<span><i style="background:#7b1fa2"></i>MET</span>',
      '<span><i style="background:#6a8e23"></i>RL</span>',
      '<span><i style="background:#b4821e"></i>MALPF</span>',
    );
  }
  el.hidden = !chips.length;
  el.innerHTML = chips.join("");
}

function mapUpdateStatus(st) {
  const attr = $(".mapAttribution", st.root);
  if (!attr) return;
  const parts = [];
  if (cacheOnly(st)) parts.push("Cache only · layers may be incomplete or dated");
  if (st.failedParcels.size && st.showLots) parts.push("Lot coverage incomplete");
  if (st.basemap !== "plain") {
    const failed = [...st.failedTiles.keys()].some(key => key.startsWith(st.basemap + "/"));
    parts.push((MAP_ATTRIBUTION[st.basemap] || "") + (failed ? " unavailable in part" : ""));
  }
  for (const ov of st.overlays) {
    if (MAP_OVERLAY_ATTR[ov]) {
      const gisEntry = LOCAL_GIS_LAYERS.has(ov) ? st.gisLayers.get(ov) : null;
      const isLocal = gisEntry && gisEntry.covered?.length > 0;
      const savedDate = isLocal ? Object.values(gisEntry.savedAt || {}).filter(Boolean).sort()[0] : "";
      if (isLocal && !(gisEntry.uncovered?.length > 0)) {
        parts.push(`${MAP_OVERLAY_ATTR[ov]} (local${savedDate ? " · " + savedDate : ""})`);
        continue;
      }
      const minZoom = MAP_OVERLAY_MIN_ZOOM[ov] || 8;
      if (Math.round(st.zoom) < minZoom) {
        parts.push(isLocal ? `${MAP_OVERLAY_ATTR[ov]} (local)` : MAP_OVERLAY_ATTR[ov] + " (zoom in)");
      } else {
        const failed = [...st.failedTiles.keys()].some(key => key.startsWith("ovm/" + ov + "/"));
        parts.push(MAP_OVERLAY_ATTR[ov] + (isLocal ? " (local+online)" : "") + (failed ? " unavailable in part" : ""));
      }
    }
  }
  if (st.showLots && st.zoom >= lotMinZoom(st)) {
    parts.push(demo ? "Sample lot lines" : "Parcels © MD iMAP");
  }
  if (!parts.length) {
    attr.hidden = true;
    attr.textContent = "";
  } else {
    attr.hidden = false;
    attr.textContent = parts.join(" · ");
  }
  mapUpdateGisLegend(st);
}

function mapDrainParcelQueue(st) {
  if (!st.parcelQueue) st.parcelQueue = [];
  while ((st.parcelInflight || 0) < MAX_PARCEL_INFLIGHT && st.parcelQueue.length) {
    const [tx, ty] = st.parcelQueue.shift();
    mapStartParcelTile(st, tx, ty);
  }
}

function mapStartParcelTile(st, tx, ty) {
  const key = `${PARCEL_TILE_ZOOM}/${tx}/${ty}?offline=${offlineFlag(st)}`;
  const rec = st.parcelTiles.get(key);
  if (!rec || rec.items || rec.started) return;
  rec.started = true;
  st.parcelInflight = (st.parcelInflight || 0) + 1;
  fetch(`${apiBase}map/parcels/${PARCEL_TILE_ZOOM}/${tx}/${ty}?offline=${offlineFlag(st)}`)
    .then(r => { if (!r.ok) throw Error(); return r.json(); })
    .then(items => {
      rec.items = Array.isArray(items)
        ? (st.map ? mapPrepParcelGl(items) : mapPreprojectGis(items, true))
        : [];
      rec.loading = false;
      st.parcelVersion = (st.parcelVersion || 0) + 1;
      if (st.failedParcels.delete(key)) mapUpdateStatus(st);
      if (mapState === st) {
        if (st.map) mapLibreScheduleParcelSync(st);
        else mapRequestDraw(st);
      }
    })
    .catch(() => {
      st.parcelTiles.delete(key);
      st.failedParcels.set(key, Date.now());
      mapUpdateStatus(st);
    })
    .finally(() => {
      st.parcelInflight = Math.max(0, (st.parcelInflight || 1) - 1);
      mapDrainParcelQueue(st);
    });
}

function mapLoadParcelTile(st, tx, ty, vis) {
  const key = `${PARCEL_TILE_ZOOM}/${tx}/${ty}?offline=${offlineFlag(st)}`;
  if (st.parcelTiles.has(key)) {
    const val = st.parcelTiles.get(key);
    st.parcelTiles.delete(key);
    st.parcelTiles.set(key, val);
    // Recover any entry that was previously dequeued before starting.
    if (!val.items && !val.started) {
      if (!st.parcelQueue) st.parcelQueue = [];
      if ((st.parcelInflight || 0) < MAX_PARCEL_INFLIGHT) mapStartParcelTile(st, tx, ty);
      else if (!st.parcelQueue.some(([qx, qy]) => qx === tx && qy === ty)) st.parcelQueue.push([tx, ty]);
    }
    return val;
  }
  const failAt = st.failedParcels.get(key);
  if (failAt && Date.now() - failAt < 30000) return null;
  const rec = { items: null, loading: true, started: false, tx, ty };
  st.parcelTiles.set(key, rec);
  if (st.parcelTiles.size > MAX_PARCEL_TILES) {
    for (const [oldKey, oldRec] of st.parcelTiles) {
      if (st.parcelTiles.size <= MAX_PARCEL_TILES) break;
      if (oldRec.loading || oldRec.started && !oldRec.items) continue;
      if (vis && oldRec.tx >= vis.minX && oldRec.tx <= vis.maxX && oldRec.ty >= vis.minY && oldRec.ty <= vis.maxY) continue;
      st.parcelTiles.delete(oldKey);
    }
  }
  if (!st.parcelQueue) st.parcelQueue = [];
  if ((st.parcelInflight || 0) < MAX_PARCEL_INFLIGHT) mapStartParcelTile(st, tx, ty);
  else st.parcelQueue.push([tx, ty]);
  return rec;
}

function mapVisiblePolygons(st) {
  if (!st.showLots || st.zoom < lotMinZoom(st)) return [];
  const z = PARCEL_TILE_ZOOM;
  const n = 1 << z;
  const bounds = mapViewBounds(st);
  const toX = lon => Math.max(0, Math.min(n - 1, Math.floor(lonToWorldX(lon, z) / TILE_SIZE)));
  const toY = lat => Math.max(0, Math.min(n - 1, Math.floor(latToWorldY(lat, z) / TILE_SIZE)));
  const minX = toX(bounds.minLon), maxX = toX(bounds.maxLon);
  const minY = toY(bounds.maxLat), maxY = toY(bounds.minLat);
  const vis = { minX, maxX, minY, maxY };
  const suffix = `?offline=${offlineFlag(st)}`;
  // Request tiles closest to the viewport center first, caching both the sorted tile
  // order and the deduplicated polygon list until bounds, offline mode, or tile/county state changes.
  const coordsKey = `${minX},${maxX},${minY},${maxY}`;
  let coords = st._parcelCoordsKey === coordsKey ? st._parcelCoords : null;
  if (!coords) {
    if (st.parcelQueue?.length) {
      const kept = [];
      for (const pair of st.parcelQueue) {
        const [qx, qy] = pair;
        if (qx >= minX && qx <= maxX && qy >= minY && qy <= maxY) {
          kept.push(pair);
        } else {
          const qKey = `${PARCEL_TILE_ZOOM}/${qx}/${qy}${suffix}`;
          const stub = st.parcelTiles.get(qKey);
          if (stub && !stub.started && !stub.items) st.parcelTiles.delete(qKey);
        }
      }
      st.parcelQueue = kept;
    }
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    coords = [];
    for (let ty = minY; ty <= maxY; ty++) {
      const dy2 = (ty - cy) ** 2;
      for (let tx = minX; tx <= maxX; tx++) {
        coords.push([tx, ty, (tx - cx) ** 2 + dy2]);
      }
    }
    coords.sort((a, b) => a[2] - b[2]);
    st._parcelCoordsKey = coordsKey;
    st._parcelCoords = coords;
  }
  const outKey = `${coordsKey}|${suffix}|${st.parcelVersion || 0}`;
  if (st._parcelOutKey === outKey && st._parcelOut) return st._parcelOut;
  const seen = new Set();
  const out = [];
  for (const [tx, ty] of coords) {
    const tile = mapLoadParcelTile(st, tx, ty, vis);
    if (!tile?.items) continue;
    for (const poly of tile.items) {
      if (!st.counties.has(poly.county)) continue;
      const sk = shapeKey(poly);
      if (seen.has(sk)) continue;
      seen.add(sk);
      out.push(poly);
    }
  }
  st._parcelOutKey = outKey;
  st._parcelOut = out;
  return out;
}

function mapTracePolygon(st, ctx, rings, w, h) {
  const cx = lonToWorldX(st.centerLon, st.zoom);
  const cy = latToWorldY(st.centerLat, st.zoom);
  const worldScale = TILE_SIZE * Math.pow(2, st.zoom);
  ctx.beginPath();
  for (const ring of rings) {
    for (let i = 0; i < ring.length; i++) {
      const lon = ring[i][0], lat = ring[i][1];
      const x = ((lon + 180) / 360) * worldScale - cx + w / 2;
      const rad = (lat * Math.PI) / 180;
      const y = ((1 - Math.log(Math.tan(Math.PI / 4 + rad / 2)) / Math.PI) / 2) * worldScale - cy + h / 2;
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.closePath();
  }
}

function mapTraceProjected(ctx, rings, worldScale, ox, oy) {
  ctx.beginPath();
  for (const arr of rings) {
    if (arr.length < 4) continue;
    ctx.moveTo(arr[0] * worldScale - ox, arr[1] * worldScale - oy);
    for (let i = 2; i < arr.length; i += 2) {
      ctx.lineTo(arr[i] * worldScale - ox, arr[i + 1] * worldScale - oy);
    }
    ctx.closePath();
  }
}

function mapTraceShape(st, ctx, shape, w, h, worldScale, ox, oy) {
  if (shape._g) mapTraceProjected(ctx, shape._g, worldScale, ox, oy);
  else mapTracePolygon(st, ctx, shape.g, w, h);
}

function mapPointInRing(lon, lat, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const xi = ring[i][0], yi = ring[i][1];
    const xj = ring[j][0], yj = ring[j][1];
    const intersect = ((yi > lat) !== (yj > lat)) &&
      (lon < ((xj - xi) * (lat - yi)) / (yj - yi || 1e-12) + xi);
    if (intersect) inside = !inside;
  }
  return inside;
}

function mapPointInProjRing(mx, my, arr) {
  if (arr.length < 6) return false;
  let inside = false;
  for (let i = 0, j = arr.length - 2; i < arr.length; j = i, i += 2) {
    const xi = arr[i], yi = arr[i + 1];
    const xj = arr[j], yj = arr[j + 1];
    const intersect = ((yi > my) !== (yj > my)) &&
      (mx < ((xj - xi) * (my - yi)) / (yj - yi || 1e-12) + xi);
    if (intersect) inside = !inside;
  }
  return inside;
}

function mapRingContains(poly, ring, lon, lat, mx, my) {
  return poly._g ? mapPointInProjRing(mx, my, ring) : mapPointInRing(lon, lat, ring);
}

function mapParcelContains(poly, lon, lat) {
  const mx = (lon + 180) / 360;
  const my = latToNormY(lat);
  const rings = poly._g || poly.g || [];
  const holes = poly.h || [];
  let i = 0;
  while (i < rings.length) {
    if (holes.includes(i)) {
      i += 1;
      continue;
    }
    const exteriorHit = mapRingContains(poly, rings[i], lon, lat, mx, my);
    i += 1;
    let inHole = false;
    while (i < rings.length && holes.includes(i)) {
      if (exteriorHit && mapRingContains(poly, rings[i], lon, lat, mx, my)) inHole = true;
      i += 1;
    }
    if (exteriorHit && !inHole) return true;
  }
  return false;
}

function mapFindPolygonAt(st, lon, lat) {
  if (!st.showLots || st.zoom < lotMinZoom(st)) return null;
  const mx = (lon + 180) / 360;
  const my = latToNormY(lat);
  for (const [key, tile] of st.parcelTiles) {
    if (!tile.items || !key.endsWith("?offline=" + offlineFlag(st))) continue;
    for (const poly of tile.items) {
      if (!st.counties.has(poly.county)) continue;
      const b = poly._b;
      if (b && (mx < b[0] || mx > b[1] || my < b[2] || my > b[3])) continue;
      if (mapParcelContains(poly, lon, lat)) return poly;
    }
  }
  return null;
}

function mapHoverTarget(st, px, py) {
  const hit = mapFindHit(st, px, py);
  if (hit) return hit;
  if (!st.showLots || st.zoom < lotMinZoom(st)) return null;
  const [lon, lat] = mapUnproject(st, px, py);
  const poly = mapFindPolygonAt(st, lon, lat);
  if (!poly) return null;
  const key = shapeKey(poly);
  return st.company.find(p => parcelKey(p) === key) || {
    parcel_id: poly.id,
    county_slug: poly.county,
    county: poly.county,
    status: "none",
    lon,
    lat,
  };
}

function mapScaleBar(st, ctx, w, h) {
  const pxPerFoot = mapPxPerFoot(st);
  const targets = [50, 100, 200, 500, 1000, 2000, 2640, 5280, 10560, 26400, 52800];
  let feet = targets[0];
  for (const t of targets) {
    if (t * pxPerFoot <= 130) feet = t;
  }
  const px = Math.max(36, Math.round(feet * pxPerFoot));
  const label = feet >= 5280
    ? (feet / 5280) + " mi"
    : feet === 2640 ? "0.5 mi" : feet.toLocaleString() + " ft";
  ctx.save();
  ctx.font = "600 11.5px Segoe UI, system-ui, sans-serif";
  const textW = ctx.measureText(label).width;
  const boxW = px + textW + 26;
  const boxH = 26;
  const bx = 14, by = h - 14 - boxH;
  ctx.fillStyle = "rgba(18, 20, 23, 0.92)";
  ctx.strokeStyle = "#2A2E36";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.roundRect(bx, by, boxW, boxH, 7);
  ctx.fill();
  ctx.stroke();
  ctx.strokeStyle = "#EAAA00";
  ctx.lineWidth = 1.6;
  const lineY = by + 16;
  ctx.beginPath();
  ctx.moveTo(bx + 9, lineY - 4);
  ctx.lineTo(bx + 9, lineY);
  ctx.lineTo(bx + 9 + px, lineY);
  ctx.lineTo(bx + 9 + px, lineY - 4);
  ctx.stroke();
  ctx.fillStyle = "#F5F6F8";
  ctx.textBaseline = "middle";
  ctx.fillText(label, bx + 16 + px, by + boxH / 2 + 0.5);
  ctx.restore();
}

function mapDrawLabel(ctx, text, x, y, onDark) {
  ctx.font = "600 11.5px Segoe UI, system-ui, sans-serif";
  ctx.lineWidth = 3;
  ctx.lineJoin = "round";
  ctx.strokeStyle = onDark ? "rgba(11, 12, 14, 0.88)" : "rgba(255, 255, 255, 0.92)";
  ctx.strokeText(text, x, y);
  ctx.fillStyle = onDark ? "#F5F6F8" : "#162f31";
  ctx.fillText(text, x, y);
}

function mapRgba32(r, g, b, a) {
  return ((a & 255) << 24) | ((b & 255) << 16) | ((g & 255) << 8) | (r & 255);
}

function mapDrawBgDots(st, ctx, w, h, isSat, isRoad) {
  // Rasterize 225k–710k county dots into a buffered offscreen bitmap with direct
  // Uint32Array pixel writes so dragging blits ONE image instead of stroking paths.
  const margin = 128;
  const bw = Math.max(1, Math.round(w) + margin * 2);
  const bh = Math.max(1, Math.round(h) + margin * 2);
  const dotSize = st.zoom >= 17 ? 5 : st.zoom >= 15 ? 4 : st.zoom >= 13 ? 3 : 2;
  const worldScale = TILE_SIZE * Math.pow(2, st.zoom);
  const cx = lonToWorldX(st.centerLon, st.zoom);
  const cy = latToWorldY(st.centerLat, st.zoom);
  const colorKey = `${st.basemap}|${st.status === "none" ? "n" : "a"}|${dotSize}|${[...st.counties].join(",")}|${st.bgVersion || 0}`;
  const cache = st.bgLayer;
  if (cache && cache.key === colorKey && cache.zoom === st.zoom && cache.w === bw && cache.h === bh) {
    const shiftX = cx - cache.cx;
    const shiftY = cy - cache.cy;
    if (Math.abs(shiftX) <= margin && Math.abs(shiftY) <= margin) {
      ctx.drawImage(cache.canvas, -margin - shiftX, -margin - shiftY);
      return;
    }
  }
  const off = cache?.canvas || document.createElement("canvas");
  if (off.width !== bw || off.height !== bh) {
    off.width = bw;
    off.height = bh;
  }
  const octx = off.getContext("2d");
  const img = octx.createImageData(bw, bh);
  const px = new Uint32Array(img.data.buffer);
  const color = isSat
    ? (st.status === "none" ? mapRgba32(255, 255, 255, 230) : mapRgba32(220, 250, 245, 175))
    : isRoad
      ? (st.status === "none" ? mapRgba32(38, 62, 68, 200) : mapRgba32(30, 82, 74, 110))
      : (st.status === "none" ? mapRgba32(126, 147, 154, 255) : mapRgba32(128, 149, 156, 135));
  const ox = cx - bw / 2;
  const oy = cy - bh / 2;
  const minMx = ox / worldScale;
  const maxMx = (ox + bw) / worldScale;
  const minMy = oy / worldScale;
  const maxMy = (oy + bh) / worldScale;
  const half = dotSize >> 1;
  for (const slug of st.counties) {
    const bg = st.countyBg.get(slug);
    if (!bg || !bg.length) continue;
    for (let i = 0; i < bg.length; i += 2) {
      const mx = bg[i], my = bg[i + 1];
      if (mx < minMx || mx > maxMx || my < minMy || my > maxMy) continue;
      const sx = ((mx * worldScale - ox) | 0) - half;
      const sy = ((my * worldScale - oy) | 0) - half;
      for (let dy = 0; dy < dotSize; dy++) {
        const y = sy + dy;
        if (y < 0 || y >= bh) continue;
        const row = y * bw;
        for (let dx = 0; dx < dotSize; dx++) {
          const x = sx + dx;
          if (x >= 0 && x < bw) px[row + x] = color;
        }
      }
    }
  }
  octx.putImageData(img, 0, 0);
  st.bgLayer = { canvas: off, key: colorKey, zoom: st.zoom, cx, cy, w: bw, h: bh };
  ctx.drawImage(off, -margin, -margin);
}

function mapDraw(st) {
  if (st.map) {
    mapLibreSync(st);
    return;
  }
  const canvas = st.canvas;
  if (!canvas || !canvas.isConnected) return;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = st.width, h = st.height;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const isSat = st.basemap === "satellite";
  const isRoad = st.basemap === "road";

  // Backdrop
  ctx.fillStyle = isSat ? "#1c2e33" : "#121417";
  ctx.fillRect(0, 0, w, h);

  const bounds = mapViewBounds(st);

  // Basemap tiles or plain offline graticule
  if (st.basemap === "plain") {
    const span = Math.max(bounds.maxLat - bounds.minLat, 0.0005);
    const step = span > 0.3 ? 0.1 : span > 0.12 ? 0.05 : span > 0.04 ? 0.01 : span > 0.015 ? 0.005 : 0.001;
    ctx.strokeStyle = "#2A2E36";
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let lat = Math.floor(bounds.minLat / step) * step; lat <= bounds.maxLat + step; lat += step) {
      const [, y] = mapProject(st, st.centerLon, lat);
      ctx.moveTo(0, Math.round(y) + 0.5);
      ctx.lineTo(w, Math.round(y) + 0.5);
    }
    for (let lon = Math.floor(bounds.minLon / step) * step; lon <= bounds.maxLon + step; lon += step) {
      const [x] = mapProject(st, lon, st.centerLat);
      ctx.moveTo(Math.round(x) + 0.5, 0);
      ctx.lineTo(Math.round(x) + 0.5, h);
    }
    ctx.stroke();
  } else {
    mapDrawTileLayer(st, ctx, st.basemap, 1);
    if (isSat && st.showLabels) {
      mapDrawTileLayer(st, ctx, "roads", 0.85);
      mapDrawTileLayer(st, ctx, "labels", 0.95);
    }
  }

  // Optional public GIS overlays (local vectors when saved, raster meta-tiles fallback otherwise)
  for (const ov of st.overlays) {
    if (LOCAL_GIS_LAYERS.has(ov)) {
      const entry = st.gisLayers.get(ov);
      const localCovered = entry?.covered?.length > 0;
      const needsFallback = !entry || entry.uncovered?.length > 0 || !localCovered;
      if (needsFallback && !(localCovered && st.countyMeta.filter(c => st.counties.has(c.slug)).every(c => (c.gis_counts?.[ov] || 0) > 0))) {
        if (!mapCountyHasLocalGis(st, ov) || entry?.uncovered?.length > 0) {
          mapDrawOverlayLayer(st, ctx, ov, 0.65);
        }
      }
      if (entry?.items?.length) {
        mapDrawGisVectors(st, ctx, ov, w, h, isSat);
      }
    } else {
      mapDrawOverlayLayer(st, ctx, ov, ov === "contours" ? 0.85 : 0.65);
    }
  }

  // Real Maryland parcel boundary polygons (visible at zoom >= lotMinZoom)
  const polys = mapVisiblePolygons(st);
  const statusByPan = new Map();
  for (const p of st.company) statusByPan.set(parcelKey(p), p.status);
  const polyWorldScale = TILE_SIZE * Math.pow(2, st.zoom);
  const polyOx = lonToWorldX(st.centerLon, st.zoom) - w / 2;
  const polyOy = latToWorldY(st.centerLat, st.zoom) - h / 2;
  const polyMinMx = polyOx / polyWorldScale;
  const polyMaxMx = (polyOx + w) / polyWorldScale;
  const polyMinMy = polyOy / polyWorldScale;
  const polyMaxMy = (polyOy + h) / polyWorldScale;
  if (polys.length) {
    ctx.save();
    for (const poly of polys) {
      const b = poly._b;
      if (b && (b[1] < polyMinMx || b[0] > polyMaxMx || b[3] < polyMinMy || b[2] > polyMaxMy)) continue;
      const status = statusByPan.get(shapeKey(poly)) || "none";
      const isSel = parcelKey(st.selected?.parcel) === shapeKey(poly);
      const isHov = parcelKey(st.hovered) === shapeKey(poly);
      if (isSel || isHov) continue; // drawn on top below
      if (st.category && status === "none") continue;
      if (st.status && status !== st.status) continue;
      mapTraceShape(st, ctx, poly, w, h, polyWorldScale, polyOx, polyOy);
      if (status !== "none") {
        const rgb = MAP_POLY_RGB[status];
        ctx.fillStyle = `rgba(${rgb}, ${isSat ? 0.28 : 0.22})`;
        ctx.fill("evenodd");
        ctx.strokeStyle = mapLotStroke(st);
        ctx.lineWidth = 1.55;
        ctx.stroke();
      } else {
        ctx.strokeStyle = mapLotStroke(st);
        ctx.lineWidth = isSat ? 1.25 : 1.15;
        ctx.stroke();
      }
    }
    ctx.restore();
  }

  // Highlight hovered parcel polygon
  if (st.hovered && polys.length) {
    const hPoly = polys.find(poly => shapeKey(poly) === parcelKey(st.hovered));
    if (hPoly) {
      ctx.save();
      mapTraceShape(st, ctx, hPoly, w, h, polyWorldScale, polyOx, polyOy);
      ctx.fillStyle = isSat ? "rgba(255, 77, 90, 0.26)" : "rgba(214, 40, 57, 0.20)";
      ctx.fill("evenodd");
      ctx.strokeStyle = mapLotStroke(st, "hover");
      ctx.lineWidth = 2.2;
      ctx.stroke();
      ctx.restore();
    }
  }

  // Highlight selected parcel exact boundary polygon (works even from search/zoom out)
  const selShape = st.selectedShape || (st.selected && polys.find(poly => shapeKey(poly) === parcelKey(st.selected.parcel)));
  if (selShape && st.selected) {
    ctx.save();
    mapTraceShape(st, ctx, selShape, w, h, polyWorldScale, polyOx, polyOy);
    ctx.fillStyle = isSat ? "rgba(255, 59, 74, 0.30)" : "rgba(200, 16, 46, 0.24)";
    ctx.fill("evenodd");
    ctx.strokeStyle = mapLotStroke(st, "selected");
    ctx.lineWidth = 2.8;
    ctx.stroke();
    ctx.restore();
  }

  // Optional neighbor search radius ring around selected parcel
  if (st.selected) {
    const [sx, sy] = mapProject(st, st.selected.parcel.lon, st.selected.parcel.lat);
    const radiusPx = st.radiusFt * mapPxPerFoot(st);
    if (radiusPx > 4 && radiusPx < 4000) {
      ctx.save();
      ctx.fillStyle = "rgba(234, 170, 0, 0.12)";
      ctx.strokeStyle = "rgba(234, 170, 0, 0.85)";
      ctx.lineWidth = isSat ? 2 : 1.6;
      ctx.setLineDash([6, 5]);
      ctx.beginPath();
      ctx.arc(sx, sy, radiusPx, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      ctx.restore();
    }
  }

  // Fast background render of enabled county parcel coordinates (buffered offscreen bitmap)
  const showBg = !st.category && (!st.status || st.status === "none") && !(st.showLots && polys.length);
  if (showBg && st.countyBg.size) {
    mapDrawBgDots(st, ctx, w, h, isSat, isRoad);
  }

  // Neighbor connector lines
  if (st.selected && st.selected.neighbors?.length) {
    const [sx, sy] = mapProject(st, st.selected.parcel.lon, st.selected.parcel.lat);
    ctx.save();
    ctx.strokeStyle = isSat ? "rgba(255, 255, 255, 0.4)" : "rgba(245, 246, 248, 0.22)";
    ctx.lineWidth = 1.1;
    for (const n of st.selected.neighbors) {
      if (n.status === "none" && !st.workOnly && !st.neighborCategory) continue;
      const [nx, ny] = mapProject(st, n.lon, n.lat);
      ctx.beginPath();
      ctx.moveTo(sx, sy);
      ctx.lineTo(nx, ny);
      ctx.stroke();
    }
    ctx.restore();
  }

  // Neighbor dots
  if (st.selected && st.selected.neighbors?.length) {
    for (const n of st.selected.neighbors) {
      const [nx, ny] = mapProject(st, n.lon, n.lat);
      if (nx < -20 || nx > w + 20 || ny < -20 || ny > h + 20) continue;
      ctx.beginPath();
      ctx.arc(nx, ny, n.status === "none" ? 3.8 : 6, 0, Math.PI * 2);
      ctx.fillStyle = n.status === "none" ? (isSat ? "#dce7e8" : "#5f7a82") : MAP_COLORS[n.status];
      ctx.fill();
      ctx.strokeStyle = isSat ? "#122124" : "#0B0C0E";
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }
  }

  // Company-linked parcel markers (review/pending/active on top)
  const radius = st.zoom >= 16 ? 8.5 : st.zoom >= 14 ? 7.4 : st.zoom >= 12 ? 6.4 : 5.6;
  const order = { none: 0, previous: 1, active: 2, pending: 3, review: 4 };
  const ordered = st.company.slice().sort((a, b) => (order[a.status] || 0) - (order[b.status] || 0));
  for (const p of ordered) {
    const [x, y] = mapProject(st, p.lon, p.lat);
    if (x < -20 || x > w + 20 || y < -20 || y > h + 20) continue;
    const isSel = parcelKey(st.selected?.parcel) === parcelKey(p);
    const isHov = parcelKey(st.hovered) === parcelKey(p);
    const r = isSel ? radius + 3.5 : isHov ? radius + 2 : radius;
    ctx.beginPath();
    ctx.arc(x, y, r + 2.2, 0, Math.PI * 2);
    ctx.fillStyle = isSel ? "rgba(234, 170, 0, 0.55)" : "rgba(18, 20, 23, 0.95)";
    ctx.fill();
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fillStyle = MAP_COLORS[p.status] || MAP_COLORS.none;
    ctx.fill();
    if (isSel || isHov) {
      ctx.strokeStyle = "#EAAA00";
      ctx.lineWidth = 2;
      ctx.stroke();
    }
    if (st.zoom >= 15.2 && p.address) {
      mapDrawLabel(ctx, p.address, x + r + 5, y + 4, isSat || st.basemap === "plain");
    }
  }

  // Selected public (gray) parcel pin
  if (st.selected && st.selected.status === "none") {
    const [x, y] = mapProject(st, st.selected.parcel.lon, st.selected.parcel.lat);
    ctx.beginPath();
    ctx.arc(x, y, 9, 0, Math.PI * 2);
    ctx.fillStyle = "rgba(234, 170, 0, 0.35)";
    ctx.fill();
    ctx.beginPath();
    ctx.arc(x, y, 6, 0, Math.PI * 2);
    ctx.fillStyle = "#C8102E";
    ctx.fill();
    ctx.strokeStyle = "#EAAA00";
    ctx.lineWidth = 2;
    ctx.stroke();
  }

  // Hovered public parcel highlight
  if (st.hovered && st.hovered.status === "none") {
    const [x, y] = mapProject(st, st.hovered.lon, st.hovered.lat);
    ctx.beginPath();
    ctx.arc(x, y, 5.5, 0, Math.PI * 2);
    ctx.fillStyle = "#EAAA00";
    ctx.fill();
    ctx.strokeStyle = "#0B0C0E";
    ctx.lineWidth = 1.6;
    ctx.stroke();
  }

  // Compass / north arrow (top-right inside canvas)
  ctx.save();
  ctx.translate(w - 30, 32);
  ctx.fillStyle = "rgba(18,20,23,0.92)";
  ctx.strokeStyle = "#2A2E36";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.arc(0, 0, 16, 0, Math.PI * 2);
  ctx.fill();
  ctx.stroke();
  ctx.fillStyle = "#EAAA00";
  ctx.beginPath();
  ctx.moveTo(0, -10);
  ctx.lineTo(4.2, 2);
  ctx.lineTo(0, -1);
  ctx.lineTo(-4.2, 2);
  ctx.closePath();
  ctx.fill();
  ctx.font = "700 8px Segoe UI, system-ui, sans-serif";
  ctx.textAlign = "center";
  ctx.fillText("N", 0, 11);
  ctx.restore();

  mapScaleBar(st, ctx, w, h);
  const statusKey = `${st.zoom >= lotMinZoom(st)}|${st.basemap}|${cacheOnly(st)}|${st.showLots}|${st.failedParcels.size > 0}|${st.failedTiles.size}|${[...st.overlays].join(",")}`;
  if (st._lastStatusKey !== statusKey) {
    st._lastStatusKey = statusKey;
    mapUpdateStatus(st);
  }
}

function mapFindHit(st, px, py) {
  const threshold = 11;
  const maxD2 = threshold * threshold;
  let best = null, bestDist = maxD2;
  const worldScale = TILE_SIZE * Math.pow(2, st.zoom);
  const ox = lonToWorldX(st.centerLon, st.zoom) - st.width / 2;
  const oy = latToWorldY(st.centerLat, st.zoom) - st.height / 2;
  for (const list of [st.company, st.publicPoints]) {
    for (const p of list) {
      const mx = p._mx !== undefined ? p._mx : (p.lon + 180) / 360;
      const my = p._my !== undefined ? p._my : latToNormY(p.lat);
      const dx = mx * worldScale - ox - px;
      const dy = my * worldScale - oy - py;
      const d2 = dx * dx + dy * dy;
      if (d2 > maxD2) continue;
      const bias = p.status !== "none" ? d2 * 0.55 : d2;
      if (bias < bestDist) {
        bestDist = bias;
        best = p;
      }
    }
  }
  return best;
}

function mapShowTooltip(st, point, px, py) {
  const tip = $(".mapTip", st.root);
  if (!tip) return;
  if (!point) {
    tip.hidden = true;
    return;
  }
  const lot = [point.lot && "Lot " + point.lot, point.block && "Blk " + point.block, point.section && "Sec " + point.section]
    .filter(Boolean).join(" · ");
  const meta = point.status !== "none"
    ? plural(point.documents || 0, "file") + (point.projects ? " · " + plural(point.projects, "project") : "")
    : (point.acres ? point.acres + " ac" : "Public parcel");
  tip.innerHTML = `<div class="mapTipHead"><i class="dot-${esc(point.status || "none")}"></i><strong>${esc(point.address || "Parcel " + point.parcel_id)}</strong></div>
    <small>${esc([point.county, point.parcel_id, point.subdivision_name, lot, meta].filter(Boolean).join(" · "))}</small>`;
  tip.hidden = false;
  const left = Math.min(Math.max(12, px + 14), st.width - 250);
  const top = Math.max(12, py - 56);
  tip.style.left = left + "px";
  tip.style.top = top + "px";
}

function mapApplyHoverMeta(point, info) {
  if (!point || !info?.found) return point;
  return {
    ...point,
    address: point.address || info.address || "",
    county: point.county || info.county || "",
    subdivision_name: point.subdivision_name || info.subdivision_name || "",
    lot: point.lot || info.lot || "",
    block: point.block || info.block || "",
    section: point.section || info.section || "",
    acres: point.acres || info.acres || "",
  };
}

function mapScheduleHoverLookup(st, point, px, py) {
  clearTimeout(st._hoverTimer);
  if (!point || demo || !point.parcel_id || !point.county_slug || point.address) return;
  const key = parcelKey(point);
  st._hoverPos = { x: px, y: py };
  if (st._hoverCache.has(key)) {
    const cached = st._hoverCache.get(key);
    if (cached?.found && parcelKey(st.hovered) === key) {
      mapShowTooltip(st, mapApplyHoverMeta(point, cached), px, py);
    }
    return;
  }
  st._hoverTimer = setTimeout(async () => {
    try {
      const info = await request("map/hover?county=" + encodeURIComponent(point.county_slug) + "&account=" + encodeURIComponent(point.parcel_id));
      if (st._hoverCache.size >= 300) {
        const oldest = st._hoverCache.keys().next().value;
        st._hoverCache.delete(oldest);
      }
      st._hoverCache.set(key, info);
      if (mapState === st && parcelKey(st.hovered) === key && info?.found) {
        const pos = st._hoverPos || { x: px, y: py };
        mapShowTooltip(st, mapApplyHoverMeta(st.hovered, info), pos.x, pos.y);
      }
    } catch { /* hover enrichment is optional */ }
  }, 140);
}

async function mapFetchViewport(st) {
  if (!st || !st.canvas?.isConnected) return;
  st.viewportCtrl?.abort();
  const ctrl = new AbortController();
  st.viewportCtrl = ctrl;
  const bounds = mapViewBounds(st);
  const minLat = Math.max(MD_QUERY_BOUNDS.minLat, bounds.minLat);
  const maxLat = Math.min(MD_QUERY_BOUNDS.maxLat, bounds.maxLat);
  const minLon = Math.max(MD_QUERY_BOUNDS.minLon, bounds.minLon);
  const maxLon = Math.min(MD_QUERY_BOUNDS.maxLon, bounds.maxLon);
  if (minLat >= maxLat || minLon >= maxLon) {
    st.company = [];
    st.publicPoints = [];
    mapRequestDraw(st);
    return;
  }
  const params = new URLSearchParams({
    minLat: minLat.toFixed(5),
    maxLat: maxLat.toFixed(5),
    minLon: minLon.toFixed(5),
    maxLon: maxLon.toFixed(5),
    include_public: !st.map && st.zoom >= 12.2 ? "1" : "0",
    counties: [...st.counties].join(",") || "calvert",
  });
  if (st.status) params.set("status", st.status);
  if (st.category) params.set("category", st.category);
  const req = ++st.viewportReq;
  try {
    const res = await fetch(apiBase + "map/viewport?" + params, { signal: ctrl.signal });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Unable to load map.");
    if (mapState !== st || req !== st.viewportReq) return;
    st.company = mapPrepPoints(data.items);
    st.publicPoints = mapPrepPoints(data.public);
    mapRequestDraw(st);
  } catch (err) {
    if (err.name === "AbortError") return;
    if (mapState === st && req === st.viewportReq) toast(err.message);
  }
}

function mapScheduleViewport(st) {
  clearTimeout(st.fetchTimer);
  st.fetchTimer = setTimeout(() => mapFetchViewport(st), 120);
  mapScheduleGisLayers(st);
}

function mapRenderInspector(st, data) {
  const panel = $(".mapInspector", st.root);
  if (!panel) return;
  if (!data) {
    panel.innerHTML = `<div class="mapInspectorEmpty">
      <span class="tile">${icon("pin")}</span>
      <h3>Select a parcel</h3>
      <p>Click a parcel to inspect the county record, files, and nearby work.</p>
    </div>`;
    return;
  }
  const p = data.parcel;
  const s = data.summary || {};
  const cats = s.categories || {};
  const lotLine = [["Lot", p.parsed_lot || p.lot], ["Block", p.parsed_block || p.block], ["Section", p.parsed_section || p.section], ["Plat", p.parsed_plat || p.plat]]
    .filter(([, v]) => v).map(([k, v]) => k + " " + v).join(" · ");

  const catCards = [
    ["Documents", s.documents || 0],
    ["Projects", s.projects || 0],
    ["Boundary", cats["Boundary survey"] || 0],
    ["Site plans", cats["Site plan"] || 0],
    ["House loc.", cats["House location"] || 0],
    ["Permits", cats["Permit"] || 0],
    ["CAD", s.cad || 0],
  ];

  const reviewBox = s.review_reasons?.length
    ? `<div class="mapAlert"><strong>Needs review</strong><ul>${s.review_reasons.map(r => `<li>${esc(r)}</li>`).join("")}</ul></div>`
    : "";

  const pendingBox = data.pending_matches?.length
    ? `<div class="mapPending"><div><strong>${plural(data.pending_matches.length, "suggested match")}</strong>
        <small>Review evidence before assigning files to this parcel.</small></div>
        <a class="secondary" href="#review">Review ${icon("right")}</a></div>`
    : "";

  const propsHtml = (data.properties?.length
    ? data.properties.map(cp => `<a class="countyCompany" href="#property/${cp.id}"><span>
        <strong>${esc(cp.address || cp.parcel_id)}</strong>
        <small>${esc([cp.owner, cp.parcel_id].filter(Boolean).join(" · "))}</small></span>${icon("right")}</a>`).join("")
    : (data.demo ? `<p class="mapMuted">No company property record linked to this fictional parcel.</p>` : ""))
    + (!data.demo
        ? `<div class="buttons mapPropActions">
            <button type="button" class="primary" data-map-assign>${icon("plus")}Assign file…</button>
            ${data.properties?.length ? "" : `<button type="button" class="secondary" data-map-add>Add to properties</button>`}
          </div>`
        : "");

  const docsHtml = data.documents?.length
    ? `<div class="mapDocs">${data.documents.map(d => `<button type="button" class="mapDocRow" data-doc="${d.id}">
        <span class="mapDocBadge">${esc(d.format)}</span>
        <span class="mapDocText"><strong>${esc(d.title)}</strong>
          <small>${esc([d.category, d.project_number, d.revision && "Rev " + d.revision, d.doc_date && fmtDate(d.doc_date)].filter(Boolean).join(" · "))}</small></span>
        ${d.missing ? '<span class="missing">Missing</span>' : icon("right")}
      </button>`).join("")}</div>`
    : `<p class="mapMuted">No company documents on file for this parcel yet.</p>`;

  const neighborsHtml = data.neighbors?.length
    ? `<div class="mapNeighbors">${data.neighbors.map(n => `<button type="button" class="mapNeighbor" data-neighbor="${esc(n.parcel_id)}" data-county="${esc(n.county_slug)}">
        <i class="dot-${esc(n.status || "none")}"></i>
        <span><strong>${esc(n.address || "Parcel " + n.parcel_id)}</strong>
          <small>${esc([n.county, n.distance_label, n.lot && "Lot " + n.lot, n.documents ? plural(n.documents, "file") : "", n.has_boundary ? "Boundary survey" : "", n.cad ? "CAD" : ""].filter(Boolean).join(" · "))}</small></span>
        ${icon("right")}
      </button>`).join("")}</div>`
    : `<p class="mapMuted">No matching parcels within ${Math.round(data.radius_ft).toLocaleString()} ft.</p>`;

  const linkedProp = data.properties?.[0] || null;
  const taxMapVal = p.tax_map || linkedProp?.tax_map || st.selectedShape?.tax_map || "";
  const gridVal = p.grid || linkedProp?.grid || st.selectedShape?.grid || "";
  const parcelNoVal = p.parcel_no || linkedProp?.parcel_no || st.selectedShape?.parcel_no || "";

  const copyBtn = (val, label) => val
    ? `<button type="button" class="mapCopyBtn" data-copy="${esc(val)}" title="Copy ${label}" aria-label="Copy ${label}">${icon("copy")}</button>`
    : "";
  const coordsStr = `${mapFormatCoord(p.lat, "N", "S")}, ${mapFormatCoord(p.lon, "E", "W")}`;
  const mapGridParcel = [taxMapVal && `Map ${taxMapVal}`, gridVal && `Grid ${gridVal}`, parcelNoVal && `Parcel ${parcelNoVal}`].filter(Boolean).join(" · ");
  const platLiber = p.plat_liber || st.selectedShape?.plat_liber || "";
  const platFolio = p.plat_folio || st.selectedShape?.plat_folio || "";
  const platRef = (platLiber || platFolio) ? `Liber ${platLiber || "—"} / Folio ${platFolio || "—"}` : "";
  const deedClerk = p.deed_clerk || "";
  const deedLiber = p.deed_liber || st.selectedShape?.deed_liber || "";
  const deedFolio = p.deed_folio || st.selectedShape?.deed_folio || "";
  const deedRef = (deedLiber || deedFolio) ? [deedClerk, `${deedLiber || "—"} / ${deedFolio || "—"}`].filter(Boolean).join(" ") : "";
  const platsCid = p.plats_cid || ((st.countyMeta || []).find(c => c.slug === p.county_slug) || {}).plats_cid || "CA";
  const platsUrl = `https://plats.msa.maryland.gov/pages/plats.aspx?cid=${encodeURIComponent(platsCid)}`;

  const gisHitsBox = (() => {
    const h = data.gis_hits;
    if (!h) return "";
    const chips = [];
    for (const item of h.flood || []) {
      const cls = item.kind === "VE" || item.kind === "V" ? "gis-flood-high" : item.kind === "X" ? "gis-neutral" : "gis-flood";
      chips.push(`<span class="mapGisChip ${cls}">${esc(item.label)}</span>`);
    }
    for (const item of h.wetlands || []) chips.push(`<span class="mapGisChip gis-wetland">${esc(item.label)}</span>`);
    for (const item of h.easements || []) chips.push(`<span class="mapGisChip gis-easement">${esc(item.label)}</span>`);
    const body = chips.length
      ? `<div class="mapGisChips">${chips.join("")}</div>`
      : `<p class="mapMuted">No mapped flood, wetland, or easement features at parcel centroid.</p>`;
    return `<div class="mapSection"><h3>Local GIS check${h.saved_at ? ` · ${esc(h.saved_at)}` : ""}</h3>${body}</div>`;
  })();

  panel.innerHTML = `<div class="mapInspectorInner">
    <div class="mapInspectorTop">
      <span class="mapStatusPill"><i class="dot-${esc(data.status || "none")}"></i>${esc(data.status_label)}</span>
      <button type="button" class="icon" data-map-close aria-label="Close parcel details">${icon("x")}</button>
    </div>
    <h2>${esc(p.address || "Parcel " + p.parcel_id)}</h2>
    <p class="mapSub">${esc([p.city, p.state, p.zip].filter(Boolean).join(" "))}</p>
    <p class="mapMuted">GIS reference only. Check the recorded plat or survey for boundaries.</p>
    <p class="mapMuted" data-shape-status>Checking boundary coverage…</p>
    <div class="buttons">
      <button type="button" class="secondary" data-prior-map>${icon("folder")}Prior work near this lot</button>
      ${data.demo ? "" : `<a class="secondary" target="_blank" rel="noopener" href="${platsUrl}">${icon("open")}Look up on Plats.net</a>`}
    </div>
    ${reviewBox}
    ${pendingBox}
    ${gisHitsBox}
    <div class="mapMeta"><dl>
      <div><dt>Tax account</dt><dd><span>${esc(p.parcel_id)}</span>${copyBtn(p.parcel_id, "tax account")}</dd></div>
      ${p.account_key ? `<div><dt>Maryland account</dt><dd><span>${esc(p.account_key)}</span>${copyBtn(p.account_key, "Maryland account")}</dd></div>` : ""}
      <div><dt>Tax map</dt><dd><span data-meta-tax-map>${esc(taxMapVal || "—")}</span>${copyBtn(mapGridParcel || taxMapVal, "map, grid, and parcel")}</dd></div>
      <div><dt>Parcel</dt><dd><span data-meta-parcel-no>${esc(parcelNoVal || "—")}</span></dd></div>
      <div><dt>Grid</dt><dd><span data-meta-grid>${esc(gridVal || "—")}</span></dd></div>
      <div><dt>Plat ref</dt><dd><span data-meta-plat-ref>${esc(platRef || "—")}</span>${copyBtn(platRef, "plat liber/folio")}</dd></div>
      <div><dt>Deed ref</dt><dd><span data-meta-deed-ref>${esc(deedRef || "—")}</span>${copyBtn(deedRef, "deed liber/folio")}</dd></div>
      <div><dt>County</dt><dd>${esc(p.county || "Calvert")}</dd></div>
      <div><dt>Subdivision</dt><dd>${esc(p.subdivision_name || "—")}</dd></div>
      <div><dt>Plat details</dt><dd>${esc(lotLine || "—")}</dd></div>
      <div><dt>Land area</dt><dd>${esc(p.acres ? p.acres + " acres" : "—")}</dd></div>
      <div><dt>Coordinates</dt><dd><span>${esc(coordsStr)}</span>${copyBtn(`${Number(p.lat).toFixed(5)}, ${Number(p.lon).toFixed(5)}`, "coordinates")}</dd></div>
    </dl></div>
    ${p.legal ? `<p class="mapLegal">${esc(p.legal)}</p>` : ""}

    <div class="mapSection"><h3>Company property</h3>${propsHtml}</div>

    <div class="mapSection">
      <h3>Record summary</h3>
      <div class="mapMiniStats">${catCards.map(([k, v]) => `<div class="${v ? "has" : ""}"><b>${v}</b><small>${k}</small></div>`).join("")}</div>
    </div>

    <div class="mapSection"><h3>Documents (${data.documents?.length || 0})</h3>${docsHtml}</div>

    <div class="mapSection">
      <div class="mapNeighborHead">
        <h3>Neighbors (${data.neighbors_total || 0})</h3>
        <select data-radius aria-label="Neighbor search radius">
          ${[[250, "250 ft"], [500, "500 ft"], [1000, "1,000 ft"], [2640, "0.5 mi"], [5280, "1 mi"]]
            .map(([v, label]) => `<option value="${v}" ${Number(st.radiusFt) === v ? "selected" : ""}>${label}</option>`).join("")}
        </select>
      </div>
      <div class="mapNeighborFilters">
        <label><input type="checkbox" data-work-only ${st.workOnly ? "checked" : ""}>Company work only</label>
        <label><input type="checkbox" data-boundary-only ${st.neighborCategory === "Boundary survey" ? "checked" : ""}>Boundary surveys</label>
      </div>
      ${neighborsHtml}
    </div>
  </div>`;
  if (window.innerWidth <= 1020) panel.scrollIntoView({behavior: "smooth", block: "start"});
  if (st.onResize) requestAnimationFrame(st.onResize);

  $("[data-map-close]", panel).onclick = () => {
    ++st.selectionRequest;
    parcelLink(st, null);
    st.selected = null;
    st.selectedShape = null;
    mapRenderInspector(st, null);
    mapRequestDraw(st);
  };
  $$("[data-copy]", panel).forEach(btn => {
    btn.onclick = async () => {
      try {
        await navigator.clipboard.writeText(btn.dataset.copy);
        toast("Copied: " + btn.dataset.copy);
      } catch {
        toast("Unable to access clipboard.");
      }
    };
  });
  $("[data-prior-map]", panel).onclick = () => openPriorWork({
    county: p.county_slug || "calvert", account: p.parcel_id,
    counties: [...st.counties].join(","), radius_ft: st.radiusFt
  });
  $("[data-radius]", panel).onchange = e => {
    st.radiusFt = Number(e.target.value);
    mapSelectAccount(st, p.parcel_id, false, p.county_slug || "calvert");
  };
  $("[data-work-only]", panel).onchange = e => {
    st.workOnly = e.target.checked;
    mapSelectAccount(st, p.parcel_id, false, p.county_slug || "calvert");
  };
  $("[data-boundary-only]", panel).onchange = e => {
    st.neighborCategory = e.target.checked ? "Boundary survey" : "";
    mapSelectAccount(st, p.parcel_id, false, p.county_slug || "calvert");
  };
  $$("[data-neighbor]", panel).forEach(btn => {
    btn.onclick = () => mapSelectAccount(st, btn.dataset.neighbor, true, btn.dataset.county);
  });
  const assignBtn = $("[data-map-assign]", panel);
  if (assignBtn) {
    assignBtn.onclick = () => mapOpenAssignDialog(st, p, st.selectedShape);
  }
  const addBtn = $("[data-map-add]", panel);
  if (addBtn) {
    addBtn.onclick = () => {
      formDialog("Add to company properties",
        `<p>Save the address and available lot, block and section under tax account <b>${esc(p.parcel_id)}</b>.</p>` +
        `<div class="notice">${esc(p.address || "No street address")}<br>${esc(lotLine)}<br>${esc(p.legal)}</div>` +
        input("Confirmed subdivision (optional)", "subdivision", {}, "Enter a verified name", 200) +
        "<p>Public directory refreshes will leave these details unchanged.</p>",
        "Add property", async form => {
          const saved = await request("calvert/add", {
            account: p.parcel_id, county: p.county_slug || "calvert",
            refreshed: data.refreshed, subdivision: form.subdivision,
            tax_map: p.tax_map || st.selectedShape?.tax_map || "",
            grid: p.grid || st.selectedShape?.grid || "",
            parcel_no: p.parcel_no || st.selectedShape?.parcel_no || "",
          });
          location.hash = "#property/" + saved.id;
          toast("Property added");
        });
    };
  }
}

function mapOpenAssignDialog(st, p, shape) {
  const dlg = modal("Assign file to parcel",
    `<div class="detail">
      <p>Pick a file to link to <b>${esc(p.address || p.parcel_id)}</b> (${esc(p.county || "Calvert")} · ${esc(p.parcel_id)}). If this parcel isn’t in Properties yet, FileMapMD creates it automatically.</p>
      <div class="mapAssignBar">
        <input type="search" data-assign-q placeholder="Search filename, title, or project…" maxlength="160">
        <label><input type="checkbox" data-assign-all>Show assigned</label>
      </div>
      <div data-assign-list class="mapDocs"><p class="mapMuted">Loading files…</p></div>
    </div>`);
  const qInput = $("[data-assign-q]", dlg);
  const allCb = $("[data-assign-all]", dlg);
  const list = $("[data-assign-list]", dlg);
  let timer, seq = 0;
  async function load() {
    const cur = ++seq;
    const params = new URLSearchParams({ limit: "20" });
    if (qInput.value.trim()) params.set("q", qInput.value.trim());
    if (!allCb.checked) params.set("property_id", "none");
    try {
      const res = await request("documents?" + params);
      if (cur !== seq || !dlg.open) return;
      if (!res.items?.length) {
        list.innerHTML = `<p class="mapMuted">${allCb.checked ? "No matching files found." : "No unassigned files found. Check “Show assigned” to reassign one."}</p>`;
        return;
      }
      list.innerHTML = res.items.map(d => `<button type="button" class="mapDocRow" data-pick-doc="${d.id}">
        <span class="mapDocBadge">${esc(d.format)}</span>
        <span class="mapDocText"><strong>${esc(d.title)}</strong>
          <small>${esc([d.category, d.project_number, d.filename, d.property_id ? "Assigned" : "Unassigned"].filter(Boolean).join(" · "))}</small></span>
        ${icon("plus")}
      </button>`).join("");
      $$("[data-pick-doc]", list).forEach(btn => {
        btn.onclick = async () => {
          btn.disabled = true;
          try {
            await request(`documents/${btn.dataset.pickDoc}/assign-parcel`, {
              county: p.county_slug || "calvert",
              account: p.parcel_id,
              previous_property: res.items.find(d => String(d.id) === btn.dataset.pickDoc)?.property_id || null,
              tax_map: p.tax_map || shape?.tax_map || "",
              grid: p.grid || shape?.grid || "",
              parcel_no: p.parcel_no || shape?.parcel_no || "",
            });
            dlg.close();
            toast("File assigned to " + (p.address || p.parcel_id));
            mapFetchViewport(st);
            mapRefreshSummary(st);
            mapSelectAccount(st, p.parcel_id, false, p.county_slug || "calvert");
          } catch (err) {
            btn.disabled = false;
            toast(err.message);
          }
        };
      });
    } catch (err) {
      if (cur === seq && dlg.open) list.innerHTML = `<p class="error">${esc(err.message)}</p>`;
    }
  }
  qInput.oninput = () => { clearTimeout(timer); timer = setTimeout(load, 160); };
  allCb.onchange = load;
  load();
  qInput.focus();
}

async function mapLoadSelectedShape(st, account, county = "calvert") {
  const selection = st.selectionRequest;
  const offline = offlineFlag(st);
  let message;
  try {
    const res = await request("map/parcel-shape?account=" + encodeURIComponent(account) + "&county=" + encodeURIComponent(county) + "&offline=" + offline);
    if (mapState !== st || selection !== st.selectionRequest || offline !== offlineFlag(st)) return;
    st.selectedShape = res.shape
      ? (st.map ? mapPrepParcelGl([res.shape])[0] : mapPreprojectGis([res.shape], true)[0])
      : null;
    message = res.shape
      ? (res.shape.source === "local"
          ? `Local boundary${res.shape.saved_at ? " · saved " + res.shape.saved_at : ""}`
          : (cacheOnly(st) ? "Cached boundary · may be out of date" : "Boundary available"))
      : "No boundary returned for this parcel.";
    mapRequestDraw(st);
  } catch {
    message = cacheOnly(st) ? "Boundary unavailable in local cache." : "Boundary request failed.";
  }
  if (mapState !== st || selection !== st.selectionRequest || offline !== offlineFlag(st)) return;
  const hint = $("[data-shape-status]", st.root);
  if (hint) hint.textContent = message;
  if (st.selectedShape && st.selected) {
    const p = st.selected.parcel;
    const lp = st.selected.properties?.[0] || null;
    for (const [sel, key] of [["[data-meta-tax-map]", "tax_map"], ["[data-meta-grid]", "grid"], ["[data-meta-parcel-no]", "parcel_no"]]) {
      const val = p[key] || lp?.[key] || st.selectedShape[key];
      const cell = $(sel, st.root);
      if (cell && val) cell.textContent = val;
    }
    const pLib = p.plat_liber || st.selectedShape.plat_liber || "";
    const pFol = p.plat_folio || st.selectedShape.plat_folio || "";
    const pCell = $("[data-meta-plat-ref]", st.root);
    if (pCell && (pLib || pFol)) pCell.textContent = `Liber ${pLib || "—"} / Folio ${pFol || "—"}`;
    const dLib = p.deed_liber || st.selectedShape.deed_liber || "";
    const dFol = p.deed_folio || st.selectedShape.deed_folio || "";
    const dCell = $("[data-meta-deed-ref]", st.root);
    if (dCell && (dLib || dFol)) dCell.textContent = [p.deed_clerk || "", `${dLib || "—"} / ${dFol || "—"}`].filter(Boolean).join(" ");
  }
}

async function mapSelectAccount(st, account, panTo = true, county = "") {
  if (!st || !account) return;
  const params = new URLSearchParams({
    account,
    radius_ft: String(st.radiusFt),
    work_only: st.workOnly ? "1" : "0",
    counties: [...st.counties].join(",") || "calvert",
  });
  if (county) params.set("county", county);
  if (st.neighborCategory) params.set("category", st.neighborCategory);
  try {
    const sequence = ++st.selectionRequest;
    const data = await request("map/parcel?" + params);
    if (mapState !== st || st.selectionRequest !== sequence) return;
    parcelLink(st, data.parcel);
    st.selected = data;
    st.selectedShape = null;
    if (panTo) {
      st.centerLat = data.parcel.lat;
      st.centerLon = data.parcel.lon;
      if (st.zoom < 15.8) st.zoom = 16.4;
      mapClampCenter(st);
      if (st.map) {
        st.map.easeTo({ center: [st.centerLon, st.centerLat], zoom: st.zoom, duration: 420 });
      }
      mapScheduleViewport(st);
    }
    mapRenderInspector(st, data);
    mapRequestDraw(st);
    mapLoadSelectedShape(st, data.parcel.parcel_id, data.parcel.county_slug || county || "calvert");
  } catch (err) {
    toast(err.message);
  }
}

async function mapClickAt(st, px, py) {
  const hit = mapFindHit(st, px, py);
  if (hit) {
    return mapSelectAccount(st, hit.parcel_id, false, hit.county_slug || "");
  }
  const [lon, lat] = mapUnproject(st, px, py);
  const polyId = mapFindPolygonAt(st, lon, lat);
  if (polyId) {
    return mapSelectAccount(st, polyId.id, false, polyId.county);
  }
  const maxFt = Math.max(120, Math.min(4000, Math.round(14 / mapPxPerFoot(st))));
  const params = new URLSearchParams({
    lat: lat.toFixed(6), lon: lon.toFixed(6), max_ft: String(maxFt),
    radius_ft: String(st.radiusFt), work_only: st.workOnly ? "1" : "0",
    counties: [...st.counties].join(",") || "calvert",
  });
  if (st.neighborCategory) params.set("category", st.neighborCategory);
  try {
    const sequence = ++st.selectionRequest;
    const data = await request("map/parcel?" + params);
    if (mapState !== st || st.selectionRequest !== sequence) return;
    parcelLink(st, data.parcel);
    st.selected = data;
    st.selectedShape = null;
    mapRenderInspector(st, data);
    mapRequestDraw(st);
    mapLoadSelectedShape(st, data.parcel.parcel_id, data.parcel.county_slug || "calvert");
  } catch {
    // Clicked empty water/open space; ignore silently.
  }
}

function mapBindCanvas(st) {
  const canvas = st.canvas;
  let dragging = false, moved = false, startX = 0, startY = 0, startWX = 0, startWY = 0;

  canvas.addEventListener("pointerdown", e => {
    if (e.button !== 0) return;
    dragging = true;
    moved = false;
    startX = e.clientX;
    startY = e.clientY;
    startWX = lonToWorldX(st.centerLon, st.zoom);
    startWY = latToWorldY(st.centerLat, st.zoom);
    canvas.setPointerCapture(e.pointerId);
    canvas.classList.add("grabbing");
  });
  canvas.addEventListener("pointermove", e => {
    const rect = canvas.getBoundingClientRect();
    const px = e.clientX - rect.left, py = e.clientY - rect.top;
    if (dragging) {
      const dx = e.clientX - startX, dy = e.clientY - startY;
      if (Math.abs(dx) > 3 || Math.abs(dy) > 3) moved = true;
      st.centerLon = worldXToLon(startWX - dx, st.zoom);
      st.centerLat = worldYToLat(startWY - dy, st.zoom);
      mapClampCenter(st);
      mapShowTooltip(st, null);
      mapRequestDraw(st);
      return;
    }
    const hit = mapHoverTarget(st, px, py);
    if (parcelKey(hit) !== parcelKey(st.hovered)) {
      st.hovered = hit;
      canvas.style.cursor = hit ? "pointer" : "grab";
      mapRequestDraw(st);
    }
    mapShowTooltip(st, hit, px, py);
    mapScheduleHoverLookup(st, hit, px, py);
  });
  canvas.addEventListener("pointerup", e => {
    if (!dragging) return;
    dragging = false;
    canvas.classList.remove("grabbing");
    if (moved) {
      mapScheduleViewport(st);
    } else {
      const rect = canvas.getBoundingClientRect();
      mapClickAt(st, e.clientX - rect.left, e.clientY - rect.top);
    }
  });
  canvas.addEventListener("pointerleave", () => {
    clearTimeout(st._hoverTimer);
    st.hovered = null;
    mapShowTooltip(st, null);
    mapRequestDraw(st);
  });
  canvas.addEventListener("wheel", e => {
    e.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const px = e.clientX - rect.left, py = e.clientY - rect.top;
    const [lonBefore, latBefore] = mapUnproject(st, px, py);
    const delta = e.deltaY < 0 ? 0.55 : -0.55;
    const nextZoom = Math.max(st.minZoom, Math.min(st.maxZoom, st.zoom + delta));
    if (nextZoom === st.zoom) return;
    st.zoom = nextZoom;
    const [lonAfter, latAfter] = mapUnproject(st, px, py);
    st.centerLon += lonBefore - lonAfter;
    st.centerLat += latBefore - latAfter;
    mapClampCenter(st);
    mapSyncZoomButtons(st);
    mapRequestDraw(st);
    mapScheduleViewport(st);
  }, { passive: false });
  canvas.addEventListener("dblclick", e => {
    const rect = canvas.getBoundingClientRect();
    const [lon, lat] = mapUnproject(st, e.clientX - rect.left, e.clientY - rect.top);
    st.centerLon = lon;
    st.centerLat = lat;
    st.zoom = Math.min(st.maxZoom, st.zoom + 1.2);
    mapClampCenter(st);
    mapSyncZoomButtons(st);
    mapRequestDraw(st);
    mapScheduleViewport(st);
  });
}

async function mapPage(container, initialAccount = "", initialCounty = "") {
  mapDestroy();
  const current = requestId;
  container.innerHTML = `<div class="mapLoading" role="status"><span class="spinner" aria-hidden="true"></span><p>Loading parcel map…</p></div>`;
  let summary;
  try {
    const available = (await request("counties")).items.filter(c => c.downloaded);
    const saved = (mapPref("filemapmd_map_counties", "calvert") || "calvert").split(",");
    const enabled = demo ? ["calvert"] : available.filter(c => saved.includes(c.slug)).map(c => c.slug);
    if (!enabled.length) enabled.push(available[0]?.slug || "calvert");
    if (initialCounty && !enabled.includes(initialCounty) && available.some(c => c.slug === initialCounty)) enabled.push(initialCounty);
    summary = await request("map/summary?counties=" + encodeURIComponent(enabled.join(",")));
  } catch (err) {
    if (current === requestId) renderError(err);
    return;
  }
  if (current !== requestId || !container.isConnected) return;
  const useLibre = await mapLoadLibre();
  if (current !== requestId || !container.isConnected) return;
  if (!summary.available) {
    container.innerHTML = `<div class="empty"><span class="tile">${icon("map")}</span>
      <h2>Download a Maryland county first</h2>
      <p>Pick any of the 24 Maryland jurisdictions. FileMapMD stores public tax accounts and lot lines locally so the map can work offline.</p>
      <div class="buttons">
        ${summary.offline ? '<button type="button" id="emptyMapCache" class="primary">Offline &amp; cache</button>' : '<a class="primary" href="#county/calvert">Choose a county to download</a>'}
        <a class="secondary" href="/demo/#map">Explore sample map ${icon("right")}</a>
      </div></div>`;
    if (summary.offline) $("#emptyMapCache", container).onclick = () => mapOpenCacheDialog(null);
    return;
  }

  const initialCounties = new Set(summary.counties);
  const savedLayer = mapPref("filemapmd_map_layer", "plain");
  const initialLayer = summary.offline && savedLayer === "road" ? "plain" : ["plain", "road", "satellite"].includes(savedLayer) ? savedLayer : "road";
  const initialLabels = mapPref("filemapmd_map_labels", "1") !== "0";
  const initialLots = mapPref("filemapmd_map_lots", "1") !== "0";
  const catOptions = [
    ["", "All document types"],
    ["Boundary survey", "Boundary surveys"],
    ["Site plan", "Site plans"],
    ["House location", "House locations"],
    ["Permit", "Permits"],
    ["CAD", "CAD drawings"],
    ["Grading plan", "Grading plans"],
    ["Utility plan", "Utility plans"],
    ["Stormwater", "Stormwater"],
    ["As-built", "As-builts"],
  ];

  const legendButtons = ["previous", "active", "pending", "review", "none"].map(key => {
    const count = summary.counts[key] || 0;
    return `<button type="button" class="mapLegendItem" data-status="${key}" aria-pressed="false">
      <i class="dot-${key}"></i><span>${MAP_LABELS[key]}</span><b>${count.toLocaleString()}</b>
    </button>`;
  }).join("");

  container.innerHTML = `<div class="mapShell">
    <div class="mapToolbar">
      <div class="mapSearchWrap">
        <div class="mapSearch">${icon("search")}
          <input type="search" id="mapQuery" placeholder="Find address, tax account, lot, or subdivision on map…" autocomplete="off" maxlength="160">
        </div>
        <div class="mapSearchDrop" hidden></div>
      </div>
      <select id="mapCategory" aria-label="Filter parcels by document type">
        ${catOptions.map(([v, label]) => `<option value="${v}">${label}</option>`).join("")}
      </select>
      ${demo ? "" : `<button type="button" class="secondary mapCacheBtn" data-map-cache>Offline</button>`}
    </div>
    <div class="mapLegend" role="group" aria-label="Filter parcels by status">
      ${legendButtons}
      <span class="mapTotal">${summary.total.toLocaleString()} parcels</span>
    </div>
    <div class="mapWorkspace">
      <div class="mapStage">
        ${useLibre
          ? `<div class="mapCanvas mapLibreHost" aria-label="Interactive Maryland parcel map"></div>
        <div class="mapCompass" aria-hidden="true"><i></i><b>N</b></div>
        <div class="mapScale"><span></span><small></small></div>`
          : `<canvas class="mapCanvas" aria-label="Interactive Maryland parcel map"></canvas>`}
        <div class="mapLayers" role="group" aria-label="Map background">
          <div class="mapLayerSwitch">
            ${[["plain", "Plain"], ["road", "Road"], ["satellite", "Satellite"]]
              .map(([k, label]) => `<button type="button" data-basemap="${k}" aria-pressed="${initialLayer === k}">${label}</button>`).join("")}
          </div>
          <label class="mapLabelsToggle" ${initialLayer === "satellite" ? "" : "hidden"}>
            <input type="checkbox" data-map-labels ${initialLabels ? "checked" : ""}>Labels
          </label>
          <label class="mapLabelsToggle" title="Show parcel boundary lot lines when zoomed in">
            <input type="checkbox" data-map-lots ${initialLots ? "checked" : ""}>
            <i class="mapLotSwatch" aria-hidden="true"></i>Lots
          </label>
          <div class="mapMenuWrap">
            <button type="button" class="mapMenuBtn" data-layers-btn aria-expanded="false">Layers &amp; Counties</button>
            <div class="mapMenu" hidden data-layers-menu>
              <h4>Public GIS overlays</h4>
              ${MAP_OVERLAY_META.map(([k, label]) => `
                <div class="mapMenuRow">
                  <label><input type="checkbox" data-overlay="${k}" ${demo ? "disabled" : ""}>${label}</label>
                </div>`).join("")}
              ${demo ? `<small>Live GIS overlays disabled in sample library.</small>` : ""}
              <hr class="mapMenuSep">
              <h4>Maryland counties</h4>
              <p class="mapCountyHint">Download any of the 24 jurisdictions. Downloaded counties stay on this computer.</p>
              <input type="search" class="mapCountyFilter" data-county-filter placeholder="Find a county" maxlength="40" aria-label="Find a Maryland county">
              <div class="mapCountyList" data-county-list></div>
            </div>
          </div>
        </div>
        <div class="mapTip" hidden></div>
        <div class="mapGisLegend" hidden></div>
        <div class="mapAttribution" hidden></div>
        <div class="mapZoomControls">
          <button type="button" class="icon" data-zoom="in" title="Zoom in" aria-label="Zoom in">${icon("plus")}</button>
          <button type="button" class="icon" data-zoom="out" title="Zoom out" aria-label="Zoom out"><svg width="18" height="18" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2" fill="none"><path d="M5 12h14"/></svg></button>
          <button type="button" class="icon" data-zoom="fit" title="Fit county" aria-label="Fit county">${icon("map")}</button>
        </div>
      </div>
      <aside class="mapInspector" aria-label="Selected parcel details"></aside>
    </div>
  </div>`;

  const stage = $(".mapStage", container);
  const st = {
    root: container,
    canvas: $(".mapCanvas", container),
    stage,
    bounds: summary.bounds,
    bg: null,
    company: [],
    publicPoints: [],
    selected: null,
    selectedShape: null,
    hovered: null,
    status: "",
    category: "",
    radiusFt: 1000,
    workOnly: false,
    neighborCategory: "",
    basemap: initialLayer,
    showLabels: initialLabels,
    showLots: initialLots,
    overlays: new Set(),
    gisLayers: new Map(),
    gisCtrls: new Map(),
    gisTimer: null,
    gisVersion: 0,
    counties: initialCounties,
    countyBg: new Map(),
    bgLayer: null,
    bgVersion: 0,
    bgCtrls: new Map(),
    viewportCtrl: null,
    _lastStatusKey: "",
    countyMeta: summary.available_counties || [],
    tiles: new Map(),
    overlayTiles: new Map(),
    failedTiles: new Map(),
    parcelTiles: new Map(),
    failedParcels: new Map(),
    cacheTimer: null,
    countyTimer: null,
    _hoverCache: new Map(),
    _hoverTimer: null,
    _hoverPos: null,
    _warmTimer: null,
    _mvtWarm: null,
    _mvtPrefetch: new Set(),
    _mvtPrefetchQueue: [],
    _mvtPrefetchInflight: 0,
    raf: 0,
    width: Math.max(300, stage.clientWidth),
    height: Math.max(360, stage.clientHeight),
    centerLat: 38.54,
    centerLon: -76.54,
    zoom: 10.5,
    minZoom: 8.5,
    maxZoom: 19.0,
    fetchTimer: null,
    searchTimer: null,
    viewportReq: 0, selectionRequest: 0, offline: summary.offline,
    onResize: null,
  };
  mapState = st;
  mapFitBounds(st, summary.bounds, 0.06);
  st.minZoom = useLibre ? mapLibreMinZoomForBounds(st) : Math.max(8.0, Math.min(st.zoom - 1.2, 9.5));

  st.onResize = () => {
    if (!stage.isConnected) return;
    st.width = Math.max(300, stage.clientWidth);
    st.height = Math.max(360, stage.clientHeight);
    if (st.map) {
      st.map.resize();
      mapLibreApplyMinZoom(st);
    }
    mapRequestDraw(st);
  };
  window.addEventListener("resize", st.onResize);
  if (typeof requestAnimationFrame === "function") requestAnimationFrame(st.onResize);
  else st.onResize();

  mapUpdateStatus(st);
  mapRenderInspector(st, null);
  if (useLibre) {
    try {
      mapLibreInit(st);
    } catch {
      mapEnsureCanvasFallback(st);
    }
  }
  if (!st.map) {
    mapEnsureCanvasFallback(st);
    mapBindCanvas(st);
    mapDraw(st);
  }

  // Basemap switcher (Plain / Road / Satellite + Labels)
  const labelsWrap = $(".mapLabelsToggle", container);
  $$("[data-basemap]", container).forEach(btn => {
    btn.onclick = () => {
      const next = btn.dataset.basemap;
      if (st.offline && next === "road") return toast("Road tiles require online mode.");
      if (st.failedParcels.size) st.parcelVersion = (st.parcelVersion || 0) + 1;
      st.failedParcels.clear();
      st.failedTiles.clear();
      st.basemap = next;
      if (st.selected && !st.selectedShape) {
        const p = st.selected.parcel;
        mapLoadSelectedShape(st, p.parcel_id, p.county_slug || "calvert");
      }
      mapSetPref("filemapmd_map_layer", next);
      $$("[data-basemap]", container).forEach(b =>
        b.setAttribute("aria-pressed", String(b.dataset.basemap === next)));
      labelsWrap.hidden = next !== "satellite";
      mapUpdateStatus(st);
      if (st.map) mapLibreApplyBasemap(st);
      mapRequestDraw(st);
    };
  });
  $("[data-map-labels]", container).onchange = e => {
    st.showLabels = e.target.checked;
    mapSetPref("filemapmd_map_labels", st.showLabels ? "1" : "0");
    if (st.map) mapLibreApplyBasemap(st);
    mapRequestDraw(st);
  };
  $("[data-map-lots]", container).onchange = e => {
    st.showLots = e.target.checked;
    mapSetPref("filemapmd_map_lots", st.showLots ? "1" : "0");
    mapUpdateStatus(st);
    mapRequestDraw(st);
  };
  const layersBtn = $("[data-layers-btn]", container);
  const layersMenu = $("[data-layers-menu]", container);
  layersBtn.onclick = e => {
    e.stopPropagation();
    const open = layersMenu.hidden;
    layersMenu.hidden = !open;
    layersBtn.setAttribute("aria-expanded", String(open));
    if (open) mapRenderCountyList(st, $("[data-county-list]", layersMenu));
    else clearTimeout(st.countyTimer);
  };
  $$("[data-overlay]", layersMenu).forEach(cb => {
    cb.onchange = () => {
      const layer = cb.dataset.overlay;
      if (cb.checked) {
        st.overlays.add(layer);
        if (LOCAL_GIS_LAYERS.has(layer)) mapFetchGisLayer(st, layer);
      } else {
        st.overlays.delete(layer);
        st.gisCtrls.get(layer)?.abort();
      }
      mapUpdateStatus(st);
      if (st.map) mapLibreApplyOverlays(st);
      mapRequestDraw(st);
    };
  });
  const cacheBtn = $("[data-map-cache]", container);
  if (cacheBtn) cacheBtn.onclick = () => mapOpenCacheDialog(st);

  // Legend filter buttons
  $$(".mapLegendItem", container).forEach(btn => {
    btn.onclick = () => {
      const key = btn.dataset.status;
      st.status = st.status === key ? "" : key;
      $$(".mapLegendItem", container).forEach(b =>
        b.setAttribute("aria-pressed", String(b.dataset.status === st.status)));
      mapFetchViewport(st);
    };
  });

  $("#mapCategory", container).onchange = e => {
    st.category = e.target.value;
    mapFetchViewport(st);
    mapRefreshSummary(st);
  };

  $$("[data-zoom]", container).forEach(btn => {
    btn.onclick = () => {
      const mode = btn.dataset.zoom;
      if (st.map) {
        if (mode === "in") st.map.zoomTo(Math.min(st.maxZoom, st.map.getZoom() + 0.9));
        else if (mode === "out") st.map.zoomTo(Math.max(st.minZoom, st.map.getZoom() - 0.9));
        else mapFitBounds(st, st.bounds, 0.06);
        mapReadCamera(st);
      } else {
        if (mode === "in") st.zoom = Math.min(st.maxZoom, st.zoom + 0.9);
        else if (mode === "out") st.zoom = Math.max(st.minZoom, st.zoom - 0.9);
        else mapFitBounds(st, st.bounds, 0.06);
        mapClampCenter(st);
      }
      mapSyncZoomButtons(st);
      mapRequestDraw(st);
      mapScheduleViewport(st);
    };
  });

  // Search box autocomplete / jump to parcel
  const qInput = $("#mapQuery", container);
  const drop = $(".mapSearchDrop", container);
  qInput.oninput = () => {
    clearTimeout(st.searchTimer);
    drop.hidden = true;
    const val = qInput.value.trim();
    if (val.length < 2) {
      drop.hidden = true;
      return;
    }
    st.searchTimer = setTimeout(async () => {
      try {
        const res = await request("map/viewport?q=" + encodeURIComponent(val) + "&counties=" + encodeURIComponent([...st.counties].join(",")));
        if (mapState !== st || qInput.value.trim() !== val) return;
        const hits = [...res.items, ...res.public].slice(0, 12);
        if (!hits.length) {
          drop.innerHTML = `<div class="mapDropEmpty">No matching parcels found.</div>`;
        } else {
          drop.innerHTML = hits.map(p => `<button type="button" data-jump="${esc(p.parcel_id)}" data-county="${esc(p.county_slug)}">
            <i class="dot-${esc(p.status || "none")}"></i>
            <span><strong>${esc(p.address || "Parcel " + p.parcel_id)}</strong>
            <small>${esc([p.county, p.parcel_id, p.city, p.lot && "Lot " + p.lot, p.documents ? plural(p.documents, "file") : ""].filter(Boolean).join(" · "))}</small></span>
          </button>`).join("");
          $$("[data-jump]", drop).forEach(btn => {
            btn.onclick = () => {
              drop.hidden = true;
              mapSelectAccount(st, btn.dataset.jump, true, btn.dataset.county);
            };
          });
        }
        drop.hidden = false;
      } catch (err) {
        toast(err.message);
      }
    }, 180);
  };
  qInput.onkeydown = e => {
    const items = !drop.hidden ? $$("[data-jump]", drop) : [];
    if (!items.length) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      let idx = items.findIndex(el => el.classList.contains("active"));
      items.forEach(el => el.classList.remove("active"));
      idx = e.key === "ArrowDown" ? (idx + 1) % items.length : (idx <= 0 ? items.length - 1 : idx - 1);
      items[idx].classList.add("active");
      items[idx].scrollIntoView({ block: "nearest" });
    } else if (e.key === "Enter") {
      const target = items.find(el => el.classList.contains("active")) || items[0];
      e.preventDefault();
      drop.hidden = true;
      mapSelectAccount(st, target.dataset.jump, true, target.dataset.county);
    }
  };
  qInput.onblur = () => setTimeout(() => { if (drop) drop.hidden = true; }, 180);

  // Load binary background coordinates for enabled counties in parallel.
  await Promise.all([...st.counties].map(slug => mapLoadCountyBg(st, slug)));

  await mapFetchViewport(st);
  if (initialAccount && mapState === st) {
    await mapSelectAccount(st, initialAccount, true, initialCounty);
  }
}

async function mapLoadCountyBg(st, slug, force = false) {
  const meta = (st.countyMeta || []).find(c => c.slug === slug);
  const stamp = meta?.refreshed || "";
  const cacheKey = `${apiBase}:${slug}:${stamp}`;
  if (!force && st.countyBg.has(slug)) return;
  if (!force && mapBgCache.has(cacheKey)) {
    st.countyBg.set(slug, mapBgCache.get(cacheKey));
    st.bgVersion = (st.bgVersion || 0) + 1;
    mapRequestDraw(st);
    return;
  }
  st.bgCtrls?.get(slug)?.abort();
  const ctrl = new AbortController();
  st.bgCtrls?.set(slug, ctrl);
  try {
    const qs = `county=${encodeURIComponent(slug)}${stamp ? "&v=" + encodeURIComponent(stamp) : ""}`;
    const res = await fetch(`${apiBase}map/background?${qs}`, { signal: ctrl.signal });
    if (res.ok && mapState === st) {
      const buf = await res.arrayBuffer();
      if (buf.byteLength && mapState === st) {
        const projected = mapPreprojectBg(buf);
        for (const k of [...mapBgCache.keys()]) {
          if (k.startsWith(`${apiBase}:${slug}:`)) mapBgCache.delete(k);
        }
        mapBgCache.set(cacheKey, projected);
        st.countyBg.set(slug, projected);
        st.bgVersion = (st.bgVersion || 0) + 1;
        mapRequestDraw(st);
      }
    }
  } catch (err) {
    if (err.name !== "AbortError") { /* non-fatal */ }
  } finally {
    if (st.bgCtrls?.get(slug) === ctrl) st.bgCtrls.delete(slug);
  }
}

async function mapRefreshSummary(st) {
  try {
    const qs = new URLSearchParams({ counties: [...st.counties].join(",") || "calvert" });
    if (st.category) qs.set("category", st.category);
    const s = await request("map/summary?" + qs);
    if (mapState === st) {
      if (s.counties.join(",") !== [...st.counties].join(",")) return;
      st.bounds = s.bounds;
      for (const button of $$("[data-status]", st.root))
        $("b", button).textContent = (s.counts[button.dataset.status] || 0).toLocaleString();
      const totalEl = $(".mapTotal", st.root);
      if (totalEl) {
        totalEl.textContent = st.category
          ? `${st.category} · ${s.total.toLocaleString()} total parcels`
          : `${s.total.toLocaleString()} parcels · Recent = issue within ${s.active_days} days`;
      }
    }
  } catch { /* non-fatal */ }
}

function mapDrawCountyList(st, host) {
  if (!host || !host.isConnected || mapState !== st) return;
  const items = st.countyMeta || [];
  const downloadedCount = items.filter(c => c.downloaded).length;
  const filter = (host.dataset.filter || "").trim().toLowerCase();
  const matches = items.filter(c => !filter || `${c.short} ${c.name} ${c.slug}`.toLowerCase().includes(filter));
  const dlItems = matches.filter(c => c.downloaded || demo);
  const availItems = matches.filter(c => !c.downloaded && !demo);
  const renderRow = c => {
    const checked = st.counties.has(c.slug);
    const pct = c.running && c.expected ? Math.min(100, Math.round((c.loaded / c.expected) * 100)) : 0;
    const stageLabel = c.stage === "polygons" ? "Lot lines " : c.stage === "gis" ? "GIS overlays " : "";
    const badges = [c.polygons_total ? "Lots" : "", c.gis_total ? "GIS" : ""].filter(Boolean).join("+");
    const savedTag = badges ? `${badges} saved · ` : "";
    const warm = st._mvtWarm;
    const isWarming = !!(warm?.running && warm.county === c.slug);
    const warmBtn = !demo && !st.offline && c.polygons_total
      ? (isWarming
          ? `<small>Warming ${warm.done}/${warm.total}</small>`
          : `<button type="button" class="text" data-warm-mvt="${c.slug}" title="Pre-generate z=13–14 vector lot tiles">Warm</button>`)
      : "";
    const right = c.running
      ? `<small>${c.queued ? "Queued…" : `${stageLabel}${(c.loaded || 0).toLocaleString()} / ${(c.expected || 0).toLocaleString() || "…"}${c.expected ? " (" + pct + "%)" : ""}`}</small><button type="button" class="text" data-cancel-county="${c.slug}">Cancel</button>`
      : c.downloaded
        ? `<small>${c.total.toLocaleString()} · ${savedTag}${esc((c.refreshed||"").slice(0,10))}</small>${demo || st.offline ? "" : `${warmBtn}<button type="button" class="text" data-dl-lots="${c.slug}" title="${c.polygons_total ? "Update lot boundaries" : "Download lot boundaries"}">${c.polygons_total ? "Lots" : "Download lots"}</button><button type="button" class="text" data-dl-gis="${c.slug}" title="${c.gis_total ? "Update flood, wetlands, and easements" : "Download flood, wetlands, and easements"}">${c.gis_total ? "GIS" : "Download GIS"}</button><button type="button" class="text" data-dl-county="${c.slug}">Refresh</button>`}`
        : (demo || st.offline ? `<small>Not downloaded</small>` : `<button type="button" class="text" data-dl-county="${c.slug}">${c.error ? "Retry" : "Download"}</button>`);
    return `<div class="mapMenuRow">
      <label><input type="checkbox" data-county-toggle="${c.slug}" ${checked ? "checked" : ""} ${!c.downloaded && !demo ? "disabled" : ""}>${esc(c.short)}${c.downloaded ? ' <i class="mapCountyDot" title="Downloaded locally"></i>' : ""}</label>
      <span class="mapCountyRight">${right}</span>
    </div>${c.error && !c.running ? `<small class="mapCountyErr">${esc(c.error)}</small>` : ""}`;
  };
  let html = `<small class="mapCountySaved">${downloadedCount} of ${items.length} downloaded locally</small>`;
  if (dlItems.length) {
    if (availItems.length) html += `<div class="mapCountyGroupHead">Downloaded</div>`;
    html += dlItems.map(renderRow).join("");
  }
  if (availItems.length) {
    if (dlItems.length) html += `<div class="mapCountyGroupHead">Available</div>`;
    html += availItems.map(renderRow).join("");
  }
  if (!matches.length) html += `<small class="mapCountyHint">No matching jurisdictions.</small>`;
  host.innerHTML = html;
  const filterBox = host.parentElement?.querySelector("[data-county-filter]");
  if (filterBox && !filterBox.dataset.bound) {
    filterBox.dataset.bound = "1";
    filterBox.oninput = () => {
      host.dataset.filter = filterBox.value;
      mapDrawCountyList(st, host);
    };
  }
  $$("[data-county-toggle]", host).forEach(cb => {
    cb.onchange = async () => {
      const slug = cb.dataset.countyToggle;
      if (!cb.checked && st.counties.size === 1) {
        cb.checked = true;
        toast("Keep at least one county selected.");
        return;
      }
      clearTimeout(st.searchTimer);
      $("#mapQuery", st.root).value = "";
      $(".mapSearchDrop", st.root).hidden = true;
      ++st.selectionRequest;
      const row = cb.closest(".mapMenuRow");
      const badge = row?.querySelector("small");
      const prevText = badge ? badge.textContent : "";
      if (cb.checked) {
        cb.disabled = true;
        if (badge) badge.textContent = "Loading…";
        try {
          st.counties.add(slug);
          st.parcelVersion = (st.parcelVersion || 0) + 1;
          await mapLoadCountyBg(st, slug);
        } finally {
          cb.disabled = false;
          if (badge) badge.textContent = prevText;
        }
      } else {
        st.counties.delete(slug);
        st.parcelVersion = (st.parcelVersion || 0) + 1;
        st.countyBg.delete(slug);
        st.bgCtrls?.get(slug)?.abort();
        if (st.selected?.parcel.county_slug === slug) $("[data-map-close]", st.root)?.click();
      }
      mapSetPref("filemapmd_map_counties", [...st.counties].join(","));
      mapRequestDraw(st);
      mapFetchViewport(st);
      mapScheduleGisLayers(st);
      mapRefreshSummary(st);
      if (st.selected) {
        const p = st.selected.parcel;
        mapSelectAccount(st, p.parcel_id, false, p.county_slug || "calvert");
      }
    };
  });
  $$("[data-cancel-county]", host).forEach(btn => {
    btn.onclick = async () => {
      btn.disabled = true;
      try { await request(`counties/${btn.dataset.cancelCounty}/cancel`, {}); }
      catch (err) { toast(err.message); }
      mapRenderCountyList(st, host);
    };
  });
  $$("[data-warm-mvt]", host).forEach(btn => {
    btn.onclick = async () => {
      const slug = btn.dataset.warmMvt;
      const meta = items.find(c => c.slug === slug);
      btn.disabled = true;
      try {
        st._mvtWarm = await request(`counties/${slug}/mvt-warm`, {});
        toast(`Pre-warming vector tiles for ${meta?.short || slug}…`);
        mapRenderCountyList(st, host);
      } catch (err) {
        btn.disabled = false;
        toast(err.message);
      }
    };
  });
  $$("[data-dl-lots]", host).forEach(btn => {
    btn.onclick = async () => {
      const slug = btn.dataset.dlLots;
      const meta = items.find(c => c.slug === slug);
      btn.disabled = true;
      try {
        await request(`counties/${slug}/polygons`, {});
        toast(`Downloading lot lines for ${meta?.short || slug}…`);
        mapRenderCountyList(st, host);
      } catch (err) {
        btn.disabled = false;
        toast(err.message);
      }
    };
  });
  $$("[data-dl-gis]", host).forEach(btn => {
    btn.onclick = async () => {
      const slug = btn.dataset.dlGis;
      const meta = items.find(c => c.slug === slug);
      btn.disabled = true;
      try {
        await request(`counties/${slug}/overlays`, {});
        toast(`Downloading flood, wetlands, and easements for ${meta?.short || slug}…`);
        mapRenderCountyList(st, host);
      } catch (err) {
        btn.disabled = false;
        toast(err.message);
      }
    };
  });
  $$("[data-dl-county]", host).forEach(btn => {
    btn.onclick = async () => {
      const slug = btn.dataset.dlCounty;
      const meta = items.find(c => c.slug === slug);
      formDialog(`Download ${meta?.name || slug}`,
        `<p>Download public tax accounts, addresses, legal descriptions, land areas, coordinates, and parcel boundary polygons for <b>${esc(meta?.name || slug)}</b> from Maryland Open Data and MD iMAP into a local database.</p>
         <p>Nothing is sent from your company catalog. You can toggle this county on or off anytime to keep memory usage low.</p>`,
        "Download county", async () => {
          await request(`counties/${slug}/refresh`, {});
          toast(`Downloading ${meta?.short || slug}…`);
          mapRenderCountyList(st, host);
        });
    };
  });
}

async function mapRenderCountyList(st, host) {
  if (!host || !host.isConnected || mapState !== st) return;
  clearTimeout(st.countyTimer);
  const prevRunning = new Set((st.countyMeta || []).filter(c => c.running).map(c => c.slug));
  let items = st.countyMeta;
  try {
    const [res, warm] = await Promise.all([
      request("counties"),
      demo ? Promise.resolve(null) : request("map/mvt-warm").catch(() => null),
    ]);
    items = res.items || items;
    st.countyMeta = items;
    if (warm) {
      if (st._mvtWarm?.running && !warm.running) {
        toast(warm.error ? `Tile warm failed: ${warm.error}` : `Vector tiles warmed (${warm.done}/${warm.total})`);
      }
      st._mvtWarm = warm;
    }
  } catch { /* keep cached meta */ }
  if (!host.isConnected || mapState !== st) return;
  for (const c of items) {
    if (prevRunning.has(c.slug) && !c.running) {
      if (!c.error && st.counties.has(c.slug)) {
        mapRefreshSummary(st);
        st.countyBg.delete(c.slug);
        await mapLoadCountyBg(st, c.slug, true);
        mapFetchViewport(st);
        st.gisVersion++;
        st.gisLayers.clear();
        for (const layer of st.overlays) {
          if (LOCAL_GIS_LAYERS.has(layer)) mapFetchGisLayer(st, layer);
        }
        if (st.selected && st.selected.parcel.county_slug === c.slug) {
          const p = st.selected.parcel;
          mapSelectAccount(st, p.parcel_id, false, p.county_slug);
        }
        if (st.map) {
          st._glMvtVersion = (st._glMvtVersion || 0) + 1;
          const mvtSrc = st.map.getSource("parcels");
          if (mvtSrc?.setTiles) mvtSrc.setTiles([mapLibreParcelMvtUrl(st)]);
        }
      }
      toast(c.error ? `${c.short}: ${c.error}` : `${c.name} ready (${c.total.toLocaleString()} accounts)`);
    }
  }
  mapDrawCountyList(st, host);
  const menu = host.closest("[data-layers-menu]");
  if ((items.some(c => c.running) || st._mvtWarm?.running) && menu && !menu.hidden && mapState === st) {
    st.countyTimer = setTimeout(() => {
      if (!menu.hidden && mapState === st) mapRenderCountyList(st, host);
    }, 1800);
  }
}

function mapFormatBytes(n) {
  return n >= 1024 * 1024 ? (n / (1024 * 1024)).toFixed(1) + " MB" : Math.round(n / 1024) + " KB";
}

function mapOpenCacheDialog(st) {
  const dlg = modal("Offline tiles & parcel cache", `<div class="detail" id="mapCacheBody"><p>Loading cache status…</p></div>`);
  async function render() {
    if (!dlg.open) return;
    let data;
    try { data = await request("map/cache"); }
    catch (err) { $("#mapCacheBody", dlg).innerHTML = `<p class="error">${esc(err.message)}</p>`; return; }
    if (!dlg.open) return;

    const labels = [["road", "Road map"], ["satellite", "Satellite"], ["labels", "Labels"],
                    ["roads", "Roads overlay"], ["overlays", "GIS overlays"], ["mvt", "Vector lots"], ["parcels", "Lot tiles"], ["shapes", "Lot shapes"]];
    const body = $("#mapCacheBody", dlg);
    body.innerHTML = `<p>Using <b>${mapFormatBytes(data.bytes)}</b> of <b>${data.limit_mb} MB</b> cap (${data.files.toLocaleString()} cached files). Oldest items are automatically pruned when full.</p>
      <div class="mapCacheGrid">${labels.map(([k, name]) =>
        `<div><b>${mapFormatBytes(data.layers[k]?.bytes || 0)}</b><small>${name} · ${(data.layers[k]?.files || 0).toLocaleString()}</small></div>`).join("")}</div>
      <h3>Network access</h3>
      <p>Plain always uses local data. Online imagery and GIS requests can disclose viewed areas and public tax accounts to providers. Road imagery requires online mode.</p>
      <label class="check"><input type="checkbox" data-offline ${data.offline ? "checked" : ""} ${data.forced ? "disabled" : ""}>Cache only for this library</label>
      <p>Missing layers remain blank. Cached GIS data may be out of date. Online mode refreshes cached layers after seven days.</p>
      <button type="button" class="text" data-cache-clear>Clear cache</button>`;
    $("[data-offline]", body).onchange = async e => {
      try {
        await request("map/cache/mode", {offline:e.target.checked});
        dlg.close();
        location.reload();
      } catch (err) { toast(err.message); render(); }
    };
    $("[data-cache-clear]", body).onclick = async () => {
      if (!window.confirm("Delete all cached road tiles, satellite imagery, and parcel boundaries? Company records stay untouched.")) return;
      const res = await request("map/cache/clear", {});
      if (st) {
        st.tiles.clear();
        st.overlayTiles.clear();
        st.parcelTiles.clear();
        st.parcelQueue = [];
        st.parcelVersion = (st.parcelVersion || 0) + 1;
        st._parcelOutKey = "";
        st._parcelOut = null;
        st.selectedShape = null;
        if (st.map) {
          st._glMvtVersion = (st._glMvtVersion || 0) + 1;
          const mvtSrc = st.map.getSource("parcels");
          if (mvtSrc?.setTiles) mvtSrc.setTiles([mapLibreParcelMvtUrl(st)]);
        }
        mapRequestDraw(st);
      }
      toast(`Cleared ${res.removed.toLocaleString()} cached files`);
      render();
    };

  }
  render();
}

const MAPLIBRE_JS = "/vendor/maplibre-gl.js";
const MAPLIBRE_WORKER = "/vendor/maplibre-gl-csp-worker.js";
const MAPLIBRE_BOUNDS = [[MD_VIEW_BOUNDS.minLon, MD_VIEW_BOUNDS.minLat], [MD_VIEW_BOUNDS.maxLon, MD_VIEW_BOUNDS.maxLat]];
const MAP_TILE_BOUNDS = [-80.5, 36.5, -73.5, 41.5];
let mapLibreLoader = null;

function mapEmptyFC() {
  return { type: "FeatureCollection", features: [] };
}

function mapWebGLAvailable() {
  try {
    if (typeof WebGLRenderingContext === "undefined" && typeof WebGL2RenderingContext === "undefined") return false;
    const canvas = document.createElement("canvas");
    const gl = canvas.getContext("webgl2") || canvas.getContext("webgl") || canvas.getContext("experimental-webgl");
    if (!gl || typeof gl.getParameter !== "function") return false;
    const version = gl.getParameter(0x1F02);
    return typeof version === "string" && version.length > 0;
  } catch {
    return false;
  }
}

function mapLoadLibre() {
  if (window.maplibregl?.Map) {
    try { window.maplibregl.setWorkerUrl?.(MAPLIBRE_WORKER); } catch { /* ignore */ }
    return Promise.resolve(true);
  }
  if (!mapWebGLAvailable()) return Promise.resolve(false);
  if (mapLibreLoader) return mapLibreLoader;
  mapLibreLoader = new Promise(resolve => {
    const script = document.createElement("script");
    script.src = MAPLIBRE_JS;
    script.async = true;
    script.onload = () => {
      try {
        window.maplibregl?.setWorkerUrl?.(MAPLIBRE_WORKER);
        resolve(!!window.maplibregl?.Map);
      } catch {
        resolve(false);
      }
    };
    script.onerror = () => resolve(false);
    (document.head || document.documentElement).appendChild(script);
  });
  return mapLibreLoader;
}

function mapEnsureCanvasFallback(st) {
  if (!st?.canvas || st.canvas instanceof HTMLCanvasElement) return;
  const canvas = document.createElement("canvas");
  canvas.className = "mapCanvas";
  canvas.setAttribute("aria-label", "Interactive Maryland parcel map");
  st.canvas.replaceWith(canvas);
  st.canvas = canvas;
  $(".mapCompass", st.root)?.remove();
  $(".mapScale", st.root)?.remove();
}

function mapReadCamera(st) {
  if (!st?.map) return;
  const center = st.map.getCenter();
  st.centerLon = center.lng;
  st.centerLat = center.lat;
  st.zoom = st.map.getZoom();
}

function mapNormYToLat(my) {
  const n = Math.PI - 2 * Math.PI * my;
  return (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
}

function mapRingsToGeometry(rings, holes = []) {
  const polygons = [];
  for (const [i,ring] of (rings || []).entries()) {
    if (!Array.isArray(ring) || ring.length < 4) continue;
    if (holes.includes(i)) polygons.at(-1)?.push(ring);
    else polygons.push([ring]);
  }
  if (!polygons.length) return null;
  return polygons.length === 1 ? {type:"Polygon", coordinates:polygons[0]}
    : {type:"MultiPolygon", coordinates:polygons};
}

function mapCirclePolygon(lon, lat, radiusFt, steps = 64) {
  const radiusM = radiusFt / METERS_TO_FEET;
  const coords = [];
  const latR = lat * Math.PI / 180;
  for (let i = 0; i <= steps; i++) {
    const bearing = (i / steps) * Math.PI * 2;
    const dLat = (radiusM / 111320) * Math.cos(bearing);
    const dLon = (radiusM / (111320 * Math.max(0.2, Math.cos(latR)))) * Math.sin(bearing);
    coords.push([lon + dLon, lat + dLat]);
  }
  return { type: "Polygon", coordinates: [coords] };
}

function mapLibreMinZoomForBounds(st) {
  const width = Math.max(300, st.width || 800);
  const height = Math.max(360, st.height || 600);
  // MapLibre uses a 512px world at zoom 0 (vs 256px for OSM/Canvas2D tiles).
  const world0 = 512;
  const xSpan = Math.max(0.001, ((MD_VIEW_BOUNDS.maxLon - MD_VIEW_BOUNDS.minLon) / 360) * world0);
  const ySpan = Math.max(0.001, (latToNormY(MD_VIEW_BOUNDS.minLat) - latToNormY(MD_VIEW_BOUNDS.maxLat)) * world0);
  const fit = Math.min(Math.log2(width / xSpan), Math.log2(height / ySpan));
  return Math.max(6.0, Math.min(8.0, fit));
}

function mapLibreApplyMinZoom(st) {
  if (!st.map) return;
  const floor = mapLibreMinZoomForBounds(st);
  st.minZoom = floor;
  st.map.setMinZoom(floor);
  if (st.map.getZoom() < floor) st.map.setZoom(floor);
}

function mapRasterOffline(st) {
  return !st || cacheOnly(st) ? "1" : "0";
}

function mapLibreTileUrl(layer, st = mapState) {
  return `${apiBase}map/tile/${layer}/{z}/{x}/{y}?offline=${mapRasterOffline(st)}`;
}

function mapLibreOverlayUrl(layer, st = mapState) {
  return `${apiBase}map/overlay/${layer}/{z}/{x}/{y}?offline=${mapRasterOffline(st)}`;
}

function mapLibreParcelMvtUrl(st = mapState) {
  return `${apiBase}map/parcels/{z}/{x}/{y}.pbf?offline=${mapRasterOffline(st)}&v=2-${st?._glMvtVersion || 0}`;
}

function mapMvtTileUrl(st, z, x, y) {
  return mapLibreParcelMvtUrl(st).replace("{z}", z).replace("{x}", x).replace("{y}", y);
}

function mapDrainMvtPrefetch(st) {
  if (!st) return;
  while ((st._mvtPrefetchInflight || 0) < MVT_PREFETCH_MAX && st._mvtPrefetchQueue?.length) {
    const tile = st._mvtPrefetchQueue.shift();
    mapStartMvtPrefetch(st, tile);
  }
}

function mapStartMvtPrefetch(st, tile) {
  const [z, x, y] = tile;
  const key = `${z}/${x}/${y}?offline=${mapRasterOffline(st)}`;
  if (st._mvtPrefetch?.has(key)) {
    mapDrainMvtPrefetch(st);
    return;
  }
  st._mvtPrefetch.add(key);
  st._mvtPrefetchInflight = (st._mvtPrefetchInflight || 0) + 1;
  const ctrl = new AbortController();
  if (!st._mvtPrefetchCtrls) st._mvtPrefetchCtrls = [];
  st._mvtPrefetchCtrls.push(ctrl);
  fetch(mapMvtTileUrl(st, z, x, y), { signal: ctrl.signal, cache: "force-cache" })
    .catch(() => { st._mvtPrefetch.delete(key); })
    .finally(() => {
      st._mvtPrefetchInflight = Math.max(0, (st._mvtPrefetchInflight || 1) - 1);
      st._mvtPrefetchCtrls = (st._mvtPrefetchCtrls || []).filter(item => item !== ctrl);
      if (mapState === st) mapDrainMvtPrefetch(st);
    });
}

function mapPrefetchMvtNeighbors(st) {
  if (!st?.map || !st.showLots || st.zoom < LOT_MIN_ZOOM_LIBRE) return;
  const z = Math.max(13, Math.min(15, Math.round(st.zoom)));
  const n = 1 << z;
  const bounds = mapViewBounds(st);
  const toX = lon => Math.max(0, Math.min(n - 1, Math.floor(lonToWorldX(lon, z) / TILE_SIZE)));
  const toY = lat => Math.max(0, Math.min(n - 1, Math.floor(latToWorldY(lat, z) / TILE_SIZE)));
  const minX = toX(bounds.minLon), maxX = toX(bounds.maxLon);
  const minY = toY(bounds.maxLat), maxY = toY(bounds.minLat);
  const queued = [];
  for (let ty = minY - 1; ty <= maxY + 1; ty++) {
    for (let tx = minX - 1; tx <= maxX + 1; tx++) {
      if (tx < 0 || ty < 0 || tx >= n || ty >= n) continue;
      const visible = tx >= minX && tx <= maxX && ty >= minY && ty <= maxY;
      if (visible) continue;
      queued.push([z, tx, ty]);
    }
  }
  st._mvtPrefetchQueue = queued;
  mapDrainMvtPrefetch(st);
}

function mapScheduleMvtPrefetch(st) {
  if (!st?.map) return;
  clearTimeout(st._warmTimer);
  const run = () => {
    st._warmTimer = null;
    if (mapState === st) mapPrefetchMvtNeighbors(st);
  };
  st._warmTimer = setTimeout(() => {
    if (typeof requestIdleCallback === "function") requestIdleCallback(run, { timeout: 400 });
    else run();
  }, MVT_PREFETCH_MS);
}

function mapLibreRefreshRasterSources(st) {
  const map = st?.map;
  if (!map || !st._glLoaded) return;
  const off = mapRasterOffline(st);
  if (st._glRasterOffline === off) return;
  st._glRasterOffline = off;
  for (const layer of ["road", "satellite", "roads", "labels"]) {
    const src = map.getSource(layer);
    if (src?.setTiles) src.setTiles([mapLibreTileUrl(layer, st)]);
  }
  for (const layer of ["flood", "wetlands", "contours", "easements"]) {
    const src = map.getSource(layer);
    if (src?.setTiles) src.setTiles([mapLibreOverlayUrl(layer, st)]);
  }
  const mvtSrc = map.getSource("parcels");
  if (mvtSrc?.setTiles) mvtSrc.setTiles([mapLibreParcelMvtUrl(st)]);
}

function mapPrepParcelGl(items) {
  for (const poly of items) {
    if (poly._gl) continue;
    let rings = poly.g;
    if (!rings && poly._g) {
      rings = poly._g.map(arr => {
        const ring = [];
        for (let i = 0; i < arr.length; i += 2) ring.push([arr[i] * 360 - 180, mapNormYToLat(arr[i + 1])]);
        return ring;
      });
    }
    const geom = mapRingsToGeometry(rings, poly.h);
    if (!geom) continue;
    let minLon = Infinity, maxLon = -Infinity, minLat = Infinity, maxLat = -Infinity;
    for (const ring of rings) {
      for (let i = 0; i < ring.length; i++) {
        const lon = ring[i][0], lat = ring[i][1];
        if (lon < minLon) minLon = lon;
        if (lon > maxLon) maxLon = lon;
        if (lat < minLat) minLat = lat;
        if (lat > maxLat) maxLat = lat;
      }
    }
    const sk = shapeKey(poly);
    poly._gl = { type: "Feature", id: sk, geometry: geom, properties: { key: sk, id: poly.id, county: poly.county, status: "none" } };
    poly._bbox = [minLon, maxLon, minLat, maxLat];
  }
  return items;
}

function mapLibreStyle(st) {
  const lot = mapLotStroke(st);
  const sat = st.basemap === "satellite";
  const plain = st.basemap === "plain";
  const road = st.basemap === "road";
  return {
    version: 8,
    sources: {
      road: { type: "raster", tiles: [mapLibreTileUrl("road", st)], tileSize: 256, minzoom: 6, maxzoom: 19, bounds: MAP_TILE_BOUNDS },
      satellite: { type: "raster", tiles: [mapLibreTileUrl("satellite", st)], tileSize: 256, minzoom: 6, maxzoom: 19, bounds: MAP_TILE_BOUNDS },
      roads: { type: "raster", tiles: [mapLibreTileUrl("roads", st)], tileSize: 256, minzoom: 6, maxzoom: 19, bounds: MAP_TILE_BOUNDS },
      labels: { type: "raster", tiles: [mapLibreTileUrl("labels", st)], tileSize: 256, minzoom: 6, maxzoom: 19, bounds: MAP_TILE_BOUNDS },
      flood: { type: "raster", tiles: [mapLibreOverlayUrl("flood", st)], tileSize: 256, minzoom: 14, maxzoom: 19, bounds: MAP_TILE_BOUNDS },
      wetlands: { type: "raster", tiles: [mapLibreOverlayUrl("wetlands", st)], tileSize: 256, minzoom: 7, maxzoom: 19, bounds: MAP_TILE_BOUNDS },
      contours: { type: "raster", tiles: [mapLibreOverlayUrl("contours", st)], tileSize: 256, minzoom: 7, maxzoom: 19, bounds: MAP_TILE_BOUNDS },
      easements: { type: "raster", tiles: [mapLibreOverlayUrl("easements", st)], tileSize: 256, minzoom: 7, maxzoom: 19, bounds: MAP_TILE_BOUNDS },
      graticule: { type: "geojson", data: mapEmptyFC() },
      gisFlood: { type: "geojson", data: mapEmptyFC(), maxzoom: 17, buffer: 64, tolerance: 0.5 },
      gisWetlands: { type: "geojson", data: mapEmptyFC(), maxzoom: 17, buffer: 64, tolerance: 0.5 },
      gisEasements: { type: "geojson", data: mapEmptyFC(), maxzoom: 17, buffer: 64, tolerance: 0.5 },
      parcels: {
        type: "vector",
        tiles: [mapLibreParcelMvtUrl(st)],
        minzoom: 13,
        maxzoom: 15,
        bounds: MAP_TILE_BOUNDS,
        promoteId: { parcels: "key", centroids: "key" },
        // MapLibre vector tiles are 512px, so tile z matches map zoom. Lot lines
        // therefore appear at LOT_MIN_ZOOM_LIBRE (13) in every Maryland county.
      },
      companyShapes: { type: "geojson", data: mapEmptyFC(), promoteId: "key" },
      selectedShape: { type: "geojson", data: mapEmptyFC() },
      background: { type: "geojson", data: mapEmptyFC() },
      radius: { type: "geojson", data: mapEmptyFC() },
      neighbors: { type: "geojson", data: mapEmptyFC() },
      neighborPts: { type: "geojson", data: mapEmptyFC() },
      company: { type: "geojson", data: mapEmptyFC(), promoteId: "key" },
      publicPts: { type: "geojson", data: mapEmptyFC(), promoteId: "key" },
    },
    layers: [
      { id: "background", type: "background", paint: { "background-color": sat ? "#1c2e33" : "#121417" } },
      { id: "graticule", type: "line", source: "graticule", layout: { visibility: plain ? "visible" : "none" }, paint: { "line-color": "#2A2E36", "line-width": 1 } },
      { id: "road", type: "raster", source: "road", layout: { visibility: road ? "visible" : "none" } },
      { id: "satellite", type: "raster", source: "satellite", layout: { visibility: sat ? "visible" : "none" } },
      { id: "roads", type: "raster", source: "roads", layout: { visibility: sat && st.showLabels ? "visible" : "none" }, paint: { "raster-opacity": 0.85 } },
      { id: "labels", type: "raster", source: "labels", layout: { visibility: sat && st.showLabels ? "visible" : "none" }, paint: { "raster-opacity": 0.95 } },
      { id: "ov-flood", type: "raster", source: "flood", layout: { visibility: "none" }, paint: { "raster-opacity": 0.65 } },
      { id: "ov-wetlands", type: "raster", source: "wetlands", layout: { visibility: "none" }, paint: { "raster-opacity": 0.65 } },
      { id: "ov-contours", type: "raster", source: "contours", layout: { visibility: "none" }, paint: { "raster-opacity": 0.85 } },
      { id: "ov-easements", type: "raster", source: "easements", layout: { visibility: "none" }, paint: { "raster-opacity": 0.65 } },
      { id: "gis-flood-fill", type: "fill", source: "gisFlood", paint: { "fill-color": ["get", "fill"], "fill-opacity": 1 } },
      { id: "gis-flood-line", type: "line", source: "gisFlood", paint: { "line-color": ["get", "stroke"], "line-width": 1 } },
      { id: "gis-wetlands-fill", type: "fill", source: "gisWetlands", paint: { "fill-color": ["get", "fill"], "fill-opacity": 1 } },
      { id: "gis-wetlands-line", type: "line", source: "gisWetlands", paint: { "line-color": ["get", "stroke"], "line-width": 1 } },
      { id: "gis-easements-fill", type: "fill", source: "gisEasements", paint: { "fill-color": ["get", "fill"], "fill-opacity": 1 } },
      { id: "gis-easements-line", type: "line", source: "gisEasements", paint: { "line-color": ["get", "stroke"], "line-width": 1 } },
      { id: "company-fill", type: "fill", source: "companyShapes", minzoom: LOT_MIN_ZOOM_LIBRE, paint: {
        "fill-color": ["match", ["get", "status"],
          "review", sat ? "rgba(207,61,50,0.28)" : "rgba(207,61,50,0.22)",
          "pending", sat ? "rgba(217,146,18,0.28)" : "rgba(217,146,18,0.22)",
          "active", sat ? "rgba(29,111,214,0.28)" : "rgba(29,111,214,0.22)",
          "previous", sat ? "rgba(13,138,100,0.28)" : "rgba(13,138,100,0.22)",
          "rgba(0,0,0,0)"],
      } },
      { id: "parcel-line", type: "line", source: "parcels", "source-layer": "parcels", minzoom: LOT_MIN_ZOOM_LIBRE,
        filter: ["in", ["get", "county"], ["literal", [...st.counties]]],
        paint: {
          "line-color": ["case",
            ["boolean", ["feature-state", "selected"], false], mapLotStroke(st, "selected"),
            ["boolean", ["feature-state", "hover"], false], mapLotStroke(st, "hover"),
            lot],
          "line-width": ["interpolate", ["linear"], ["zoom"],
            13, ["case",
              ["boolean", ["feature-state", "selected"], false], 2.4,
              ["boolean", ["feature-state", "hover"], false], 1.9,
              sat ? 0.85 : 0.75],
            15, ["case",
              ["boolean", ["feature-state", "selected"], false], 2.8,
              ["boolean", ["feature-state", "hover"], false], 2.2,
              sat ? 1.25 : 1.15]],
        } },
      { id: "selected-fill", type: "fill", source: "selectedShape", paint: { "fill-color": sat ? "rgba(255,59,74,0.30)" : "rgba(200,16,46,0.24)" } },
      { id: "selected-line", type: "line", source: "selectedShape", paint: { "line-color": mapLotStroke(st, "selected"), "line-width": 2.8 } },
      { id: "bg-dots", type: "circle", source: "background", paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 9, 1.3, 12, 1.8, 13.0, 2.0],
        "circle-color": sat ? "rgba(232, 242, 243, 0.85)" : "rgba(92, 114, 122, 0.78)",
        "circle-opacity": 0.9,
      } },
      { id: "radius-fill", type: "fill", source: "radius", paint: { "fill-color": "rgba(234,170,0,0.12)" } },
      { id: "radius-line", type: "line", source: "radius", paint: { "line-color": "rgba(234,170,0,0.85)", "line-width": sat ? 2 : 1.6, "line-dasharray": [2, 1.6] } },
      { id: "neighbor-lines", type: "line", source: "neighbors", paint: { "line-color": sat ? "rgba(255,255,255,0.4)" : "rgba(245,246,248,0.22)", "line-width": 1.1 } },
      { id: "neighbor-pts", type: "circle", source: "neighborPts", paint: {
        "circle-radius": ["case", ["==", ["get", "status"], "none"], 3.8, 6],
        "circle-color": ["match", ["get", "status"], "review", MAP_COLORS.review, "pending", MAP_COLORS.pending, "active", MAP_COLORS.active, "previous", MAP_COLORS.previous, sat ? "#dce7e8" : "#5f7a82"],
        "circle-stroke-color": sat ? "#122124" : "#0B0C0E",
        "circle-stroke-width": 1.5,
      } },
      { id: "centroid-pts", type: "circle", source: "parcels", "source-layer": "centroids",
        minzoom: LOT_MIN_ZOOM_LIBRE,
        filter: ["in", ["get", "county"], ["literal", [...st.counties]]],
        paint: {
          "circle-radius": ["interpolate", ["linear"], ["zoom"],
            13.0, ["case", ["boolean", ["feature-state", "hover"], false], 4.2, 1.5],
            15,   ["case", ["boolean", ["feature-state", "hover"], false], 4.8, 2.2],
            17,   ["case", ["boolean", ["feature-state", "hover"], false], 5.5, 2.9]],
          "circle-color": ["case",
            ["boolean", ["feature-state", "selected"], false], "#C8102E",
            ["boolean", ["feature-state", "hover"], false], "#EAAA00",
            sat ? "rgba(235, 245, 248, 0.90)" : "rgba(68, 88, 96, 0.82)"],
          "circle-stroke-color": ["case",
            ["boolean", ["feature-state", "selected"], false], "#EAAA00",
            ["boolean", ["feature-state", "hover"], false], "#0B0C0E",
            sat ? "rgba(18, 28, 32, 0.65)" : "rgba(255, 255, 255, 0.82)"],
          "circle-stroke-width": ["case",
            ["boolean", ["feature-state", "selected"], false], 1.8,
            ["boolean", ["feature-state", "hover"], false], 1.2,
            0.65],
        } },
      { id: "public-pts", type: "circle", source: "publicPts", layout: { visibility: "none" }, paint: {
        "circle-radius": 2.4,
        "circle-color": sat ? "#dce7e8" : "#7e939a",
      } },
      { id: "company-pts", type: "circle", source: "company", paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 10, 5.6, 12, 6.4, 14, 7.4, 16, 8.5],
        "circle-color": ["match", ["get", "status"], "review", MAP_COLORS.review, "pending", MAP_COLORS.pending, "active", MAP_COLORS.active, "previous", MAP_COLORS.previous, MAP_COLORS.none],
        "circle-stroke-color": ["case", ["boolean", ["feature-state", "selected"], false], "#EAAA00", ["boolean", ["feature-state", "hover"], false], "#EAAA00", "#0B0C0E"],
        "circle-stroke-width": ["case", ["boolean", ["feature-state", "selected"], false], 2.4, ["boolean", ["feature-state", "hover"], false], 2, 1.4],
      } },
      { id: "selected-public", type: "circle", source: "selectedShape", filter: ["==", ["get", "pin"], 1], paint: {
        "circle-radius": 6, "circle-color": "#C8102E", "circle-stroke-color": "#EAAA00", "circle-stroke-width": 2,
      } },
    ],
  };
}

function mapLibreSetVis(map, id, on) {
  if (map.getLayer(id)) map.setLayoutProperty(id, "visibility", on ? "visible" : "none");
}

function mapLibreApplyBasemap(st) {
  const map = st.map;
  if (!map || !st._glLoaded) return;
  mapLibreRefreshRasterSources(st);
  const plain = st.basemap === "plain";
  const sat = st.basemap === "satellite";
  map.setPaintProperty("background", "background-color", sat ? "#1c2e33" : "#121417");
  mapLibreSetVis(map, "graticule", plain);
  mapLibreSetVis(map, "road", st.basemap === "road");
  mapLibreSetVis(map, "satellite", sat);
  mapLibreSetVis(map, "roads", sat && st.showLabels);
  mapLibreSetVis(map, "labels", sat && st.showLabels);
  const lot = mapLotStroke(st);
  if (map.getLayer("parcel-line")) {
    map.setPaintProperty("parcel-line", "line-color", ["case",
      ["boolean", ["feature-state", "selected"], false], mapLotStroke(st, "selected"),
      ["boolean", ["feature-state", "hover"], false], mapLotStroke(st, "hover"),
      lot]);
  }
  if (map.getLayer("selected-line")) map.setPaintProperty("selected-line", "line-color", mapLotStroke(st, "selected"));
  if (map.getLayer("bg-dots")) map.setPaintProperty("bg-dots", "circle-color", sat ? "rgba(232, 242, 243, 0.85)" : "rgba(92, 114, 122, 0.78)");
  if (map.getLayer("centroid-pts")) {
    map.setPaintProperty("centroid-pts", "circle-color", ["case",
      ["boolean", ["feature-state", "selected"], false], "#C8102E",
      ["boolean", ["feature-state", "hover"], false], "#EAAA00",
      sat ? "rgba(235, 245, 248, 0.90)" : "rgba(68, 88, 96, 0.82)"]);
    map.setPaintProperty("centroid-pts", "circle-stroke-color", ["case",
      ["boolean", ["feature-state", "selected"], false], "#EAAA00",
      ["boolean", ["feature-state", "hover"], false], "#0B0C0E",
      sat ? "rgba(18, 28, 32, 0.65)" : "rgba(255, 255, 255, 0.82)"]);
  }
}

function mapLibreApplyOverlays(st) {
  const map = st.map;
  if (!map || !st._glLoaded) return;
  for (const layer of ["flood", "wetlands", "contours", "easements"]) {
    const on = st.overlays.has(layer) && !demo;
    const gisEntry = LOCAL_GIS_LAYERS.has(layer) ? st.gisLayers.get(layer) : null;
    const localCovered = gisEntry?.covered?.length > 0;
    const needsRaster = on && (!LOCAL_GIS_LAYERS.has(layer) || !localCovered || gisEntry?.uncovered?.length > 0);
    mapLibreSetVis(map, "ov-" + layer, needsRaster);
    if (LOCAL_GIS_LAYERS.has(layer)) {
      mapLibreSetVis(map, "gis-" + layer + "-fill", on && !!(gisEntry?.items?.length));
      mapLibreSetVis(map, "gis-" + layer + "-line", on && !!(gisEntry?.items?.length));
    }
  }
}

function mapLibreGraticule(st) {
  const bounds = mapViewBounds(st);
  const span = Math.max(bounds.maxLat - bounds.minLat, 0.0005);
  const step = span > 0.3 ? 0.1 : span > 0.12 ? 0.05 : span > 0.04 ? 0.01 : span > 0.015 ? 0.005 : 0.001;
  const features = [];
  for (let lat = Math.floor(bounds.minLat / step) * step; lat <= bounds.maxLat + step; lat += step) {
    features.push({ type: "Feature", geometry: { type: "LineString", coordinates: [[bounds.minLon, lat], [bounds.maxLon, lat]] }, properties: {} });
  }
  for (let lon = Math.floor(bounds.minLon / step) * step; lon <= bounds.maxLon + step; lon += step) {
    features.push({ type: "Feature", geometry: { type: "LineString", coordinates: [[lon, bounds.minLat], [lon, bounds.maxLat]] }, properties: {} });
  }
  return { type: "FeatureCollection", features };
}

function mapLibreParcelFC(st, polys = mapVisiblePolygons(st)) {
  const statusByPan = new Map();
  for (const p of st.company) statusByPan.set(parcelKey(p), p.status);
  const bounds = mapViewBounds(st);
  const padLon = Math.max(0.002, (bounds.maxLon - bounds.minLon) * 0.2);
  const padLat = Math.max(0.002, (bounds.maxLat - bounds.minLat) * 0.2);
  const minLon = bounds.minLon - padLon, maxLon = bounds.maxLon + padLon;
  const minLat = bounds.minLat - padLat, maxLat = bounds.maxLat + padLat;
  const features = [];
  for (const poly of polys) {
    if (!poly._gl) mapPrepParcelGl([poly]);
    const base = poly._gl;
    if (!base) continue;
    const bb = poly._bbox;
    if (bb && (bb[1] < minLon || bb[0] > maxLon || bb[3] < minLat || bb[2] > maxLat)) continue;
    const status = statusByPan.get(base.id) || "none";
    if (st.category && status === "none") continue;
    if (st.status && status !== st.status) continue;
    features.push(status === "none"
      ? base
      : { type: "Feature", id: base.id, geometry: base.geometry, properties: { key: base.id, id: poly.id, county: poly.county, status } });
  }
  return { type: "FeatureCollection", features };
}

function mapLibreGisFC(st, layer) {
  const entry = st.gisLayers.get(layer);
  const isSat = st.basemap === "satellite";
  const features = [];
  for (const item of entry?.items || []) {
    if (!st.counties.has(item.c)) continue;
    const geom = mapRingsToGeometry(item.g);
    if (!geom) continue;
    const style = mapGisStyle(layer, item.k, isSat);
    features.push({ type: "Feature", geometry: geom, properties: { fill: style.fill, stroke: style.stroke, kind: item.k || "" } });
  }
  return { type: "FeatureCollection", features };
}

function mapLibreBgFC(st) {
  const bounds = mapViewBounds(st);
  const minMx = (bounds.minLon + 180) / 360;
  const maxMx = (bounds.maxLon + 180) / 360;
  const minMy = latToNormY(bounds.maxLat);
  const maxMy = latToNormY(bounds.minLat);
  let totalPts = 0;
  for (const slug of st.counties) {
    const bg = st.countyBg.get(slug);
    if (bg?.length) totalPts += bg.length >> 1;
  }
  const baseStride = st.zoom < 9 ? 10 : st.zoom < 11 ? 5 : st.zoom < 13 ? 2 : 1;
  const stride = Math.max(baseStride, Math.ceil(totalPts / 25000));
  const features = [];
  for (const slug of st.counties) {
    const bg = st.countyBg.get(slug);
    if (!bg || !bg.length) continue;
    for (let i = 0, n = 0; i < bg.length; i += 2, n++) {
      if (n % stride) continue;
      const mx = bg[i], my = bg[i + 1];
      if (mx < minMx || mx > maxMx || my < minMy || my > maxMy) continue;
      features.push({ type: "Feature", geometry: { type: "Point", coordinates: [mx * 360 - 180, mapNormYToLat(my)] }, properties: {} });
    }
  }
  return { type: "FeatureCollection", features };
}

function mapLibrePointFC(list) {
  return {
    type: "FeatureCollection",
    features: (list || []).map(p => ({
      type: "Feature",
      id: parcelKey(p),
      geometry: { type: "Point", coordinates: [p.lon, p.lat] },
      properties: {
        key: parcelKey(p), parcel_id: p.parcel_id, county_slug: p.county_slug || "calvert",
        status: p.status || "none", address: p.address || "", county: p.county || "",
        lot: p.lot || "", block: p.block || "", section: p.section || "",
        documents: p.documents || 0, projects: p.projects || 0, acres: p.acres || "",
        subdivision_name: p.subdivision_name || "",
      },
    })),
  };
}

function mapLibreSetData(st, source, dataOrFn, keyName, key) {
  if (st[keyName] === key) return;
  const src = st.map.getSource(source);
  if (!src) return;
  const data = typeof dataOrFn === "function" ? dataOrFn() : dataOrFn;
  src.setData(data);
  st[keyName] = key;
}

function mapLibreScheduleParcelSync(st) {
  if (!st?.map) return;
  if ((st.parcelInflight || 0) <= 1) {
    clearTimeout(st.glParcelTimer);
    st.glParcelTimer = 0;
    mapLibreScheduleSync(st);
    return;
  }
  if (st.glParcelTimer) return;
  st.glParcelTimer = setTimeout(() => {
    st.glParcelTimer = 0;
    mapLibreSync(st);
  }, 110);
}

function mapLibreScheduleSync(st) {
  if (!st?.map) return;
  if (st.glSyncTimer) return;
  st.glSyncTimer = setTimeout(() => {
    st.glSyncTimer = 0;
    mapLibreSync(st);
  }, 16);
}

function mapLibreCompanyShapesFC(st) {
  const map = st?.map;
  if (!map || !st._glLoaded || !st.showLots || st.zoom < LOT_MIN_ZOOM_LIBRE || !st.company.length) {
    return mapEmptyFC();
  }
  const statusByKey = new Map();
  for (const p of st.company) {
    if (p.status && p.status !== "none") {
      if (st.status && p.status !== st.status) continue;
      statusByKey.set(parcelKey(p), p.status);
    }
  }
  if (!statusByKey.size) return mapEmptyFC();
  const keys = [...statusByKey.keys()];
  let hits = [];
  try {
    hits = map.querySourceFeatures("parcels", {
      sourceLayer: "parcels",
      filter: ["in", ["get", "key"], ["literal", keys]],
    });
  } catch {
    return mapEmptyFC();
  }
  const features = [];
  for (const f of hits) {
    const k = f.properties?.key;
    const status = statusByKey.get(k);
    if (!status || !f.geometry) continue;
    features.push({
      type: "Feature",
      id: k,
      geometry: f.geometry,
      properties: { key: k, id: f.properties.id, county: f.properties.county, status },
    });
  }
  return { type: "FeatureCollection", features };
}

function mapLibreSync(st) {
  const map = st?.map;
  if (!map || mapState !== st || !st._glLoaded) return;
  mapReadCamera(st);
  mapLibreRefreshRasterSources(st);
  mapLibreApplyBasemap(st);
  mapLibreApplyOverlays(st);
  if (st.basemap === "plain") {
    mapLibreSetData(st, "graticule", () => mapLibreGraticule(st), "_glGratKey", `${st.zoom.toFixed(2)}|${st.centerLat.toFixed(4)}|${st.centerLon.toFixed(4)}`);
  }
  const showParcels = st.showLots && st.zoom >= lotMinZoom(st);
  const showCentroids = st.zoom >= lotMinZoom(st) && (!st.category && (!st.status || st.status === "none"));
  const countiesKey = [...st.counties].join(",");
  if (st._glCountyFilterKey !== countiesKey) {
    const countyFilter = ["in", ["get", "county"], ["literal", [...st.counties]]];
    if (map.getLayer("parcel-line")) map.setFilter("parcel-line", countyFilter);
    if (map.getLayer("centroid-pts")) map.setFilter("centroid-pts", countyFilter);
    st._glCountyFilterKey = countiesKey;
  }
  if (map.getLayer("parcel-line")) mapLibreSetVis(map, "parcel-line", showParcels);
  if (map.getLayer("centroid-pts")) mapLibreSetVis(map, "centroid-pts", showCentroids);
  if (map.getLayer("company-fill")) mapLibreSetVis(map, "company-fill", showParcels);
  if (showParcels) {
    const coKey = `${st.viewportReq}|${st.company.length}|${st.status}|${st.category}|${countiesKey}|${st._glMvtTick || 0}`;
    mapLibreSetData(st, "companyShapes", () => mapLibreCompanyShapesFC(st), "_glCoShapeKey", coKey);
  } else {
    mapLibreSetData(st, "companyShapes", mapEmptyFC, "_glCoShapeKey", "off");
  }
  const sel = st.selectedShape;
  const selKey = `${parcelKey(st.selected?.parcel) || ""}|${sel ? "1" : "0"}|${st.selected?.status || ""}`;
  mapLibreSetData(st, "selectedShape", () => {
    const selGeom = sel ? mapRingsToGeometry(sel.g || (sel._g ? sel._g.map(arr => {
      const ring = [];
      for (let i = 0; i < arr.length; i += 2) ring.push([arr[i] * 360 - 180, mapNormYToLat(arr[i + 1])]);
      return ring;
    }) : null), sel.h) : null;
    const selFeatures = [];
    if (selGeom) selFeatures.push({ type: "Feature", geometry: selGeom, properties: {} });
    if (st.selected?.status === "none") {
      selFeatures.push({ type: "Feature", geometry: { type: "Point", coordinates: [st.selected.parcel.lon, st.selected.parcel.lat] }, properties: { pin: 1 } });
    }
    return { type: "FeatureCollection", features: selFeatures };
  }, "_glSelKey", selKey);

  const showBg = !st.category && (!st.status || st.status === "none") && !showCentroids;
  mapLibreSetVis(map, "bg-dots", showBg);
  if (showBg) {
    mapLibreSetData(st, "background", () => mapLibreBgFC(st), "_glBgKey",
      `${st.bgVersion || 0}|${st.zoom.toFixed(1)}|${st.centerLat.toFixed(2)}|${st.centerLon.toFixed(2)}|${[...st.counties].join(",")}`);
  }

  mapLibreSetData(st, "company", () => mapLibrePointFC(st.company), "_glCoKey", `${st.viewportReq}|${st.company.length}|${st.status}|${st.category}`);
  mapLibreSetData(st, "publicPts", mapEmptyFC, "_glPubKey", "mvt");

  if (st.selected) {
    const p = st.selected.parcel;
    mapLibreSetData(st, "radius", () => ({ type: "FeatureCollection", features: [{ type: "Feature", geometry: mapCirclePolygon(p.lon, p.lat, st.radiusFt), properties: {} }] }),
      "_glRadKey", `${parcelKey(p)}|${st.radiusFt}`);
    const neigh = st.selected.neighbors || [];
    mapLibreSetData(st, "neighbors", () => {
      const lines = [];
      for (const n of neigh) {
        if (n.status === "none" && !st.workOnly && !st.neighborCategory) continue;
        lines.push({ type: "Feature", geometry: { type: "LineString", coordinates: [[p.lon, p.lat], [n.lon, n.lat]] }, properties: {} });
      }
      return { type: "FeatureCollection", features: lines };
    }, "_glNbKey", `${parcelKey(p)}|${neigh.length}|${st.workOnly}|${st.neighborCategory}`);
    mapLibreSetData(st, "neighborPts", () => {
      const pts = [];
      for (const n of neigh) {
        if (n.status === "none" && !st.workOnly && !st.neighborCategory) continue;
        pts.push({ type: "Feature", geometry: { type: "Point", coordinates: [n.lon, n.lat] }, properties: { status: n.status || "none" } });
      }
      return { type: "FeatureCollection", features: pts };
    }, "_glNpKey", `${parcelKey(p)}|${neigh.length}|${st.workOnly}|${st.neighborCategory}`);
  } else {
    mapLibreSetData(st, "radius", mapEmptyFC, "_glRadKey", "");
    mapLibreSetData(st, "neighbors", mapEmptyFC, "_glNbKey", "");
    mapLibreSetData(st, "neighborPts", mapEmptyFC, "_glNpKey", "");
  }

  for (const layer of LOCAL_GIS_LAYERS) {
    const src = layer === "flood" ? "gisFlood" : layer === "wetlands" ? "gisWetlands" : "gisEasements";
    const entry = st.gisLayers.get(layer);
    mapLibreSetData(st, src, () => st.overlays.has(layer) ? mapLibreGisFC(st, layer) : mapEmptyFC(),
      "_glGis_" + layer, `${st.overlays.has(layer)}|${entry?.key || ""}|${st.basemap}|${entry?.items?.length || 0}`);
  }

  mapLibreApplyFeatureState(st);
  mapLibreUpdateHud(st);
  mapUpdateStatus(st);
}

function mapLibreApplyFeatureState(st) {
  const map = st.map;
  if (!map || !st._glLoaded) return;
  const hoverKey = st.hovered ? parcelKey(st.hovered) : "";
  const selKey = st.selected ? parcelKey(st.selected.parcel) : "";
  if (st._glHoverKey && st._glHoverKey !== hoverKey) {
    try { map.setFeatureState({ source: "parcels", sourceLayer: "parcels", id: st._glHoverKey }, { hover: false }); } catch { /* ignore */ }
    try { map.setFeatureState({ source: "parcels", sourceLayer: "centroids", id: st._glHoverKey }, { hover: false }); } catch { /* ignore */ }
    try { map.setFeatureState({ source: "company", id: st._glHoverKey }, { hover: false }); } catch { /* ignore */ }
  }
  if (st._glSelKeyState && st._glSelKeyState !== selKey) {
    try { map.setFeatureState({ source: "parcels", sourceLayer: "parcels", id: st._glSelKeyState }, { selected: false }); } catch { /* ignore */ }
    try { map.setFeatureState({ source: "parcels", sourceLayer: "centroids", id: st._glSelKeyState }, { selected: false }); } catch { /* ignore */ }
    try { map.setFeatureState({ source: "company", id: st._glSelKeyState }, { selected: false }); } catch { /* ignore */ }
  }
  if (hoverKey) {
    try { map.setFeatureState({ source: "parcels", sourceLayer: "parcels", id: hoverKey }, { hover: true }); } catch { /* ignore */ }
    try { map.setFeatureState({ source: "parcels", sourceLayer: "centroids", id: hoverKey }, { hover: true }); } catch { /* ignore */ }
    try { map.setFeatureState({ source: "company", id: hoverKey }, { hover: true }); } catch { /* ignore */ }
  }
  if (selKey) {
    try { map.setFeatureState({ source: "parcels", sourceLayer: "parcels", id: selKey }, { selected: true }); } catch { /* ignore */ }
    try { map.setFeatureState({ source: "parcels", sourceLayer: "centroids", id: selKey }, { selected: true }); } catch { /* ignore */ }
    try { map.setFeatureState({ source: "company", id: selKey }, { selected: true }); } catch { /* ignore */ }
  }
  st._glHoverKey = hoverKey;
  st._glSelKeyState = selKey;
}

function mapLibreUpdateHud(st) {
  const scale = $(".mapScale", st.root);
  if (scale) {
    const pxPerFoot = mapPxPerFoot(st);
    const targets = [50, 100, 200, 500, 1000, 2000, 2640, 5280, 10560, 26400, 52800];
    let feet = targets[0];
    for (const t of targets) if (t * pxPerFoot <= 130) feet = t;
    const px = Math.max(36, Math.round(feet * pxPerFoot));
    const label = feet >= 5280 ? (feet / 5280) + " mi" : feet === 2640 ? "0.5 mi" : feet.toLocaleString() + " ft";
    const bar = $("span", scale);
    const text = $("small", scale);
    if (bar) bar.style.width = px + "px";
    if (text) text.textContent = label;
  }
  mapSyncZoomButtons(st);
}

function mapLibreFeaturePoint(feat) {
  const p = feat?.properties || {};
  return {
    parcel_id: p.parcel_id, county_slug: p.county_slug || "calvert", county: p.county,
    status: p.status || "none", address: p.address, lot: p.lot, block: p.block, section: p.section,
    documents: Number(p.documents) || 0, projects: Number(p.projects) || 0, acres: p.acres,
    subdivision_name: p.subdivision_name, lon: feat.geometry?.coordinates?.[0], lat: feat.geometry?.coordinates?.[1],
  };
}

function mapLibreBind(st) {
  const map = st.map;
  const canvas = map.getCanvas();
  canvas.setAttribute("aria-label", "Interactive Maryland parcel map");
  map.on("move", () => {
    mapReadCamera(st);
    mapLibreUpdateHud(st);
  });
  map.on("moveend", () => {
    mapReadCamera(st);
    mapScheduleViewport(st);
    mapLibreScheduleSync(st);
    mapScheduleMvtPrefetch(st);
  });
  map.on("sourcedata", ev => {
    if (ev.sourceId !== "parcels" || !ev.isSourceLoaded) return;
    if (!st.company.length || !st.showLots || st.zoom < LOT_MIN_ZOOM_LIBRE) return;
    if (st.glParcelTimer) return;
    st.glParcelTimer = setTimeout(() => {
      st.glParcelTimer = 0;
      st._glMvtTick = (st._glMvtTick || 0) + 1;
      mapLibreScheduleSync(st);
    }, 120);
  });
  let hoverRaf = 0;
  let lastMove = null;
  map.on("mousemove", e => {
    if (map.isMoving?.()) return;
    lastMove = e;
    if (hoverRaf) return;
    hoverRaf = requestAnimationFrame(() => {
      hoverRaf = 0;
      const ev = lastMove;
      if (!ev || mapState !== st) return;
      const layers = ["company-pts", "centroid-pts", "company-fill", "parcel-line"].filter(id => map.getLayer(id));
      const hits = layers.length ? map.queryRenderedFeatures(ev.point, { layers }) : [];
      const feat = hits.find(f => f.layer.id === "company-pts")
        || hits.find(f => f.layer.id === "centroid-pts")
        || hits.find(f => f.layer.id === "company-fill")
        || hits.find(f => f.layer.id === "parcel-line");
      let point = null;
      if (feat?.layer.id === "centroid-pts" || feat?.layer.id === "company-fill" || feat?.layer.id === "parcel-line") {
        point = st.company.find(p => parcelKey(p) === feat.properties.key)
          || { parcel_id: feat.properties.id, county_slug: feat.properties.county, status: feat.properties.status || "none", lon: ev.lngLat.lng, lat: ev.lngLat.lat };
      } else if (feat) {
        point = mapLibreFeaturePoint(feat);
      }
      if (parcelKey(point) !== parcelKey(st.hovered) && (point || st.hovered)) {
        st.hovered = point;
        canvas.style.cursor = point || hits.length ? "pointer" : "";
        mapLibreApplyFeatureState(st);
      }
      mapShowTooltip(st, point, ev.point.x, ev.point.y);
      mapScheduleHoverLookup(st, point, ev.point.x, ev.point.y);
    });
  });
  map.on("mouseleave", () => {
    if (hoverRaf) { cancelAnimationFrame(hoverRaf); hoverRaf = 0; }
    clearTimeout(st._hoverTimer);
    lastMove = null;
    st.hovered = null;
    mapShowTooltip(st, null);
    mapLibreApplyFeatureState(st);
  });
  map.on("click", e => {
    const company = map.getLayer("company-pts") ? map.queryRenderedFeatures(e.point, { layers: ["company-pts"] })[0] : null;
    if (company) return mapSelectAccount(st, company.properties.parcel_id, false, company.properties.county_slug || "");
    const centroid = map.getLayer("centroid-pts") ? map.queryRenderedFeatures(e.point, { layers: ["centroid-pts"] })[0] : null;
    if (centroid) return mapSelectAccount(st, centroid.properties.id, false, centroid.properties.county);
    const coFill = map.getLayer("company-fill") ? map.queryRenderedFeatures(e.point, { layers: ["company-fill"] })[0] : null;
    if (coFill) return mapSelectAccount(st, coFill.properties.id, false, coFill.properties.county);
    mapClickAtCoord(st, e.lngLat.lng, e.lngLat.lat);
  });
  map.on("error", ev => {
    const msg = String(ev?.error?.message || ev?.error || "");
    if (!msg) return;
    // Empty 204 parcel tiles are valid (water / no lots). Do not lock the source.
    if (/\b204\b/.test(msg) && (ev?.sourceId === "parcels" || /parcels/.test(msg))) return;
    st.failedTiles.set("gl/" + (ev?.sourceId || "map"), Date.now());
  });
}

async function mapClickAtCoord(st, lon, lat) {
  const maxFt = Math.max(120, Math.min(4000, Math.round(14 / mapPxPerFoot(st))));
  const params = new URLSearchParams({
    lat: lat.toFixed(6), lon: lon.toFixed(6), max_ft: String(maxFt),
    radius_ft: String(st.radiusFt), work_only: st.workOnly ? "1" : "0",
    counties: [...st.counties].join(",") || "calvert",
  });
  if (st.neighborCategory) params.set("category", st.neighborCategory);
  try {
    const sequence = ++st.selectionRequest;
    const data = await request("map/parcel?" + params);
    if (mapState !== st || st.selectionRequest !== sequence) return;
    parcelLink(st, data.parcel);
    st.selected = data;
    st.selectedShape = null;
    mapRenderInspector(st, data);
    mapRequestDraw(st);
    mapLoadSelectedShape(st, data.parcel.parcel_id, data.parcel.county_slug || "calvert");
  } catch {
    // Clicked empty water/open space; ignore silently.
  }
}

function mapLibreInit(st) {
  if (!window.maplibregl?.Map) throw new Error("MapLibre unavailable");
  window.maplibregl.setWorkerUrl?.(MAPLIBRE_WORKER);
  const floor = mapLibreMinZoomForBounds(st);
  st.minZoom = floor;
  st._glLoaded = false;
  st._glRasterOffline = mapRasterOffline(st);
  const initZoom = Math.max(floor, Math.min(st.maxZoom, st.zoom - 1));
  const map = new maplibregl.Map({
    container: st.canvas,
    style: mapLibreStyle(st),
    center: [st.centerLon, st.centerLat],
    zoom: initZoom,
    minZoom: floor,
    maxZoom: st.maxZoom,
    maxBounds: MAPLIBRE_BOUNDS,
    attributionControl: false,
    dragRotate: false,
    pitchWithRotate: false,
    touchPitch: false,
    fadeDuration: 80,
    renderWorldCopies: false,
  });
  st.map = map;
  mapLibreBind(st);
  map.on("load", () => {
    if (mapState !== st) return;
    st._glLoaded = true;
    mapLibreApplyMinZoom(st);
    mapLibreApplyBasemap(st);
    mapLibreSync(st);
    map.resize();
  });
}
