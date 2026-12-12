"""Statewide satellite tiles for the web map.

    python -m atlas.tiles

Reprojects each county's Sentinel-2 rasters (EPSG:3310) onto one statewide Web Mercator (EPSG:3857)
tile grid, the grid web maps use, colors it, and writes XYZ tiles:

    web/tiles/ndvi/{z}/{x}/{y}.webp    NDVI color ramp
    web/tiles/false/{z}/{x}/{y}.webp   false color (NIR, red, red): vegetation reads red

Zoom 10 (~150 m Mercator pixels, ~120 m on the ground in California) down to zoom 5.
"""

from __future__ import annotations

import glob
import json
import math
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject

SRC = "data/cache/sentinel/*/{band}.tif"
OUT = Path("web/tiles")
MAX_Z, MIN_Z = 10, 5
ORIGIN = 20037508.342789244  # Web Mercator half-width in meters
CA_LONLAT = (-124.6, 32.4, -114.0, 42.1)

# NDVI color stops: water/bare -> dry grass -> shrub -> forest
NDVI_STOPS = [
    (-0.3, (44, 58, 66)),
    (0.0, (44, 58, 66)),
    (0.05, (214, 207, 190)),
    (0.2, (190, 176, 132)),
    (0.35, (146, 156, 95)),
    (0.5, (92, 125, 70)),
    (0.7, (46, 89, 50)),
    (0.9, (20, 50, 30)),
]


def tile_range(z: int):
    """Tile columns/rows covering California at zoom z."""
    n = 2**z
    w, s, e, nth = CA_LONLAT

    def row(lat):
        r = math.radians(lat)
        return int((1 - math.asinh(math.tan(r)) / math.pi) / 2 * n)

    return int((w + 180) / 360 * n), row(nth), int((e + 180) / 360 * n) + 1, row(s) + 1


def mosaic_to_mercator(band: str) -> np.ndarray:
    """Reproject each county raster onto the zoom-10 Web Mercator tile grid, one county at a time.

    Counties don't overlap, so painting them into one shared array builds the statewide mosaic
    while only one county is ever in memory. Average resampling takes 60 m pixels to ~150 m.
    """
    x0, y0, x1, y1 = tile_range(MAX_Z)
    size = 2 * ORIGIN / 2**MAX_Z / 256
    dst_transform = from_origin(-ORIGIN + x0 * 256 * size, ORIGIN - y0 * 256 * size, size, size)
    dst = np.full(((y1 - y0) * 256, (x1 - x0) * 256), np.nan, dtype="float32")
    for path in sorted(glob.glob(SRC.format(band=band))):
        with rasterio.open(path) as src:
            reproject(
                rasterio.band(src, 1),
                dst,
                src_nodata=src.nodata,
                dst_transform=dst_transform,
                dst_crs="EPSG:3857",
                dst_nodata=np.nan,
                init_dest_nodata=False,
                resampling=Resampling.average,
                warp_mem_limit=256,
            )
    return dst


def ndvi_rgba(ndvi: np.ndarray) -> np.ndarray:
    """Color NDVI through a 256-entry lookup table, so memory stays at 4 bytes per pixel."""
    lo, hi = NDVI_STOPS[0][0], NDVI_STOPS[-1][0]
    levels = np.linspace(lo, hi, 256)
    xs = [stop[0] for stop in NDVI_STOPS]
    lut = np.zeros((257, 4), dtype="uint8")  # last row = transparent, for no data
    for c in range(3):
        lut[:256, c] = np.interp(levels, xs, [stop[1][c] for stop in NDVI_STOPS]).round()
    lut[:256, 3] = 255
    idx = np.full(ndvi.shape, 256, dtype="uint16")
    ok = np.isfinite(ndvi)
    idx[ok] = np.clip((ndvi[ok] - lo) / (hi - lo) * 255, 0, 255).astype("uint16")
    return lut[idx]


def stretch_into(out: np.ndarray, x: np.ndarray, lo: float, hi: float, gamma: float = 1.0) -> None:
    t = np.clip((x - lo) / (hi - lo), 0, 1, dtype="float32")
    np.power(t, gamma, out=t)
    out[:] = np.nan_to_num(t * 255)


def false_rgba(nir: np.ndarray, red: np.ndarray) -> np.ndarray:
    # Stored values carry a +1000 offset (reflectance = value * 1e-4 - 0.1); stretch on stored values.
    rgba = np.zeros(nir.shape + (4,), dtype="uint8")
    stretch_into(rgba[..., 0], nir, 1500, 5400)
    stretch_into(rgba[..., 1], red, 1200, 4800)
    rgba[..., 2] = rgba[..., 1]
    rgba[..., 3] = np.where(np.isfinite(nir) & np.isfinite(red), 255, 0)
    return rgba


def save(tile: np.ndarray, name: str, z: int, x: int, y: int) -> None:
    path = OUT / name / str(z) / str(x) / f"{y}.webp"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(tile, "RGBA").save(path, "WEBP", quality=82, method=4)


def write_pyramid(rgba: np.ndarray, name: str) -> int:
    """Cut zoom-10 tiles from the grid, then build each lower zoom from its 2x2 children."""
    x0, y0, x1, y1 = tile_range(MAX_Z)
    level = {}
    for ty in range(y1 - y0):
        for tx in range(x1 - x0):
            tile = rgba[ty * 256 : (ty + 1) * 256, tx * 256 : (tx + 1) * 256]
            if tile[..., 3].any():
                level[(x0 + tx, y0 + ty)] = tile.copy()
                save(tile, name, MAX_Z, x0 + tx, y0 + ty)
    count = len(level)
    for z in range(MAX_Z - 1, MIN_Z - 1, -1):
        parents = {}
        for x, y in level:
            parents.setdefault((x // 2, y // 2), None)
        nxt = {}
        for px, py in parents:
            canvas = np.zeros((512, 512, 4), dtype="uint8")
            for dx in (0, 1):
                for dy in (0, 1):
                    child = level.get((2 * px + dx, 2 * py + dy))
                    if child is not None:
                        canvas[dy * 256 : (dy + 1) * 256, dx * 256 : (dx + 1) * 256] = child
            tile = np.asarray(Image.fromarray(canvas, "RGBA").resize((256, 256), Image.Resampling.BOX))
            nxt[(px, py)] = tile
            save(tile, name, z, px, py)
        count += len(nxt)
        level = nxt
    return count


def main() -> None:
    ndvi = mosaic_to_mercator("ndvi")
    n1 = write_pyramid(ndvi_rgba(ndvi), "ndvi")
    del ndvi
    nir = mosaic_to_mercator("nir")
    red = mosaic_to_mercator("red")
    rgba = false_rgba(nir, red)
    del nir, red
    n2 = write_pyramid(rgba, "false")
    (OUT / "tiles.json").write_text(json.dumps({"minzoom": MIN_Z, "maxzoom": MAX_Z, "ndvi": n1, "false": n2}))
    print(f"Wrote {n1} NDVI tiles and {n2} false-color tiles to {OUT}")


if __name__ == "__main__":
    main()
