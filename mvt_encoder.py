"""Minimal pure-Python Mapbox Vector Tile (MVT v2.1) encoder for parcel layers."""
from __future__ import annotations

import math

EXTENT = 4096
CLIP_BUFFER = 64


def _varint(value: int) -> bytes:
    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value & 0x7F)
    return bytes(out)


def _varint_into(buf: bytearray, value: int) -> None:
    while value >= 0x80:
        buf.append((value & 0x7F) | 0x80)
        value >>= 7
    buf.append(value & 0x7F)


def _zigzag_into(buf: bytearray, value: int) -> None:
    zz = (value << 1) if value >= 0 else ((-value << 1) - 1)
    _varint_into(buf, zz)


def _field_bytes(field_num: int, payload: bytes | bytearray) -> bytes:
    return _varint((field_num << 3) | 2) + _varint(len(payload)) + bytes(payload)


def _field_varint(field_num: int, value: int) -> bytes:
    return _varint((field_num << 3) | 0) + _varint(value)


def _clip_edge(pts: list[tuple[float, float]], inside, intersect) -> list[tuple[float, float]]:
    if not pts:
        return []
    out: list[tuple[float, float]] = []
    prev = pts[-1]
    prev_in = inside(prev)
    for curr in pts:
        curr_in = inside(curr)
        if curr_in:
            if not prev_in:
                out.append(intersect(prev, curr))
            out.append(curr)
        elif prev_in:
            out.append(intersect(prev, curr))
        prev = curr
        prev_in = curr_in
    return out


def _clip_ring(pts: list[tuple[float, float]], min_v: int, max_v: int) -> list[tuple[float, float]]:
    """Clip a closed ring (without repeating the last point) to [min_v, max_v]^2."""
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    if max(xs) < min_v or min(xs) > max_v or max(ys) < min_v or min(ys) > max_v:
        return []
    if min(xs) >= min_v and max(xs) <= max_v and min(ys) >= min_v and max(ys) <= max_v:
        return pts

    def _lerp_x(a, b, bx):
        dx = b[0] - a[0]
        if dx == 0:
            return (bx, a[1])
        return (bx, a[1] + (b[1] - a[1]) * (bx - a[0]) / dx)

    def _lerp_y(a, b, by):
        dy = b[1] - a[1]
        if dy == 0:
            return (a[0], by)
        return (a[0] + (b[0] - a[0]) * (by - a[1]) / dy, by)

    pts = _clip_edge(pts, lambda p: p[0] >= min_v, lambda a, b: _lerp_x(a, b, min_v))
    pts = _clip_edge(pts, lambda p: p[0] <= max_v, lambda a, b: _lerp_x(a, b, max_v))
    pts = _clip_edge(pts, lambda p: p[1] >= min_v, lambda a, b: _lerp_y(a, b, min_v))
    pts = _clip_edge(pts, lambda p: p[1] <= max_v, lambda a, b: _lerp_y(a, b, max_v))
    return pts


def _lonlat(pt) -> tuple[float, float] | None:
    """Return a finite lon/lat pair from a 2D or 3D coordinate, or None if unusable."""
    try:
        lon = float(pt[0])
        lat = float(pt[1])
    except (TypeError, ValueError, IndexError):
        return None
    if not math.isfinite(lon) or not math.isfinite(lat):
        return None
    return lon, lat


def _project_ring(ring, n: int, x: int, y: int, extent: int) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    pi = math.pi
    quarter_pi = pi * 0.25
    deg_to_rad = pi / 180.0
    inv_pi = 1.0 / pi
    log = math.log
    tan = math.tan
    for raw in ring or ():
        parsed = _lonlat(raw)
        if parsed is None:
            continue
        lon, lat = parsed
        px = (((lon + 180.0) / 360.0) * n - x) * extent
        if lat > 85.05112878:
            lat = 85.05112878
        elif lat < -85.05112878:
            lat = -85.05112878
        my = (1.0 - log(tan(quarter_pi + lat * deg_to_rad * 0.5)) * inv_pi) * 0.5
        py = (my * n - y) * extent
        pts.append((px, py))
    # Strip trailing duplicate vertex before clipping.
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    return pts


def _point_in_ring(x: float, y: float, pts: list[tuple[float, float]]) -> bool:
    inside = False
    px_prev, py_prev = pts[-1]
    for px, py in pts:
        if (py > y) != (py_prev > y):
            denom = (py_prev - py) or 1e-12
            if x < (px_prev - px) * (y - py) / denom + px:
                inside = not inside
        px_prev, py_prev = px, py
    return inside


def _inside_parcel(x, y, exterior, holes) -> bool:
    return _point_in_ring(x, y, exterior) and not any(_point_in_ring(x, y, hole) for hole in holes)


def _scanline_interior(
    exterior: list[tuple[float, float]],
    holes: list[list[tuple[float, float]]],
    extent: int | None = None,
) -> tuple[float, float] | None:
    ys = [p[1] for p in exterior]
    min_y, max_y = min(ys), max(ys)
    if extent is not None:
        min_y = max(min_y, 0.0)
        max_y = min(max_y, float(extent))
    if max_y - min_y < 1e-6:
        return None
    best = None
    best_width = -1.0
    rings = [exterior, *holes]
    for frac in (0.5, 0.35, 0.65, 0.2, 0.8, 0.42, 0.58, 0.1, 0.9):
        y = min_y + (max_y - min_y) * frac
        hits: list[float] = []
        for ring in rings:
            px_prev, py_prev = ring[-1]
            for px, py in ring:
                if (py > y) != (py_prev > y):
                    denom = (py_prev - py) or 1e-12
                    hits.append((px_prev - px) * (y - py) / denom + px)
                px_prev, py_prev = px, py
        hits.sort()
        for left, right in zip(hits[0::2], hits[1::2]):
            if extent is not None:
                left = max(left, 0.0)
                right = min(right, float(extent))
            width = right - left
            if width <= 1e-6:
                continue
            mid = (left + right) * 0.5
            if width > best_width and _inside_parcel(mid, y, exterior, holes):
                best_width = width
                best = (mid, y)
    return best


def _interior_centroid(
    exterior: list[tuple[float, float]],
    holes: list[list[tuple[float, float]]],
    extent: int | None = None,
) -> tuple[float, float] | None:
    """Return a point inside the exterior and outside every hole."""
    if len(exterior) < 3:
        return None

    def usable(point):
        if point is None:
            return False
        x, y = point
        if extent is not None and not (0 <= x < extent and 0 <= y < extent):
            return False
        return _inside_parcel(x, y, exterior, holes)

    cx, cy, abs_a2 = _ring_centroid(exterior)
    if abs_a2 > 0 and usable((cx, cy)):
        return cx, cy
    xs = [p[0] for p in exterior]
    ys = [p[1] for p in exterior]
    bbox = ((min(xs) + max(xs)) * 0.5, (min(ys) + max(ys)) * 0.5)
    if usable(bbox):
        return bbox
    if extent is not None:
        tile_mid = (extent * 0.5, extent * 0.5)
        if usable(tile_mid):
            return tile_mid
    found = _scanline_interior(exterior, holes, extent)
    if usable(found):
        return found
    return _scanline_interior(exterior, holes, None)


def _ring_centroid(pts: list[tuple[float, float]]) -> tuple[float, float, float]:
    """Return (cx, cy, abs_area2) using the shoelace centroid formula."""
    if len(pts) < 3:
        return 0.0, 0.0, 0.0
    area2 = 0.0
    cx6 = 0.0
    cy6 = 0.0
    px_prev, py_prev = pts[-1]
    for px, py in pts:
        cross = px_prev * py - px * py_prev
        area2 += cross
        cx6 += (px_prev + px) * cross
        cy6 += (py_prev + py) * cross
        px_prev, py_prev = px, py
    abs_a2 = abs(area2)
    if abs_a2 < 1e-6:
        inv = 1.0 / len(pts)
        return sum(p[0] for p in pts) * inv, sum(p[1] for p in pts) * inv, 0.0
    factor = 1.0 / (3.0 * area2)
    return cx6 * factor, cy6 * factor, abs_a2


def _encode_polygon_and_centroid(
    rings, z: int, x: int, y: int, extent: int, clip_buf: int, min_area: int, holes=()
) -> tuple[bytes, tuple[int, int] | None]:
    """Encode polygon rings as MVT v2.1 commands and return its unclipped centroid if inside tile."""
    n = 1 << z
    min_v = -clip_buf
    max_v = extent + clip_buf
    geom = bytearray()
    cur_x = 0
    cur_y = 0
    has_ring = False
    best_centroid: tuple[float, float] | None = None
    best_area = -1.0

    exterior_visible = False
    hole_set = set(holes or ())
    current_exterior: list[tuple[float, float]] | None = None
    current_holes: list[list[tuple[float, float]]] = []
    current_area = -1.0

    def _consider_part():
        nonlocal best_centroid, best_area
        if not current_exterior or current_area <= best_area:
            return
        point = _interior_centroid(current_exterior, current_holes, extent)
        if point is None:
            return
        best_area = current_area
        best_centroid = point

    for index, raw_ring in enumerate(rings):
        interior = index in hole_set
        if interior and not exterior_visible:
            if current_exterior is not None and len(raw_ring) >= 3:
                hole_proj = _project_ring(raw_ring, n, x, y, extent)
                if len(hole_proj) >= 3:
                    current_holes.append(hole_proj)
            continue
        if not interior:
            _consider_part()
            exterior_visible = False
            current_exterior = None
            current_holes = []
            current_area = -1.0
        if len(raw_ring) < 3:
            continue
        proj = _project_ring(raw_ring, n, x, y, extent)
        if len(proj) < 3:
            continue
        _cx, _cy, abs_a2 = _ring_centroid(proj)
        if interior:
            current_holes.append(proj)
        else:
            current_exterior = proj
            current_area = abs_a2

        pts = _clip_ring(proj, min_v, max_v)
        if len(pts) < 3:
            continue

        # Quantize to integers and drop consecutive duplicates.
        int_pts: list[tuple[int, int]] = []
        last_pt = None
        for fx, fy in pts:
            ip = (int(round(fx)), int(round(fy)))
            if ip != last_pt:
                int_pts.append(ip)
                last_pt = ip
        if len(int_pts) > 1 and int_pts[0] == int_pts[-1]:
            int_pts.pop()
        if len(int_pts) < 3:
            continue

        # MVT v2.1, y-down tile space: exterior rings clockwise (area2 > 0),
        # interior rings counter-clockwise (area2 < 0). MapLibre drops inverted fills.
        area2 = 0
        px_prev, py_prev = int_pts[-1]
        for px, py in int_pts:
            area2 += px_prev * py - px * py_prev
            px_prev, py_prev = px, py
        if abs(area2) < min_area * 2:
            continue
        if (area2 < 0) != interior:
            int_pts.reverse()
        if not interior:
            exterior_visible = True

        # MoveTo(first), LineTo(rest), ClosePath
        x0, y0 = int_pts[0]
        _varint_into(geom, 9)  # MoveTo count=1 -> (1<<3)|1
        _zigzag_into(geom, x0 - cur_x)
        _zigzag_into(geom, y0 - cur_y)
        cur_x, cur_y = x0, y0

        count = len(int_pts) - 1
        _varint_into(geom, (count << 3) | 2)  # LineTo count
        for px, py in int_pts[1:]:
            _zigzag_into(geom, px - cur_x)
            _zigzag_into(geom, py - cur_y)
            cur_x, cur_y = px, py
        _varint_into(geom, 15)  # ClosePath count=1 -> (1<<3)|7
        has_ring = True

    _consider_part()

    centroid_pt: tuple[int, int] | None = None
    if best_centroid is not None:
        icx = int(math.floor(best_centroid[0]))
        icy = int(math.floor(best_centroid[1]))
        if 0 <= icx < extent and 0 <= icy < extent:
            centroid_pt = (icx, icy)

    return (bytes(geom) if has_ring else b""), centroid_pt


def _encode_layer(name: str, features: bytearray, keys: tuple[str, ...], values: list[str], extent: int) -> bytes:
    layer = bytearray()
    layer.extend(_field_varint(15, 2))  # version = 2
    layer.extend(_field_bytes(1, name.encode("utf-8")))
    layer.extend(features)
    for k in keys:
        layer.extend(_field_bytes(3, k.encode("utf-8")))
    for v in values:
        layer.extend(_field_bytes(4, _field_bytes(1, v.encode("utf-8"))))
    layer.extend(_field_varint(5, extent))
    return _field_bytes(3, layer)


def encode_parcels_tile(
    items: list[dict],
    z: int,
    x: int,
    y: int,
    *,
    layer_name: str = "parcels",
    extent: int = EXTENT,
    clip_buf: int = CLIP_BUFFER,
) -> bytes:
    """Encode parcel dicts ({id, county, g}) into an MVT v2.1 tile with polygons + centroids layers."""
    if not items:
        return b""

    min_area = 1
    keys = ("key", "id", "county")
    poly_values: list[str] = []
    poly_val_index: dict[str, int] = {}
    pt_values: list[str] = []
    pt_val_index: dict[str, int] = {}

    def _val_id(text: str, values: list[str], index: dict[str, int]) -> int:
        idx = index.get(text)
        if idx is None:
            idx = len(values)
            index[text] = idx
            values.append(text)
        return idx

    poly_features = bytearray()
    pt_features = bytearray()
    poly_count = 0
    pt_count = 0
    for item in items:
        rings = item.get("g")
        if not rings:
            continue
        try:
            geom_bytes, centroid_pt = _encode_polygon_and_centroid(rings, z, x, y, extent, clip_buf, min_area, item.get("h",()))
        except (TypeError, ValueError, OverflowError):
            continue
        if not geom_bytes and centroid_pt is None:
            continue
        county = str(item.get("county") or "")
        pid = str(item.get("id") or "")
        key = f"{county}/{pid}"

        if geom_bytes:
            tags = bytearray()
            _varint_into(tags, 0)
            _varint_into(tags, _val_id(key, poly_values, poly_val_index))
            _varint_into(tags, 1)
            _varint_into(tags, _val_id(pid, poly_values, poly_val_index))
            _varint_into(tags, 2)
            _varint_into(tags, _val_id(county, poly_values, poly_val_index))

            feat = bytearray()
            feat.extend(_field_bytes(2, tags))
            feat.extend(_field_varint(3, 3))  # POLYGON
            feat.extend(_field_bytes(4, geom_bytes))
            poly_features.extend(_field_bytes(2, feat))
            poly_count += 1

        if centroid_pt is not None:
            pt_tags = bytearray()
            _varint_into(pt_tags, 0)
            _varint_into(pt_tags, _val_id(key, pt_values, pt_val_index))
            _varint_into(pt_tags, 1)
            _varint_into(pt_tags, _val_id(pid, pt_values, pt_val_index))
            _varint_into(pt_tags, 2)
            _varint_into(pt_tags, _val_id(county, pt_values, pt_val_index))

            pt_geom = bytearray()
            _varint_into(pt_geom, 9)  # MoveTo count=1
            _zigzag_into(pt_geom, centroid_pt[0])
            _zigzag_into(pt_geom, centroid_pt[1])

            pt_feat = bytearray()
            pt_feat.extend(_field_bytes(2, pt_tags))
            pt_feat.extend(_field_varint(3, 1))  # POINT
            pt_feat.extend(_field_bytes(4, pt_geom))
            pt_features.extend(_field_bytes(2, pt_feat))
            pt_count += 1

    if not poly_count and not pt_count:
        return b""

    out = bytearray()
    if poly_count:
        out.extend(_encode_layer(layer_name, poly_features, keys, poly_values, extent))
    if pt_count:
        out.extend(_encode_layer("centroids", pt_features, keys, pt_values, extent))
    return bytes(out)
