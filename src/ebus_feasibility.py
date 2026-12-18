"""Electric bus feasibility from a published BRT timetable.

Chains the scheduled trips of a typical weekday into bus duties (one duty = the
work of one bus in a day), then asks: how many duties fit inside a battery's
range with overnight depot charging only, how many could be covered with one
top-up during a long layover, and what that means for chargers and energy.

Usage:
    py -3 src/ebus_feasibility.py data/raw/GTFS_20261027.zip "agency_id=1|6"

Planning approximation, not an operator's real vehicle schedule: buses are
chained at the same station (no dead running between terminals), with a minimum
layover; assumptions are listed at the top and printed in the report.
"""
from __future__ import annotations

import heapq
import sys
import zipfile
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gtfs_brt as g  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output" / "ebus"
CHARTS = OUT / "charts"

# ---- assumptions (change here; every figure in the report follows from them)
MIN_LAYOVER_MIN = 3            # shortest turnaround at a terminal
TOPUP_MIN_LAYOVER = 45         # a layover this long can hold an opportunity charge
TOPUP_POWER_KW = 300           # pantograph or plug charger at the terminal
ENERGY_KWH_PER_KM = 1.4        # articulated battery-electric bus, average, incl. air conditioning margin
RANGES_KM = (200, 250, 300)    # usable range scenarios on one full charge
DEPOT_CHARGER_KW = 150         # overnight plug-in charger, one per bus
RANGE_FOR_TABLES = 250         # the scenario used for the route table and the headline
MAX_DEADHEAD_KM = 25           # longest empty run between stations to start the next trip
DEADHEAD_KMH = 25              # speed of empty running in traffic


def build_duties(tt: pd.DataFrame, coords: dict[str, tuple[float, float]]) -> pd.DataFrame:
    """Greedy chaining of trips into duties. A bus waiting at the trip's own station is
    used first; otherwise the nearest bus that can run empty to the station in time
    (up to MAX_DEADHEAD_KM, road distance = 1.3 x straight line, at DEADHEAD_KMH)."""
    tt = tt.sort_values("start").reset_index(drop=True)
    free: dict[str, list] = {}          # station -> heap of (time_free, duty_id)
    duty_of = np.empty(len(tt), dtype=int)
    dead_km = np.zeros(len(tt))
    n = 0
    for i, r in enumerate(tt.itertuples(index=False)):
        heap = free.setdefault(r.first_st, [])
        if heap and heap[0][0] <= r.start:
            _, d = heapq.heappop(heap)
        else:
            best = None
            la, lo = coords.get(r.first_st, (np.nan, np.nan))
            for s, h in free.items():
                if s == r.first_st or not h or s not in coords:
                    continue
                km = 1.3 * float(g.haversine_km(la, lo, *coords[s]))
                if km <= MAX_DEADHEAD_KM and h[0][0] + km / DEADHEAD_KMH * 3600 <= r.start \
                        and (best is None or km < best[0]):
                    best = (km, s)
            if best:
                _, d = heapq.heappop(free[best[1]])
                dead_km[i] = best[0]
            else:
                d, n = n, n + 1
        duty_of[i] = d
        heapq.heappush(free.setdefault(r.last_st, []), (r.end + MIN_LAYOVER_MIN * 60, d))
    tt["duty"] = duty_of
    tt["deadhead_km"] = dead_km
    tt["km"] = tt["km"] + tt["deadhead_km"]  # empty running uses battery too
    return tt


def duty_table(tt: pd.DataFrame) -> pd.DataFrame:
    tt = tt.sort_values(["duty", "start"]).copy()
    tt["gap_min"] = (tt["start"] - tt.groupby("duty")["end"].shift()) / 60
    tt["km_before"] = tt.groupby("duty")["km"].cumsum() - tt["km"]
    d = tt.groupby("duty").agg(
        trips=("trip_id", "size"), km=("km", "sum"), first=("start", "min"), last=("end", "max"),
        longest_layover_min=("gap_min", "max"), main_route=("route_id", lambda s: s.mode().iat[0]))
    # The longest layover is used for the top-up; the battery must cover the km driven before it.
    best = tt.dropna(subset=["gap_min"]).sort_values("gap_min").groupby("duty").tail(1).set_index("duty")
    best = best[best["gap_min"] >= TOPUP_MIN_LAYOVER]
    d["topup_min"] = best["gap_min"].reindex(d.index)
    d["km_before_topup"] = best["km_before"].reindex(d.index)
    d["energy_kwh"] = d["km"] * ENERGY_KWH_PER_KM
    d["hours"] = (d["last"] - d["first"]) / 3600
    return d


def classify(d: pd.DataFrame, range_km: float) -> pd.Series:
    """Depot only / one terminal top-up / needs more (extra bus or more charging)."""
    topup_kwh = d["topup_min"].fillna(0) / 60 * TOPUP_POWER_KW
    topup_km = topup_kwh / ENERGY_KWH_PER_KM
    ok_depot = d["km"] <= range_km
    ok_topup = (~ok_depot) & d["topup_min"].notna() & (d["km_before_topup"] <= range_km) \
        & (d["km"] <= range_km + topup_km)
    return pd.Series(np.select([ok_depot, ok_topup], ["Depot charging only", "One terminal top-up"],
                               "Needs more charging or an extra bus"), index=d.index)


def main(feed: Path, route_filter: str | None) -> None:
    CHARTS.mkdir(parents=True, exist_ok=True)
    t = g.load(feed, route_filter)
    with zipfile.ZipFile(feed) as z:
        published = date(*max(i.date_time for i in z.infolist())[:3])
    day = g.typical_days(t, published)["Weekday"]
    tt, st = g.trip_table(t, g.active_services(t, day))
    tt = tt[tt["speed_kmh"] <= g.PLAUSIBLE_KMH].copy()  # drop trips whose shape and timetable disagree
    last = st.sort_values(["trip_id", "seq"]).groupby("trip_id")["stop_id"].last()
    parent = t["stops"].set_index("stop_id")["parent_station"].replace("", np.nan)
    tt["first_st"] = tt["first_stop"].map(parent).fillna(tt["first_stop"])
    tt["last_st"] = tt["trip_id"].map(last).map(parent).fillna(tt["trip_id"].map(last))

    s = t["stops"].assign(lat=pd.to_numeric(t["stops"]["stop_lat"]), lon=pd.to_numeric(t["stops"]["stop_lon"]))
    coords = {k: (a, b) for k, a, b in zip(s["stop_id"], s["lat"], s["lon"])}
    tt = build_duties(tt, coords)
    d = duty_table(tt)
    names = t["routes"].set_index("route_id")["route_short_name"]
    d["main_route"] = d["main_route"].map(names)
    for r in RANGES_KM:
        d[f"class_{r}"] = classify(d, r)
    d.round(1).to_csv(OUT / "bus_duties_weekday.csv", encoding="utf-8-sig")

    peak = int(g.vehicles_in_service(tt).max())
    scen = pd.DataFrame({
        f"{r} km range": d[f"class_{r}"].value_counts().reindex(
            ["Depot charging only", "One terminal top-up", "Needs more charging or an extra bus"], fill_value=0)
        for r in RANGES_KM})
    scen = scen.astype(object)
    scen.loc["Share possible without extra buses"] = [
        f"{(1 - scen.loc['Needs more charging or an extra bus', c] / len(d)):.0%}" for c in scen.columns]
    scen.to_csv(OUT / "scenarios.csv", encoding="utf-8-sig")

    nightly_mwh = d["energy_kwh"].sum() / 1000
    # Charging simulation: each bus plugs in when its day ends and charges at full power until full.
    need_s = d["energy_kwh"] / DEPOT_CHARGER_KW * 3600
    idle_s = 86400 - (d["last"] - d["first"])
    grid = np.arange(0, 2 * 86400, 300)
    starts, ends = np.sort(d["last"].values), np.sort((d["last"] + need_s).values)
    plugged = np.searchsorted(starts, grid, side="right") - np.searchsorted(ends, grid, side="right")
    # fold the second day back onto the first so charging after midnight is counted once
    day_profile = plugged[:288] + plugged[288:]
    max_plugged = int(day_profile.max())
    short_night = int((need_s > idle_s - 3600).sum())  # less than charge time + 1 h for pull-in and pull-out
    night = pd.DataFrame([
        ("Bus duties on a weekday (chained from the timetable)", f"{len(d):,}"),
        ("Peak trips running at once (lower bound on duties)", f"{peak:,}"),
        ("Median km per duty (including empty running)", f"{d['km'].median():.0f}"),
        ("Empty running between stations, all duties", f"{tt['deadhead_km'].sum():,.0f} km"),
        ("Duties above 250 km", f"{(d['km'] > 250).sum():,} ({(d['km'] > 250).mean():.0%})"),
        ("Duties with a layover of 45 minutes or more", f"{d['topup_min'].notna().sum():,}"),
        ("Energy for a full weekday of service", f"{nightly_mwh:,.0f} MWh"),
        ("Average overnight charging time per bus", f"{(d['energy_kwh'] / DEPOT_CHARGER_KW).mean():.1f} hours at {DEPOT_CHARGER_KW} kW"),
        (f"Most buses charging at the same moment, if each plugs in on return", f"{max_plugged:,} ({max_plugged * DEPOT_CHARGER_KW / 1000:,.0f} MW)"),
        ("One charger per bus would need", f"{len(d):,} chargers ({len(d) * DEPOT_CHARGER_KW / 1000:,.0f} MW)"),
        ("Buses whose night is too short to recharge (charge time + 1 hour)", f"{short_night:,}"),
    ], columns=["Measure", "Value"])
    night.to_csv(OUT / "key_numbers.csv", index=False, encoding="utf-8-sig")

    by_route = d.groupby("main_route").agg(
        duties=("trips", "size"), median_km=("km", "median"), max_km=("km", "max"),
        share_depot_only=(f"class_{RANGE_FOR_TABLES}", lambda s: (s == "Depot charging only").mean()))
    by_route = by_route[by_route["duties"] >= 5].sort_values("share_depot_only")
    by_route.round(2).to_csv(OUT / "routes_by_readiness.csv", encoding="utf-8-sig")

    # ---- charts
    INK, ACCENT, MUTED = g.INK, g.ACCENT, g.MUTED
    fig, ax = plt.subplots(figsize=(9, 3.8))
    ax.hist(d["km"], bins=np.arange(0, d["km"].max() + 20, 20), color=INK)
    for r, c in zip(RANGES_KM, [MUTED, ACCENT, MUTED]):
        ax.axvline(r, color=c, ls="--", lw=1.4)
        ax.text(r + 3, ax.get_ylim()[1] * 0.92, f"{r} km", color=c, fontsize=9)
    ax.set_xlabel("Scheduled km per bus duty, weekday"); ax.set_ylabel("Bus duties")
    fig.tight_layout(); fig.savefig(CHARTS / "duty_km.png", bbox_inches="tight"); plt.close(fig)

    fig, ax = plt.subplots(figsize=(9, 3.2))
    cols = {"Depot charging only": INK, "One terminal top-up": ACCENT, "Needs more charging or an extra bus": "#d9dde2"}
    left = np.zeros(len(RANGES_KM))
    for k, c in cols.items():
        vals = np.array([(d[f"class_{r}"] == k).mean() * 100 for r in RANGES_KM])
        ax.barh([f"{r} km" for r in RANGES_KM], vals, left=left, color=c, label=k)
        left += vals
    ax.set_xlim(0, 100); ax.set_xlabel("Share of bus duties (%)"); ax.grid(axis="y", visible=False)
    ax.legend(frameon=False, loc="upper center", bbox_to_anchor=(0.5, -0.28), ncol=3, fontsize=9)
    fig.tight_layout(); fig.savefig(CHARTS / "scenarios.png", bbox_inches="tight"); plt.close(fig)

    # ---- report
    tpl = (ROOT / "src" / "ebus_template.html").read_text(encoding="utf-8")
    shares = {r: (d[f"class_{r}"] != "Needs more charging or an extra bus").mean() for r in RANGES_KM}
    depot = {r: (d[f"class_{r}"] == "Depot charging only").mean() for r in RANGES_KM}
    rb = by_route.head(10).reset_index()
    rb.columns = ["Main route", "Duties", "Median km", "Longest km", "Share depot-only at 250 km"]
    rb["Share depot-only at 250 km"] = (rb["Share depot-only at 250 km"] * 100).round(0).astype(int).astype(str) + "%"
    html = tpl.format(
        feed=feed.name, day=day.isoformat(), duties=f"{len(d):,}", peak=f"{peak:,}",
        median_km=f"{d['km'].median():.0f}", over250=f"{(d['km'] > 250).mean():.0%}",
        depot250=f"{depot[250]:.0%}", ok250=f"{shares[250]:.0%}", ok200=f"{shares[200]:.0%}", ok300=f"{shares[300]:.0%}",
        mwh=f"{nightly_mwh:,.0f}", mw=f"{max_plugged * DEPOT_CHARGER_KW / 1000:,.0f}",
        key=night.to_html(border=0, classes="t", index=False),
        scen=scen.to_html(border=0, classes="t"),
        routes=rb.to_html(border=0, classes="t", index=False, float_format=lambda x: f"{x:,.0f}"),
        layover=MIN_LAYOVER_MIN, topup_layover=TOPUP_MIN_LAYOVER, topup_kw=TOPUP_POWER_KW,
        kwh_km=ENERGY_KWH_PER_KM, depot_kw=DEPOT_CHARGER_KW, generated=datetime.now().strftime("%d %B %Y"))
    findings = ROOT / "src" / "ebus_findings.html"
    if findings.exists():
        html = html.replace("<!--FINDINGS-->", findings.read_text(encoding="utf-8"))
    (OUT / "index.html").write_text(html, encoding="utf-8")
    print(night.to_string(index=False)); print(scen.to_string()); print(rb.to_string(index=False))
    print("Report:", OUT / "index.html")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else None)
