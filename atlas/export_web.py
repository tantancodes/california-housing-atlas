"""Export one compact JSON file for the static web atlas (web/).

    python -m atlas.export_web

Combines county boundaries, Census ACS affordability (all vintages), and Sentinel-2 vegetation
into web/data/atlas.json. Geometry is rounded and wound clockwise, the order D3 expects.
"""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import pandas as pd
from shapely.geometry import MultiPolygon, Polygon, mapping
from shapely.geometry.polygon import orient

PUBLIC = Path("data/public")
OUT = Path("web/data/atlas.json")


def clockwise(geom):
    """D3 treats counter-clockwise rings as 'everything except this shape', so flip them."""
    if isinstance(geom, Polygon):
        return orient(geom, sign=-1.0)
    if isinstance(geom, MultiPolygon):
        return MultiPolygon([orient(p, sign=-1.0) for p in geom.geoms])
    return geom


def rounded(obj, places=4):
    if isinstance(obj, float):
        return round(obj, places)
    if isinstance(obj, (list, tuple)):
        return [rounded(o, places) for o in obj]
    return obj


def main() -> None:
    shapes = gpd.read_file(PUBLIC / "counties.geojson").to_crs("EPSG:4326")
    acs = pd.read_csv(PUBLIC / "acs_counties.csv", dtype={"county_fips": str})
    veg = pd.read_csv(PUBLIC / "vegetation.csv", dtype={"county_fips": str})
    veg["county_fips"] = veg["county_fips"].str.zfill(5)
    veg = veg.set_index("county_fips")
    stats = json.loads((PUBLIC / "greenness_summary.json").read_text())

    features = []
    for _, row in shapes.iterrows():
        fips = row["county_fips"]
        years = {
            str(r.year): {
                "vti": round(float(r.value_to_income), 2),
                "value": int(r.median_home_value),
                "income": int(r.median_household_income),
            }
            for r in acs[acs["county_fips"] == fips].itertuples()
        }
        v = veg.loc[fips]
        geometry = mapping(clockwise(row.geometry))
        geometry["coordinates"] = rounded(geometry["coordinates"])
        features.append(
            {
                "type": "Feature",
                "geometry": geometry,
                "properties": {
                    "fips": fips,
                    "name": row["county"],
                    "years": years,
                    "vegetated": round(float(v["vegetated_share_land"]), 4),
                    "ndvi": round(float(v["mean_ndvi_land"]), 3),
                    "water": round(float(v["water_share"]), 4),
                    "imagery": str(v["date"]),
                },
            }
        )

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": features,
                "meta": {
                    "spearman_rho": stats["spearman_rho"],
                    "permutation_p": stats["permutation_p"],
                    "acs_years": sorted(acs["year"].unique().tolist()),
                },
            },
            separators=(",", ":"),
        )
    )
    print(f"Wrote {OUT} ({OUT.stat().st_size / 1024:.0f} KB, {len(features)} counties)")


if __name__ == "__main__":
    main()
