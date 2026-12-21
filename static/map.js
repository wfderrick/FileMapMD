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
  active: "Active project",
  previous: "Previous work",
  none: "No company records",
};
const TILE_SIZE = 256;
const MAX_TILE_CACHE = 260;
const METERS_TO_FEET = 3.2808399;
const MAP_ATTRIBUTION = {
  road: "© OpenStreetMap contributors",
  satellite: "Imagery © Esri, Maxar, Earthstar Geographics",
};

let mapState = null;

function mapDestroy() {
  if (!mapState) return;
  clearTimeout(mapState.fetchTimer);
  clearTimeout(mapState.searchTimer);
  window.removeEventListener("resize", mapState.onResize);
  mapState = null;
}

function mapPref(key, fallback) {
  try {
    const v = localStorage.getItem(key);
    return v === null ? fallback : v;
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
function latToWorldY(lat, zoom) {
  const clamped = Math.max(-85.05112878, Math.min(85.05112878, lat));
  const rad = (clamped * Math.PI) / 180;
  return ((1 - Math.log(Math.tan(Math.PI / 4 + rad / 2)) / Math.PI) / 2) * TILE_SIZE * Math.pow(2, zoom);
}
function worldXToLon(wx, zoom) {
  return (wx / (TILE_SIZE * Math.pow(2, zoom))) * 360 - 180;
}
function worldYToLat(wy, zoom) {
  const n = Math.PI - (2 * Math.PI * wy) / (TILE_SIZE * Math.pow(2, zoom));
  return (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
}
function mapPxPerFoot(st) {
  const metersPerPx = (156543.03392 * Math.cos((st.centerLat * Math.PI) / 180)) / Math.pow(2, st.zoom);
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
  const [minLon, maxLat] = mapUnproject(st, 0, 0);
  const [maxLon, minLat] = mapUnproject(st, st.width, st.height);
  return { minLat, maxLat, minLon, maxLon };
}

function mapFitBounds(st, bounds, pad = 0.08) {
  st.centerLat = (bounds.minLat + bounds.maxLat) / 2;
  st.centerLon = (bounds.minLon + bounds.maxLon) / 2;
  const xSpan = Math.max(0.001, lonToWorldX(bounds.maxLon, 0) - lonToWorldX(bounds.minLon, 0));
  const ySpan = Math.max(0.001, latToWorldY(bounds.minLat, 0) - latToWorldY(bounds.maxLat, 0));
  const zx = Math.log2((st.width * (1 - pad * 2)) / xSpan);
  const zy = Math.log2((st.height * (1 - pad * 2)) / ySpan);
  st.zoom = Math.max(st.minZoom, Math.min(st.maxZoom, Math.min(zx, zy)));
}

// --- Local cached tile loader (same-origin /api/map/tile/...) ---
function mapGetTile(st, layer, z, x, y) {
  const key = `${layer}/${z}/${x}/${y}`;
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
    st.offlineNotice = false;
    mapUpdateStatus(st);
    mapRequestDraw(st);
  };
  img.onerror = () => {
    record.failed = true;
    st.tiles.delete(key);
    st.failedTiles.set(key, Date.now());
    st.offlineNotice = true;
    mapUpdateStatus(st);
  };
  img.src = `${apiBase}map/tile/${layer}/${z}/${x}/${y}`;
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
      const dx = (tx * TILE_SIZE - cx) * scale + st.width / 2;
      const dy = (ty * TILE_SIZE - cy) * scale + st.height / 2;
      const tile = mapGetTile(st, layer, z, tx, ty);
      if (tile?.ready) {
        ctx.drawImage(tile.img, dx, dy, tilePx + 0.5, tilePx + 0.5);
      } else if (layer === "road" || layer === "satellite") {
        // Fallback to cached parent tile while zooming for smooth transitions.
        for (let dz = 1; dz <= 2 && z - dz >= 7; dz++) {
          const pz = z - dz;
          const ptx = tx >> dz, pty = ty >> dz;
          const parent = st.tiles.get(`${layer}/${pz}/${ptx}/${pty}`);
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
  if (st.raf) return;
  st.raf = requestAnimationFrame(() => {
    st.raf = 0;
    mapDraw(st);
  });
}

function mapUpdateStatus(st) {
  const attr = $(".mapAttribution", st.root);
  if (!attr) return;
  if (st.basemap === "plain") {
    attr.hidden = true;
    attr.textContent = "";
  } else if (st.offlineNotice) {
    attr.hidden = false;
    attr.textContent = "Imagery unavailable offline — showing local parcels";
  } else {
    attr.hidden = false;
    attr.textContent = MAP_ATTRIBUTION[st.basemap] || "";
  }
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
  ctx.fillStyle = "rgba(255, 255, 255, 0.92)";
  ctx.strokeStyle = "#d5e1e1";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.roundRect(bx, by, boxW, boxH, 7);
  ctx.fill();
  ctx.stroke();
  ctx.strokeStyle = "#163e38";
  ctx.lineWidth = 1.6;
  const lineY = by + 16;
  ctx.beginPath();
  ctx.moveTo(bx + 9, lineY - 4);
  ctx.lineTo(bx + 9, lineY);
  ctx.lineTo(bx + 9 + px, lineY);
  ctx.lineTo(bx + 9 + px, lineY - 4);
  ctx.stroke();
  ctx.fillStyle = "#162f31";
  ctx.textBaseline = "middle";
  ctx.fillText(label, bx + 16 + px, by + boxH / 2 + 0.5);
  ctx.restore();
}

function mapDrawLabel(ctx, text, x, y, onDark) {
  ctx.font = "600 11.5px Segoe UI, system-ui, sans-serif";
  ctx.lineWidth = 3;
  ctx.lineJoin = "round";
  ctx.strokeStyle = onDark ? "rgba(16, 30, 32, 0.85)" : "rgba(255, 255, 255, 0.92)";
  ctx.strokeText(text, x, y);
  ctx.fillStyle = onDark ? "#ffffff" : "#162f31";
  ctx.fillText(text, x, y);
}

function mapDraw(st) {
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
  ctx.fillStyle = isSat ? "#1c2e33" : "#eef4f4";
  ctx.fillRect(0, 0, w, h);

  const bounds = mapViewBounds(st);

  // Basemap tiles or plain offline graticule
  if (st.basemap === "plain") {
    const span = Math.max(bounds.maxLat - bounds.minLat, 0.0005);
    const step = span > 0.3 ? 0.1 : span > 0.12 ? 0.05 : span > 0.04 ? 0.01 : span > 0.015 ? 0.005 : 0.001;
    ctx.strokeStyle = "#dfe9e9";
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

  // Optional neighbor search radius ring around selected parcel
  if (st.selected) {
    const [sx, sy] = mapProject(st, st.selected.parcel.lon, st.selected.parcel.lat);
    const radiusPx = st.radiusFt * mapPxPerFoot(st);
    if (radiusPx > 4 && radiusPx < 4000) {
      ctx.save();
      ctx.fillStyle = isSat ? "rgba(74, 222, 180, 0.14)" : "rgba(8, 120, 95, 0.08)";
      ctx.strokeStyle = isSat ? "rgba(110, 240, 200, 0.92)" : "rgba(8, 120, 95, 0.65)";
      ctx.lineWidth = isSat ? 2 : 1.6;
      ctx.setLineDash([6, 5]);
      ctx.beginPath();
      ctx.arc(sx, sy, radiusPx, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      ctx.restore();
    }
  }

  // Fast background render of all 43k+ Calvert County parcels
  const showBg = !st.category && (!st.status || st.status === "none");
  if (showBg && st.bg && st.bg.length) {
    const dotSize = st.zoom >= 17 ? 5 : st.zoom >= 15 ? 3.8 : st.zoom >= 13 ? 2.6 : st.zoom >= 11 ? 2.0 : 1.5;
    const half = dotSize / 2;
    const cx = lonToWorldX(st.centerLon, st.zoom);
    const cy = latToWorldY(st.centerLat, st.zoom);
    const worldScale = TILE_SIZE * Math.pow(2, st.zoom);
    const padLat = 0.005, padLon = 0.005;

    if (isSat) {
      ctx.fillStyle = st.status === "none" ? "rgba(255, 255, 255, 0.9)" : "rgba(220, 250, 245, 0.68)";
    } else if (isRoad) {
      ctx.fillStyle = st.status === "none" ? "rgba(38, 62, 68, 0.78)" : "rgba(30, 82, 74, 0.42)";
    } else {
      ctx.fillStyle = st.status === "none" ? "#7e939a" : "rgba(128, 149, 156, 0.52)";
    }

    ctx.beginPath();
    for (let i = 0; i < st.bg.length; i += 2) {
      const lon = st.bg[i], lat = st.bg[i + 1];
      if (lon < bounds.minLon - padLon || lon > bounds.maxLon + padLon ||
          lat < bounds.minLat - padLat || lat > bounds.maxLat + padLat) continue;
      const x = ((lon + 180) / 360) * worldScale - cx + w / 2;
      const rad = (lat * Math.PI) / 180;
      const y = ((1 - Math.log(Math.tan(Math.PI / 4 + rad / 2)) / Math.PI) / 2) * worldScale - cy + h / 2;
      ctx.rect(x - half, y - half, dotSize, dotSize);
    }
    ctx.fill();
  }

  // Neighbor connector lines
  if (st.selected && st.selected.neighbors?.length) {
    const [sx, sy] = mapProject(st, st.selected.parcel.lon, st.selected.parcel.lat);
    ctx.save();
    ctx.strokeStyle = isSat ? "rgba(255, 255, 255, 0.4)" : "rgba(22, 47, 49, 0.22)";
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
      ctx.strokeStyle = isSat ? "#122124" : "white";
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
    const isSel = st.selected?.parcel.parcel_id === p.parcel_id;
    const isHov = st.hovered?.parcel_id === p.parcel_id;
    const r = isSel ? radius + 3.5 : isHov ? radius + 2 : radius;
    ctx.beginPath();
    ctx.arc(x, y, r + 2.2, 0, Math.PI * 2);
    ctx.fillStyle = isSel ? (isSat ? "rgba(255,255,255,0.55)" : "rgba(22,47,49,0.28)") : "rgba(255,255,255,0.95)";
    ctx.fill();
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fillStyle = MAP_COLORS[p.status] || MAP_COLORS.none;
    ctx.fill();
    if (isSel || isHov) {
      ctx.strokeStyle = isSat ? "#ffffff" : "#162f31";
      ctx.lineWidth = 2;
      ctx.stroke();
    }
    if (st.zoom >= 15.2 && p.address) {
      mapDrawLabel(ctx, p.address, x + r + 5, y + 4, isSat);
    }
  }

  // Selected public (gray) parcel pin
  if (st.selected && st.selected.status === "none") {
    const [x, y] = mapProject(st, st.selected.parcel.lon, st.selected.parcel.lat);
    ctx.beginPath();
    ctx.arc(x, y, 9, 0, Math.PI * 2);
    ctx.fillStyle = isSat ? "rgba(255,255,255,0.45)" : "rgba(22, 47, 49, 0.2)";
    ctx.fill();
    ctx.beginPath();
    ctx.arc(x, y, 6, 0, Math.PI * 2);
    ctx.fillStyle = "#162f31";
    ctx.fill();
    ctx.strokeStyle = "white";
    ctx.lineWidth = 2;
    ctx.stroke();
  }

  // Hovered public parcel highlight
  if (st.hovered && st.hovered.status === "none") {
    const [x, y] = mapProject(st, st.hovered.lon, st.hovered.lat);
    ctx.beginPath();
    ctx.arc(x, y, 5.5, 0, Math.PI * 2);
    ctx.fillStyle = isSat ? "#4fd1b5" : "#2d4c52";
    ctx.fill();
    ctx.strokeStyle = isSat ? "#122124" : "white";
    ctx.lineWidth = 1.6;
    ctx.stroke();
  }

  // Compass / north arrow (top-right inside canvas)
  ctx.save();
  ctx.translate(w - 30, 32);
  ctx.fillStyle = "rgba(255,255,255,0.9)";
  ctx.strokeStyle = "#d0dddd";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.arc(0, 0, 16, 0, Math.PI * 2);
  ctx.fill();
  ctx.stroke();
  ctx.fillStyle = "#163e38";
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
}

function mapFindHit(st, px, py) {
  const threshold = 11;
  let best = null, bestDist = threshold * threshold;
  const searchList = [...st.company, ...st.publicPoints];
  for (const p of searchList) {
    const [x, y] = mapProject(st, p.lon, p.lat);
    const dx = x - px, dy = y - py;
    const d2 = dx * dx + dy * dy;
    const bias = p.status !== "none" ? d2 * 0.55 : d2;
    if (d2 <= threshold * threshold && bias < bestDist) {
      bestDist = bias;
      best = p;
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
    <small>${esc([point.parcel_id, lot, meta].filter(Boolean).join(" · "))}</small>`;
  tip.hidden = false;
  const left = Math.min(Math.max(12, px + 14), st.width - 250);
  const top = Math.max(12, py - 56);
  tip.style.left = left + "px";
  tip.style.top = top + "px";
}

async function mapFetchViewport(st) {
  if (!st || !st.canvas?.isConnected) return;
  const bounds = mapViewBounds(st);
  const params = new URLSearchParams({
    minLat: Math.max(37.01, bounds.minLat).toFixed(5),
    maxLat: Math.min(40.99, bounds.maxLat).toFixed(5),
    minLon: Math.max(-79.99, bounds.minLon).toFixed(5),
    maxLon: Math.min(-74.01, bounds.maxLon).toFixed(5),
    include_public: st.zoom >= 12.2 ? "1" : "0",
  });
  if (st.status) params.set("status", st.status);
  if (st.category) params.set("category", st.category);
  const req = ++st.viewportReq;
  try {
    const data = await request("map/viewport?" + params);
    if (!mapState || req !== st.viewportReq) return;
    st.company = data.items;
    st.publicPoints = data.public;
    mapRequestDraw(st);
  } catch (err) {
    if (mapState && req === st.viewportReq) toast(err.message);
  }
}

function mapScheduleViewport(st) {
  clearTimeout(st.fetchTimer);
  st.fetchTimer = setTimeout(() => mapFetchViewport(st), 120);
}

function mapRenderInspector(st, data) {
  const panel = $(".mapInspector", st.root);
  if (!panel) return;
  if (!data) {
    panel.innerHTML = `<div class="mapInspectorEmpty">
      <span class="tile">${icon("pin")}</span>
      <h3>Select a parcel</h3>
      <p>Click any parcel on the map to inspect its county record, company documents, pending matches, and neighboring properties.</p>
      <p class="mapTipText">Tip: Switch between <b>Plain</b>, <b>Road</b>, and <b>Satellite</b> views at the top-left of the map. Imagery caches locally once viewed.</p>
    </div>`;
    return;
  }
  const p = data.parcel;
  const s = data.summary || {};
  const cats = s.categories || {};
  const lotLine = [["Lot", p.lot], ["Block", p.block], ["Section", p.section], ["Plat", p.plat]]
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

  const propsHtml = data.properties?.length
    ? data.properties.map(cp => `<a class="countyCompany" href="#property/${cp.id}"><span>
        <strong>${esc(cp.address || cp.parcel_id)}</strong>
        <small>${esc([cp.owner, cp.parcel_id].filter(Boolean).join(" · "))}</small></span>${icon("right")}</a>`).join("")
    : (!data.demo
        ? `<button type="button" class="primary mapAddBtn" data-map-add>${icon("plus")}Add to properties</button>`
        : `<p class="mapMuted">No company property record linked to this fictional parcel.</p>`);

  const docsHtml = data.documents?.length
    ? `<div class="mapDocs">${data.documents.map(d => `<button type="button" class="mapDocRow" data-doc="${d.id}">
        <span class="mapDocBadge">${esc(d.format)}</span>
        <span class="mapDocText"><strong>${esc(d.title)}</strong>
          <small>${esc([d.category, d.project_number, d.revision && "Rev " + d.revision, d.doc_date && fmtDate(d.doc_date)].filter(Boolean).join(" · "))}</small></span>
        ${d.missing ? '<span class="missing">Missing</span>' : icon("right")}
      </button>`).join("")}</div>`
    : `<p class="mapMuted">No company documents on file for this parcel yet.</p>`;

  const neighborsHtml = data.neighbors?.length
    ? `<div class="mapNeighbors">${data.neighbors.map(n => `<button type="button" class="mapNeighbor" data-neighbor="${esc(n.parcel_id)}">
        <i class="dot-${esc(n.status || "none")}"></i>
        <span><strong>${esc(n.address || "Parcel " + n.parcel_id)}</strong>
          <small>${esc([n.distance_label, n.lot && "Lot " + n.lot, n.documents ? plural(n.documents, "file") : "", n.has_boundary ? "Boundary survey" : "", n.cad ? "CAD" : ""].filter(Boolean).join(" · "))}</small></span>
        ${icon("right")}
      </button>`).join("")}</div>`
    : `<p class="mapMuted">No matching parcels within ${Math.round(data.radius_ft).toLocaleString()} ft.</p>`;

  panel.innerHTML = `<div class="mapInspectorInner">
    <div class="mapInspectorTop">
      <span class="mapStatusPill"><i class="dot-${esc(data.status || "none")}"></i>${esc(data.status_label)}</span>
      <button type="button" class="icon" data-map-close aria-label="Close parcel details">${icon("x")}</button>
    </div>
    <h2>${esc(p.address || "Parcel " + p.parcel_id)}</h2>
    <p class="mapSub">${esc([p.city, p.state, p.zip].filter(Boolean).join(" "))}</p>
    ${reviewBox}
    ${pendingBox}
    <div class="mapMeta">${pairs([
      ["Tax account", p.parcel_id],
      ["Plat details", lotLine || "—"],
      ["Land area", p.acres ? p.acres + " acres" : "—"],
      ["Coordinates", mapFormatCoord(p.lat, "N", "S") + ", " + mapFormatCoord(p.lon, "E", "W")],
    ])}</div>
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

  $("[data-map-close]", panel).onclick = () => {
    st.selected = null;
    mapRenderInspector(st, null);
    mapRequestDraw(st);
  };
  $("[data-radius]", panel).onchange = e => {
    st.radiusFt = Number(e.target.value);
    mapSelectAccount(st, p.parcel_id, false);
  };
  $("[data-work-only]", panel).onchange = e => {
    st.workOnly = e.target.checked;
    mapSelectAccount(st, p.parcel_id, false);
  };
  $("[data-boundary-only]", panel).onchange = e => {
    st.neighborCategory = e.target.checked ? "Boundary survey" : "";
    mapSelectAccount(st, p.parcel_id, false);
  };
  $$("[data-neighbor]", panel).forEach(btn => {
    btn.onclick = () => mapSelectAccount(st, btn.dataset.neighbor, true);
  });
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
            account: p.parcel_id, refreshed: data.refreshed, subdivision: form.subdivision
          });
          location.hash = "#property/" + saved.id;
          toast("Property added");
        });
    };
  }
}

async function mapSelectAccount(st, account, panTo = true) {
  if (!st || !account) return;
  const params = new URLSearchParams({
    account,
    radius_ft: String(st.radiusFt),
    work_only: st.workOnly ? "1" : "0",
  });
  if (st.neighborCategory) params.set("category", st.neighborCategory);
  try {
    const data = await request("map/parcel?" + params);
    if (!mapState) return;
    st.selected = data;
    if (panTo) {
      st.centerLat = data.parcel.lat;
      st.centerLon = data.parcel.lon;
      if (st.zoom < 15.6) st.zoom = 16.2;
      mapScheduleViewport(st);
    }
    mapRenderInspector(st, data);
    mapRequestDraw(st);
  } catch (err) {
    toast(err.message);
  }
}

async function mapClickAt(st, px, py) {
  const hit = mapFindHit(st, px, py);
  if (hit) {
    return mapSelectAccount(st, hit.parcel_id, false);
  }
  const [lon, lat] = mapUnproject(st, px, py);
  const maxFt = Math.max(120, Math.min(4000, Math.round(14 / mapPxPerFoot(st))));
  const params = new URLSearchParams({
    lat: lat.toFixed(6), lon: lon.toFixed(6), max_ft: String(maxFt),
    radius_ft: String(st.radiusFt), work_only: st.workOnly ? "1" : "0",
  });
  if (st.neighborCategory) params.set("category", st.neighborCategory);
  try {
    const data = await request("map/parcel?" + params);
    if (!mapState) return;
    st.selected = data;
    mapRenderInspector(st, data);
    mapRequestDraw(st);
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
      st.centerLat = Math.max(36.8, Math.min(41.2, worldYToLat(startWY - dy, st.zoom)));
      mapShowTooltip(st, null);
      mapRequestDraw(st);
      return;
    }
    const hit = mapFindHit(st, px, py);
    if (hit !== st.hovered) {
      st.hovered = hit;
      canvas.style.cursor = hit ? "pointer" : "grab";
      mapRequestDraw(st);
    }
    mapShowTooltip(st, hit, px, py);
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
    st.zoom = Math.max(st.minZoom, Math.min(st.maxZoom, st.zoom + delta));
    const [lonAfter, latAfter] = mapUnproject(st, px, py);
    st.centerLon += lonBefore - lonAfter;
    st.centerLat = Math.max(36.8, Math.min(41.2, st.centerLat + (latBefore - latAfter)));
    mapRequestDraw(st);
    mapScheduleViewport(st);
  }, { passive: false });
  canvas.addEventListener("dblclick", e => {
    const rect = canvas.getBoundingClientRect();
    const [lon, lat] = mapUnproject(st, e.clientX - rect.left, e.clientY - rect.top);
    st.centerLon = lon;
    st.centerLat = lat;
    st.zoom = Math.min(st.maxZoom, st.zoom + 1.2);
    mapRequestDraw(st);
    mapScheduleViewport(st);
  });
}

async function mapPage(container, initialAccount = "") {
  mapDestroy();
  const current = requestId;
  container.innerHTML = `<div class="mapLoading"><p>Loading parcel map…</p></div>`;
  let summary;
  try {
    summary = await request("map/summary");
  } catch (err) {
    if (current === requestId) renderError(err);
    return;
  }
  if (current !== requestId || !container.isConnected) return;
  if (!summary.available) {
    container.innerHTML = `<div class="empty"><span class="tile">${icon("map")}</span>
      <h2>Download the Calvert County directory first</h2>
      <p>The interactive map plots local Maryland Open Data parcel coordinates alongside your company records. Search and mapping stay completely offline once downloaded.</p>
      <div class="buttons">
        <a class="primary" href="#calvert">Open Calvert directory</a>
        <a class="secondary" href="/demo/#map">Explore sample map ${icon("right")}</a>
      </div></div>`;
    return;
  }

  const savedLayer = mapPref("sitefile_map_layer", "road");
  const initialLayer = ["plain", "road", "satellite"].includes(savedLayer) ? savedLayer : "road";
  const initialLabels = mapPref("sitefile_map_labels", "1") !== "0";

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
      ${demo ? `<span class="mapDemoBadge">${icon("sample")}Fictional sample parcels</span>` :
        `<a class="secondary mapDemoLink" href="/demo/#map">Try sample map</a>`}
    </div>
    <div class="mapLegend" role="group" aria-label="Filter parcels by status">
      ${legendButtons}
      <span class="mapTotal">${summary.total.toLocaleString()} parcels · Active = docs within ${summary.active_days} days</span>
    </div>
    <div class="mapWorkspace">
      <div class="mapStage">
        <canvas class="mapCanvas" aria-label="Interactive Calvert County parcel map"></canvas>
        <div class="mapLayers" role="group" aria-label="Map background">
          <div class="mapLayerSwitch">
            ${[["plain", "Plain"], ["road", "Road"], ["satellite", "Satellite"]]
              .map(([k, label]) => `<button type="button" data-basemap="${k}" aria-pressed="${initialLayer === k}">${label}</button>`).join("")}
          </div>
          <label class="mapLabelsToggle" ${initialLayer === "satellite" ? "" : "hidden"}>
            <input type="checkbox" data-map-labels ${initialLabels ? "checked" : ""}>Labels
          </label>
        </div>
        <div class="mapTip" hidden></div>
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
    hovered: null,
    status: "",
    category: "",
    radiusFt: 1000,
    workOnly: false,
    neighborCategory: "",
    basemap: initialLayer,
    showLabels: initialLabels,
    tiles: new Map(),
    failedTiles: new Map(),
    offlineNotice: false,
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
    viewportReq: 0,
    onResize: null,
  };
  mapState = st;
  mapFitBounds(st, summary.bounds, 0.06);
  st.minZoom = Math.max(8.0, Math.min(st.zoom - 1.2, 9.5));

  st.onResize = () => {
    if (!stage.isConnected) return;
    st.width = Math.max(300, stage.clientWidth);
    st.height = Math.max(360, stage.clientHeight);
    mapRequestDraw(st);
  };
  window.addEventListener("resize", st.onResize);

  mapUpdateStatus(st);
  mapRenderInspector(st, null);
  mapBindCanvas(st);
  mapDraw(st);

  // Basemap switcher (Plain / Road / Satellite + Labels)
  const labelsWrap = $(".mapLabelsToggle", container);
  $$("[data-basemap]", container).forEach(btn => {
    btn.onclick = () => {
      const next = btn.dataset.basemap;
      st.basemap = next;
      st.offlineNotice = false;
      mapSetPref("sitefile_map_layer", next);
      $$("[data-basemap]", container).forEach(b =>
        b.setAttribute("aria-pressed", String(b.dataset.basemap === next)));
      labelsWrap.hidden = next !== "satellite";
      mapUpdateStatus(st);
      mapRequestDraw(st);
    };
  });
  $("[data-map-labels]", container).onchange = e => {
    st.showLabels = e.target.checked;
    mapSetPref("sitefile_map_labels", st.showLabels ? "1" : "0");
    mapRequestDraw(st);
  };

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
  };

  $$("[data-zoom]", container).forEach(btn => {
    btn.onclick = () => {
      const mode = btn.dataset.zoom;
      if (mode === "in") st.zoom = Math.min(st.maxZoom, st.zoom + 0.9);
      else if (mode === "out") st.zoom = Math.max(st.minZoom, st.zoom - 0.9);
      else mapFitBounds(st, st.bounds, 0.06);
      mapRequestDraw(st);
      mapScheduleViewport(st);
    };
  });

  // Search box autocomplete / jump to parcel
  const qInput = $("#mapQuery", container);
  const drop = $(".mapSearchDrop", container);
  qInput.oninput = () => {
    clearTimeout(st.searchTimer);
    const val = qInput.value.trim();
    if (val.length < 2) {
      drop.hidden = true;
      return;
    }
    st.searchTimer = setTimeout(async () => {
      try {
        const res = await request("map/viewport?q=" + encodeURIComponent(val));
        if (!mapState || qInput.value.trim() !== val) return;
        const hits = [...res.items, ...res.public].slice(0, 12);
        if (!hits.length) {
          drop.innerHTML = `<div class="mapDropEmpty">No matching parcels found.</div>`;
        } else {
          drop.innerHTML = hits.map(p => `<button type="button" data-jump="${esc(p.parcel_id)}">
            <i class="dot-${esc(p.status || "none")}"></i>
            <span><strong>${esc(p.address || "Parcel " + p.parcel_id)}</strong>
            <small>${esc([p.parcel_id, p.city, p.lot && "Lot " + p.lot, p.documents ? plural(p.documents, "file") : ""].filter(Boolean).join(" · "))}</small></span>
          </button>`).join("");
          $$("[data-jump]", drop).forEach(btn => {
            btn.onclick = () => {
              drop.hidden = true;
              mapSelectAccount(st, btn.dataset.jump, true);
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
    if (e.key === "Enter") {
      const first = $("[data-jump]", drop);
      if (first) {
        e.preventDefault();
        drop.hidden = true;
        mapSelectAccount(st, first.dataset.jump, true);
      }
    }
  };
  qInput.onblur = () => setTimeout(() => { if (drop) drop.hidden = true; }, 180);

  // Load binary background coordinates once (all 43,215 real parcels in ~338 KB)
  try {
    const res = await fetch(apiBase + "map/background");
    if (res.ok && mapState === st) {
      const buf = await res.arrayBuffer();
      st.bg = new Float32Array(buf);
      mapRequestDraw(st);
    }
  } catch { /* non-fatal; viewport points still render */ }

  await mapFetchViewport(st);
  if (initialAccount && mapState === st) {
    await mapSelectAccount(st, initialAccount, true);
  }
}
