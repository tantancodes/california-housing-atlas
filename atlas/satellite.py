"""Sentinel-2 vegetation for a county: fetch a clear summer pass with GDAL, then compute NDVI.

Run on a machine with internet and GDAL installed:

    python -m atlas.satellite --county Alameda

1. Fetch: find the clearest summer pass covering the county; gdalwarp mosaics, clips, and
   reprojects the red and near-infrared bands (red.tif, nir.tif, scene.json). Skipped if present.
2. NDVI: convert pixel values to surface reflectance, compute NDVI = (NIR - Red) / (NIR + Red)
   per pixel (ndvi.tif), and summarize the county (vegetation.json).

Outputs go to data/cache/sentinel/<fips>/.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
from pystac_client import Client
from shapely.geometry import box, shape
from shapely.ops import unary_union

STAC_URL = "https://earth-search.aws.element84.com/v1"
COLLECTION = "sentinel-2-c1-l2a"  # Collection 1: consistent processing across years
BANDS = {"red": "red", "nir": "nir"}  # Sentinel-2 B04 and B08, both 10 m
TARGET_CRS = "EPSG:3310"  # California Albers: equal-area, so pixel counts compare fairly
COUNTIES = Path("data/public/counties.geojson")
OUT_ROOT = Path("data/cache/sentinel")
STATEWIDE_CSV = Path("data/public/vegetation.csv")
VEGETATED = 0.4  # NDVI at or above this counts as green vegetation (common moderate-density cutoff)


def load_county(name: str) -> gpd.GeoSeries:
    counties = gpd.read_file(COUNTIES)
    match = counties[counties["county"].str.lower() == name.lower()]
    if match.empty:
        raise SystemExit(f"No county named {name!r} in {COUNTIES}")
    return match.iloc[0]


def pick_pass(items: list, county_geom, min_cover: float = 0.995) -> list:
    """Choose the satellite tiles to use for a county, least cloudy first.

    A county can straddle several Sentinel-2 tiles, so tiles are grouped by acquisition date.
    Preferred: one date whose tiles together cover the whole county (consistent lighting).
    Fallback for huge or island counties (San Bernardino, LA with Catalina): add the clearest
    dates one at a time until at least `min_cover` of the county's area is covered.

    Returned clearest-last, because gdalwarp lets later inputs overwrite earlier ones.
    """
    by_date = defaultdict(list)
    for item in items:
        by_date[item.datetime.date()].append(item)

    ranked = []
    for date, group in by_date.items():
        cloud = max(i.properties.get("eo:cloud_cover", 100) for i in group)
        ranked.append((cloud, date, group))
    ranked.sort(key=lambda c: (c[0], c[1]))

    for _, _, group in ranked:
        if unary_union([shape(i.geometry) for i in group]).covers(county_geom):
            return group

    chosen, footprint = [], None
    for _, _, group in ranked:
        new_area = unary_union([shape(i.geometry) for i in group])
        if footprint is not None and footprint.covers(new_area.intersection(county_geom)):
            continue  # this date adds nothing we don't already have
        chosen.extend(group)
        footprint = new_area if footprint is None else footprint.union(new_area)
        if footprint.intersection(county_geom).area >= min_cover * county_geom.area:
            return list(reversed(chosen))
    raise SystemExit("Clear scenes don't cover the county; widen --start/--end or raise --max-cloud.")


def warp(urls: list[str], fips: str, out: Path, resolution: int) -> None:
    """Mosaic the tiles, clip to the county outline, and reproject to California Albers."""
    cmd = [
        "gdalwarp",
        "-overwrite",
        "-cutline",
        str(COUNTIES),
        "-cwhere",
        f"county_fips='{fips}'",
        "-crop_to_cutline",
        "-t_srs",
        TARGET_CRS,
        "-tr",
        str(resolution),
        str(resolution),
        "-r",
        "near",
        "-srcnodata",
        "0",
        "-dstnodata",
        "0",
        "-co",
        "COMPRESS=DEFLATE",
        "-co",
        "TILED=YES",
        *[f"/vsicurl/{u}" for u in urls],
        str(out),
    ]
    env = {"GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif"}
    subprocess.run(cmd, check=True, env={**os.environ, **env})


def fetch(county, start: str, end: str, max_cloud: float, resolution: int, out_dir: Path) -> None:
    """Step 1: find the clearest full-coverage pass and write red.tif, nir.tif, scene.json."""
    if shutil.which("gdalwarp") is None:
        raise SystemExit("gdalwarp not found. On a Mac: brew install gdal")

    geom = county.geometry
    search = Client.open(STAC_URL).search(
        collections=[COLLECTION],
        intersects=box(*geom.bounds),
        datetime=f"{start}/{end}",
        query={"eo:cloud_cover": {"lt": max_cloud}},
        max_items=1000,
    )
    items = list(search.items())
    print(f"{len(items)} scenes under {max_cloud}% cloud over {county['county']}")
    chosen = pick_pass(items, geom)
    dates = sorted({str(i.datetime.date()) for i in chosen})
    if len(dates) > 1:
        print(f"No single pass covers {county['county']}; combining {len(dates)} dates")

    out_dir.mkdir(parents=True, exist_ok=True)
    for name, asset in BANDS.items():
        urls = [i.assets[asset].href for i in chosen]
        print(f"Warping {name} from {len(urls)} tile(s)...")
        warp(urls, county["county_fips"], out_dir / f"{name}.tif", resolution)

    record = {
        "county": county["county"],
        "county_fips": county["county_fips"],
        "collection": COLLECTION,
        "date": min(dates) if len(dates) == 1 else f"{min(dates)} to {max(dates)}",
        "dates": dates,
        "scenes": [i.id for i in chosen],
        "cloud_cover": [i.properties.get("eo:cloud_cover") for i in chosen],
        # Scale/offset turn stored integers into surface reflectance; the NDVI step needs them.
        "raster_bands": {n: chosen[0].assets[a].extra_fields.get("raster:bands") for n, a in BANDS.items()},
        "crs": TARGET_CRS,
        "resolution_m": resolution,
    }
    (out_dir / "scene.json").write_text(json.dumps(record, indent=2))
    print(f"Fetched {record['date']}, scenes {record['scenes']}")


def reflectance(path: Path, band_meta: dict) -> tuple[np.ndarray, np.ndarray]:
    """Read a band and convert stored integers to surface reflectance (0 = dark, 1 = bright)."""
    with rasterio.open(path) as src:
        raw = src.read(1)
    valid = raw != band_meta.get("nodata", 0)
    refl = raw.astype("float32") * band_meta["scale"] + band_meta["offset"]
    return np.clip(refl, 0, None), valid


def compute_ndvi(out_dir: Path) -> dict:
    """Step 2: per-pixel NDVI, then county summary numbers."""
    scene = json.loads((out_dir / "scene.json").read_text())
    red, red_ok = reflectance(out_dir / "red.tif", scene["raster_bands"]["red"][0])
    nir, nir_ok = reflectance(out_dir / "nir.tif", scene["raster_bands"]["nir"][0])

    total = nir + red
    inside = red_ok & nir_ok & (total > 0)  # pixels inside the county with usable light
    ndvi = np.full(red.shape, np.nan, dtype="float32")
    ndvi[inside] = (nir[inside] - red[inside]) / total[inside]

    with rasterio.open(out_dir / "red.tif") as src:
        profile = src.profile | {"dtype": "float32", "nodata": np.nan}
    with rasterio.open(out_dir / "ndvi.tif", "w", **profile) as dst:
        dst.write(ndvi, 1)

    values = ndvi[inside]
    land = values[values > 0]  # NDVI <= 0 is water; leave it out so bays and lakes don't drag the mean
    summary = {
        "county": scene["county"],
        "county_fips": scene["county_fips"],
        "date": scene["date"],
        "pixels": int(values.size),
        "water_share": round(float((values <= 0).mean()), 4),
        "mean_ndvi_land": round(float(land.mean()), 4),
        "vegetated_share_land": round(float((land >= VEGETATED).mean()), 4),
        "vegetated_threshold": VEGETATED,
        "resolution_m": scene["resolution_m"],
    }
    (out_dir / "vegetation.json").write_text(json.dumps(summary, indent=2))
    return summary


def run_county(county, args) -> dict:
    out_dir = OUT_ROOT / county["county_fips"]
    have_bands = all((out_dir / f).exists() for f in ("red.tif", "nir.tif", "scene.json"))
    if have_bands:  # a cached download at a different pixel size would make counties inconsistent
        cached = json.loads((out_dir / "scene.json").read_text()).get("resolution_m")
        have_bands = cached == args.resolution
    if args.refresh or not have_bands:
        fetch(county, args.start, args.end, args.max_cloud, args.resolution, out_dir)
    else:
        print(f"Using cached bands in {out_dir} (pass --refresh to re-download)")
    return compute_ndvi(out_dir)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--county", default="Alameda", help='County name, or "all" for every county')
    parser.add_argument("--start", default="2026-06-01")
    parser.add_argument("--end", default="2026-08-31")
    parser.add_argument("--max-cloud", type=float, default=5.0)
    parser.add_argument(
        "--resolution",
        type=int,
        default=None,
        help="Output pixel size in meters (default 10 for one county, 60 for all)",
    )
    parser.add_argument("--refresh", action="store_true", help="Re-download even if bands exist")
    args = parser.parse_args()

    if args.county.lower() != "all":
        args.resolution = args.resolution or 10
        print(json.dumps(run_county(load_county(args.county), args), indent=2))
        return

    # Statewide: 60 m keeps the biggest counties (San Bernardino is ~52,000 km^2) manageable,
    # and county-level shares barely change versus 10 m.
    args.resolution = args.resolution or 60
    counties = gpd.read_file(COUNTIES).sort_values("county")
    rows, failed = [], []
    for i, (_, county) in enumerate(counties.iterrows(), 1):
        print(f"\n[{i}/{len(counties)}] {county['county']}")
        try:
            rows.append(run_county(county, args))
        except (SystemExit, Exception) as err:  # keep going; report at the end
            failed.append((county["county"], str(err)))
            print(f"  skipped: {err}")
    pd.DataFrame(rows).to_csv(STATEWIDE_CSV, index=False)
    print(f"\nWrote {len(rows)} counties to {STATEWIDE_CSV}")
    if failed:
        print("Failed:", *[f"  {name}: {why}" for name, why in failed], sep="\n")


if __name__ == "__main__":
    main()
