"""Join satellite vegetation to Census affordability and test whether greener counties cost more.

    python -m atlas.greenness

Reads data/public/acs_counties.csv (Census ACS) and data/public/vegetation.csv (Sentinel-2 NDVI),
keeps the latest ACS year, merges on county FIPS, and writes data/public/county_greenness.csv.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ACS = Path("data/public/acs_counties.csv")
VEG = Path("data/public/vegetation.csv")
OUT = Path("data/public/county_greenness.csv")
SUMMARY = Path("data/public/greenness_summary.json")


def load() -> pd.DataFrame:
    acs = pd.read_csv(ACS, dtype={"county_fips": str})
    veg = pd.read_csv(VEG, dtype={"county_fips": str})
    veg["county_fips"] = veg["county_fips"].str.zfill(5)

    latest = acs[acs["year"] == acs["year"].max()]  # one row per county
    merged = latest.merge(
        veg[["county_fips", "mean_ndvi_land", "vegetated_share_land", "water_share", "date"]],
        on="county_fips",
        how="inner",
        validate="one_to_one",  # fail loudly if either table has duplicate counties
    ).rename(columns={"date": "imagery_dates"})

    missing = set(latest["county_fips"]) ^ set(veg["county_fips"])
    if missing:
        raise SystemExit(f"Counties that did not match between tables: {sorted(missing)}")
    return merged


def spearman_with_permutation(x: pd.Series, y: pd.Series, n_perm: int = 10_000, seed: int = 0):
    """Rank correlation, plus a p-value from shuffling: how often does random pairing look this strong?"""
    rx, ry = x.rank().to_numpy(), y.rank().to_numpy()
    rho = float(np.corrcoef(rx, ry)[0, 1])
    rng = np.random.default_rng(seed)
    null = np.array([np.corrcoef(rx, rng.permutation(ry))[0, 1] for _ in range(n_perm)])
    p = float((np.abs(null) >= abs(rho)).mean())
    return rho, p


def main() -> None:
    df = load()
    rho, p = spearman_with_permutation(df["vegetated_share_land"], df["value_to_income"])
    df.sort_values("county").to_csv(OUT, index=False)

    summary = {
        "counties": len(df),
        "acs_year": int(df["year"].iloc[0]),
        "x": "vegetated_share_land (Sentinel-2 NDVI >= 0.4, summer 2026)",
        "y": "value_to_income (median home value / median household income)",
        "spearman_rho": round(rho, 3),
        "permutation_p": round(p, 4),
    }
    SUMMARY.write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    print(f"Wrote {OUT} ({len(df)} counties)")


if __name__ == "__main__":
    main()
