"""Scheduled-service analysis of a BRT network from its static GTFS feed.

Usage:
    py -3 src/gtfs_brt.py data/raw/GTFS_20261027.zip

Reads only the published timetable (no operator data). Writes KPI tables to
output/ and charts to output/charts/, then output/report.html.
"""
from __future__ import annotations

import sys
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output"
CHARTS = OUT / "charts"

# Chart style: one neutral ink colour, one accent, light grid.
PLAUSIBLE_KMH = 45  # a median scheduled speed above this on an urban BRT route signals a shape/timetable mismatch
INK, ACCENT, MUTED, GRID ="#1f2933", "#c2410c", "#7b8794", "#e4e7eb"
plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 10, "axes.edgecolor": MUTED,
    "axes.labelcolor": INK, "xtick.color": INK, "ytick.color": INK,
    "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True,
    "grid.color": GRID, "grid.linewidth": 0.8, "figure.dpi": 130, "axes.axisbelow": True,
})


# ---------------------------------------------------------------- loading
def read_table(z: zipfile.ZipFile, name: str, **kw) -> pd.DataFrame | None:
    match = [n for n in z.namelist() if n.lower().endswith(name)]
    if not match:
        return None
    with z.open(match[0]) as fh:
        return pd.read_csv(fh, dtype=str, keep_default_na=False, encoding="utf-8-sig", **kw)


def load(feed: Path, route_filter: str | None = None) -> dict[str, pd.DataFrame]:
    """Load the feed. route_filter like "agency_id=1|6" keeps only those routes;
    stop_times (often hundreds of MB) is then read in chunks and filtered to their trips."""
    with zipfile.ZipFile(feed) as z:
        t = {n: read_table(z, f"{n}.txt") for n in
             ["agency", "routes", "trips", "stops", "calendar", "calendar_dates", "frequencies"]}
        if route_filter:
            col, val = route_filter.split("=", 1)
            t["routes"] = t["routes"][t["routes"][col].isin(val.split("|"))]
            t["trips"] = t["trips"][t["trips"]["route_id"].isin(t["routes"]["route_id"])]
        keep_trips = set(t["trips"]["trip_id"])
        keep_shapes = set(t["trips"].get("shape_id", pd.Series(dtype=str)))
        shapes = read_table(z, "shapes.txt")
        t["shapes"] = shapes[shapes["shape_id"].isin(keep_shapes)] if shapes is not None else None
        name = [n for n in z.namelist() if n.lower().endswith("stop_times.txt")][0]
        parts = []
        with z.open(name) as fh:
            for chunk in pd.read_csv(fh, dtype=str, keep_default_na=False, encoding="utf-8-sig", chunksize=1_000_000,
                                     usecols=lambda c: c in {"trip_id", "arrival_time", "departure_time",
                                                             "stop_id", "stop_sequence"}):
                parts.append(chunk[chunk["trip_id"].isin(keep_trips)])
        t["stop_times"] = pd.concat(parts, ignore_index=True)
    return {k: v for k, v in t.items() if v is not None}


def to_seconds(s: pd.Series) -> pd.Series:
    """GTFS times can pass 24:00:00; convert HH:MM:SS to seconds after midnight."""
    parts = s.str.strip().str.split(":", expand=True)
    out = pd.to_numeric(parts[0], errors="coerce") * 3600 + pd.to_numeric(parts[1], errors="coerce") * 60 \
        + pd.to_numeric(parts[2], errors="coerce")
    return out


# ---------------------------------------------------------------- service days
def active_services(t: dict, day: date) -> set[str]:
    ds = day.strftime("%Y%m%d")
    wd = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"][day.weekday()]
    active = set()
    cal = t.get("calendar")
    if cal is not None and len(cal):
        m = (cal["start_date"] <= ds) & (cal["end_date"] >= ds) & (cal[wd] == "1")
        active |= set(cal.loc[m, "service_id"])
    cd = t.get("calendar_dates")
    if cd is not None and len(cd):
        today = cd[cd["date"] == ds]
        active |= set(today.loc[today["exception_type"] == "1", "service_id"])
        active -= set(today.loc[today["exception_type"] == "2", "service_id"])
    return active


def feed_window(t: dict) -> tuple[date, date]:
    dates = []
    if "calendar" in t and len(t["calendar"]):
        dates += list(t["calendar"]["start_date"]) + list(t["calendar"]["end_date"])
    if "calendar_dates" in t and len(t["calendar_dates"]):
        dates += list(t["calendar_dates"]["date"])
    d = sorted(datetime.strptime(x, "%Y%m%d").date() for x in dates if x)
    return d[0], d[-1]


def typical_days(t: dict, published: date | None = None) -> dict[str, date]:
    """Pick, in the five weeks after the feed was published (or after its start date),
    the weekday/Saturday/Sunday with the most scheduled trips (avoids holidays)."""
    start, end = feed_window(t)
    if published and start <= published <= end:
        start = published
    trips_per_service = t["trips"].groupby("service_id").size()
    best: dict[str, tuple[int, date]] = {}
    d = start
    while d <= min(end, start + timedelta(days=35)):
        kind = "Weekday" if d.weekday() < 5 else ("Saturday" if d.weekday() == 5 else "Sunday")
        n = int(trips_per_service.reindex(list(active_services(t, d))).fillna(0).sum())
        if n and (kind not in best or n > best[kind][0]):
            best[kind] = (n, d)
        d += timedelta(days=1)
    return {k: v[1] for k, v in best.items()}


# ---------------------------------------------------------------- geometry
def haversine_km(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * np.arcsin(np.sqrt(a))


def shape_lengths(t: dict) -> pd.Series:
    sh = t.get("shapes")
    if sh is None or not len(sh):
        return pd.Series(dtype=float)
    sh = sh.assign(lat=pd.to_numeric(sh["shape_pt_lat"]), lon=pd.to_numeric(sh["shape_pt_lon"]),
                   seq=pd.to_numeric(sh["shape_pt_sequence"])).sort_values(["shape_id", "seq"])
    prev = sh.groupby("shape_id")[["lat", "lon"]].shift()
    seg = haversine_km(prev["lat"], prev["lon"], sh["lat"], sh["lon"])
    return pd.Series(seg.values, index=sh["shape_id"].values).groupby(level=0).sum()


# ---------------------------------------------------------------- analysis
def trip_table(t: dict, services: set[str]) -> pd.DataFrame:
    trips = t["trips"][t["trips"]["service_id"].isin(services)]
    st = t["stop_times"][t["stop_times"]["trip_id"].isin(trips["trip_id"])].copy()
    st["dep"] = to_seconds(st["departure_time"].where(st["departure_time"] != "", st["arrival_time"]))
    st["arr"] = to_seconds(st["arrival_time"].where(st["arrival_time"] != "", st["departure_time"]))
    st["seq"] = pd.to_numeric(st["stop_sequence"])
    st = st.sort_values(["trip_id", "seq"])
    g = st.groupby("trip_id")
    tt = pd.DataFrame({
        "start": g["dep"].first(), "end": g["arr"].last(), "n_stops": g.size(),
        "first_stop": g["stop_id"].first(),
    }).join(trips.set_index("trip_id")[["route_id", "shape_id", "direction_id"]]
            if "direction_id" in trips else trips.set_index("trip_id")[["route_id", "shape_id"]])
    lengths = shape_lengths(t)
    tt["km"] = tt["shape_id"].map(lengths) if len(lengths) else np.nan
    tt["minutes"] = (tt["end"] - tt["start"]) / 60
    tt["speed_kmh"] = tt["km"] / (tt["minutes"] / 60)
    return tt.reset_index(), st


def vehicles_in_service(tt: pd.DataFrame, step: int = 300) -> pd.Series:
    """Scheduled trips running at each moment: a floor for the fleet needed in service."""
    grid = np.arange(0, 28 * 3600, step)
    starts = np.sort(tt["start"].dropna().values)
    ends = np.sort(tt["end"].dropna().values)
    running = np.searchsorted(starts, grid, side="right") - np.searchsorted(ends, grid, side="right")
    return pd.Series(running, index=grid / 3600)


def route_kpis(tt: pd.DataFrame, routes: pd.DataFrame) -> pd.DataFrame:
    tt = tt.copy()
    tt["hour"] = (tt["start"] // 3600).astype("Int64")
    am = tt[(tt["start"] >= 6 * 3600) & (tt["start"] < 9 * 3600)]
    # Peak headway: median gap between departures from the first stop, 06:00-09:00, busiest direction.
    def peak_headway(df):
        gaps = df.sort_values("start").groupby("first_stop")["start"].diff().dropna() / 60
        return gaps.median() if len(gaps) else np.nan
    hw = am.groupby("route_id").apply(peak_headway, include_groups=False)
    k = tt.groupby("route_id").agg(
        trips=("trip_id", "size"), first_dep=("start", "min"), last_arr=("end", "max"),
        km=("km", "median"), minutes=("minutes", "median"), speed_kmh=("speed_kmh", "median"))
    k["peak_headway_min"] = hw
    k["span_h"] = (k["last_arr"] - k["first_dep"]) / 3600
    k["vehicle_km"] = tt.groupby("route_id")["km"].sum()
    fmt = lambda s: f"{int(s // 3600):02d}:{int(s % 3600 // 60):02d}" if pd.notna(s) else ""
    k["first_dep"] = k["first_dep"].map(fmt)
    k["last_arr"] = k["last_arr"].map(fmt)
    cols = [c for c in ["route_short_name", "route_long_name", "agency_id", "route_type"] if c in routes]
    return routes.set_index("route_id")[cols].join(k, how="inner").sort_values("trips", ascending=False)


def quality_checks(t: dict, tt: pd.DataFrame) -> pd.DataFrame:
    stops = t["stops"]
    lat = pd.to_numeric(stops.get("stop_lat"), errors="coerce")
    lon = pd.to_numeric(stops.get("stop_lon"), errors="coerce")
    used = set(t["stop_times"]["stop_id"])
    rows = [
        ("Stops with missing or zero coordinates", int(((lat.isna()) | (lon.isna()) | (lat == 0)).sum())),
        ("Stops never served by any trip", int((~stops["stop_id"].isin(used)).sum())),
        ("Trips without a shape", int(t["trips"]["shape_id"].eq("").sum()) if "shape_id" in t["trips"] else len(t["trips"])),
        ("Routes without any trip", int((~t["routes"]["route_id"].isin(t["trips"]["route_id"])).sum())),
        ("Trips on the analysed weekday with scheduled speed above 60 km/h", int((tt["speed_kmh"] > 60).sum())),
        (f"Routes whose median scheduled speed exceeds {PLAUSIBLE_KMH} km/h (shape and timetable disagree)",
         int((tt.groupby("route_id")["speed_kmh"].median() > PLAUSIBLE_KMH).sum())),
        ("Trips on the analysed weekday with scheduled speed below 8 km/h", int((tt["speed_kmh"] < 8).sum())),
        ("Duplicate stop names at identical coordinates", int(stops.assign(la=lat.round(5), lo=lon.round(5))
                                                            .duplicated(["stop_name", "la", "lo"]).sum())),
    ]
    return pd.DataFrame(rows, columns=["Check", "Count"])


SPARE_RATIO = 0.10  # planning assumption: spare buses as a share of the peak requirement


def practical_measures(t: dict, per_day: dict, curves: dict, label: str) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Numbers a planner or contract manager can act on, plus the list of feed errors to fix."""
    wd = per_day["Weekday"][0]
    ok = wd[wd["speed_kmh"] <= PLAUSIBLE_KMH]
    med = ok["speed_kmh"].median()
    route_med = ok.groupby("route_id")["speed_kmh"].median()
    slow = ok[ok["route_id"].isin(route_med[route_med < med].index)]
    hours_saved = (slow["minutes"] - slow["km"] / med * 60).clip(lower=0).sum() / 60
    bus_hours = ok["minutes"].sum() / 60
    v = curves["Weekday"]
    midday = v[(v.index >= 11) & (v.index < 14)].mean()
    names = t["routes"].set_index("route_id")[label]
    top = wd.groupby("route_id").size().nlargest(25).index
    sunday_routes = set(per_day["Sunday"][0]["route_id"]) if "Sunday" in per_day else set()
    missing_sunday = [r for r in top if r not in sunday_routes]
    rows = [
        ("Peak trips running at once, weekday", f"{int(v.max()):,}"),
        (f"Fleet needed with {SPARE_RATIO:.0%} spares (assumption)", f"{int(np.ceil(v.max() * (1 + SPARE_RATIO))):,}"),
        ("Buses not needed between 11:00 and 14:00", f"{int(v.max() - midday):,}"),
        ("Scheduled bus-hours, weekday", f"{bus_hours:,.0f}"),
        (f"Bus-hours saved each weekday if the {slow['route_id'].nunique()} routes slower than the median "
         f"({med:.1f} km/h) ran at the median", f"{hours_saved:,.0f} ({hours_saved / bus_hours:.1%})"),
        ("Of the 25 busiest weekday routes, routes with no Sunday service", f"{len(missing_sunday)}"),
    ]
    measures = pd.DataFrame(rows, columns=["Measure", "Value"])
    no_sunday = pd.DataFrame({"route": [names.get(r, r) for r in missing_sunday],
                              "weekday_trips": [int((wd["route_id"] == r).sum()) for r in missing_sunday]})
    # Feed errors, listed trip by trip so the publisher can correct them.
    all_med = wd.groupby("route_id")["speed_kmh"].median()
    bad_routes = all_med[all_med > PLAUSIBLE_KMH].index
    issues = wd[(wd["speed_kmh"] > 60) | wd["route_id"].isin(bad_routes)].copy()
    issues["issue"] = np.where(issues["route_id"].isin(bad_routes), "route shape and timetable disagree",
                               "trip scheduled faster than 60 km/h")
    issues["route"] = issues["route_id"].map(names)
    issues = issues[["issue", "route", "route_id", "trip_id", "km", "minutes", "speed_kmh"]].round(1)
    stops = t["stops"].assign(la=pd.to_numeric(t["stops"]["stop_lat"]).round(5),
                              lo=pd.to_numeric(t["stops"]["stop_lon"]).round(5))
    dup = stops[stops.duplicated(["stop_name", "la", "lo"], keep=False)]
    dup_rows = pd.DataFrame({"issue": "duplicate stop (same name and position)", "route": dup["stop_name"],
                             "route_id": "", "trip_id": "stop_id " + dup["stop_id"]})
    issues = pd.concat([issues, dup_rows], ignore_index=True)
    return measures, no_sunday, issues


# ---------------------------------------------------------------- charts
def save(fig, name):
    fig.tight_layout()
    fig.savefig(CHARTS / name, bbox_inches="tight")
    plt.close(fig)
    return f"charts/{name}"


def chart_vehicles(curves: dict[str, pd.Series]) -> str:
    fig, ax = plt.subplots(figsize=(9, 3.6))
    styles = {"Weekday": (ACCENT, 2.2), "Saturday": (INK, 1.4), "Sunday": (MUTED, 1.4)}
    for k, s in curves.items():
        c, w = styles.get(k, (MUTED, 1))
        ax.plot(s.index, s.values, color=c, lw=w, label=k)
    ax.set_xlim(4, 24); ax.set_xticks(range(4, 25, 2))
    ax.set_xlabel("Hour of day"); ax.set_ylabel("Scheduled trips running")
    ax.legend(frameon=False, loc="upper right")
    return save(fig, "vehicles_in_service.png")


def chart_speed(k: pd.DataFrame, label_col: str) -> str:
    d = k.dropna(subset=["speed_kmh"])
    d = d[d["speed_kmh"] <= PLAUSIBLE_KMH].sort_values("speed_kmh")
    d = pd.concat([d.head(10), d.tail(10)]).drop_duplicates()
    fig, ax = plt.subplots(figsize=(8, 0.28 * len(d) + 1))
    ax.barh(d[label_col].astype(str), d["speed_kmh"], color=[ACCENT if i < 10 else INK for i in range(len(d))])
    ax.axvline(k["speed_kmh"].median(), color=MUTED, ls="--", lw=1)
    ax.set_xlabel("Median scheduled speed (km/h)")
    ax.grid(axis="y", visible=False)
    return save(fig, "route_speed.png")


def chart_headway_heatmap(tt: pd.DataFrame, k: pd.DataFrame, label_col: str) -> str:
    top = k.head(15).index
    d = tt[tt["route_id"].isin(top)].copy()
    d["hour"] = (d["start"] // 3600).astype(int)
    m = d.groupby(["route_id", "hour"]).size().unstack(fill_value=0).reindex(columns=range(4, 24), fill_value=0)
    m = m.reindex(top)
    fig, ax = plt.subplots(figsize=(9, 0.32 * len(m) + 1.2))
    im = ax.imshow(m.values, aspect="auto", cmap="Oranges")
    ax.set_yticks(range(len(m))); ax.set_yticklabels(k.loc[m.index, label_col].astype(str))
    ax.set_xticks(range(0, 20, 2)); ax.set_xticklabels(range(4, 24, 2))
    ax.set_xlabel("Hour of day"); ax.grid(False)
    fig.colorbar(im, ax=ax, label="Departures per hour (both directions)")
    return save(fig, "departures_heatmap.png")


def chart_busiest_stops(st: pd.DataFrame, stops: pd.DataFrame) -> tuple[str, pd.DataFrame]:
    parent = stops.set_index("stop_id")
    name = parent["stop_name"]
    if "parent_station" in parent:
        ps = parent["parent_station"].replace("", np.nan)
        key = st["stop_id"].map(ps).fillna(st["stop_id"])
    else:
        key = st["stop_id"]
    counts = key.map(name.to_dict()).fillna(key).value_counts().head(15)
    fig, ax = plt.subplots(figsize=(8, 5))
    ax.barh(counts.index[::-1], counts.values[::-1], color=INK)
    ax.set_xlabel("Scheduled bus departures, typical weekday"); ax.grid(axis="y", visible=False)
    return save(fig, "busiest_stops.png"), counts.rename("departures").to_frame()


# ---------------------------------------------------------------- report
def html_table(df: pd.DataFrame, floatfmt="{:,.1f}") -> str:
    return df.to_html(border=0, classes="t", float_format=lambda x: floatfmt.format(x), na_rep="")


def main(feed: Path, route_filter: str | None = None) -> None:
    CHARTS.mkdir(parents=True, exist_ok=True)
    t = load(feed, route_filter)
    print(f"Loaded {len(t['routes'])} routes, {len(t['trips']):,} trips, {len(t['stop_times']):,} stop times")
    with zipfile.ZipFile(feed) as z:
        published = date(*max(i.date_time for i in z.infolist())[:3])
    days = typical_days(t, published)
    print("Analysed days:", {k: v.isoformat() for k, v in days.items()})
    curves, per_day = {}, {}
    for kind, d in days.items():
        tt, st = trip_table(t, active_services(t, d))
        curves[kind] = vehicles_in_service(tt)
        per_day[kind] = (tt, st)
    tt, st = per_day["Weekday"]
    routes = t["routes"]
    label = "route_short_name" if "route_short_name" in routes and routes["route_short_name"].ne("").any() else "route_long_name"
    k = route_kpis(tt, routes)
    k.to_csv(OUT / "route_kpis_weekday.csv", encoding="utf-8-sig")
    q = quality_checks(t, tt)
    if route_filter:  # stops.txt covers the whole feed, so this check only means something unfiltered
        q = q[q["Check"] != "Stops never served by any trip"]
    q.to_csv(OUT / "data_quality.csv", index=False, encoding="utf-8-sig")

    summary = pd.DataFrame({
        kind: {
            "Date analysed": d.isoformat(),
            "Scheduled trips": len(per_day[kind][0]),
            "Routes operating": per_day[kind][0]["route_id"].nunique(),
            "Peak trips running at once": int(curves[kind].max()),
            "Time of peak": f"{int(curves[kind].idxmax()):02d}:{int(curves[kind].idxmax() % 1 * 60):02d}",
            "Scheduled vehicle-km": f"{per_day[kind][0]['km'].sum():,.0f}",
            "Median scheduled speed (km/h)": f"{per_day[kind][0]['speed_kmh'].median():.1f}",
        } for kind, d in days.items()
    })
    summary.to_csv(OUT / "network_summary.csv", encoding="utf-8-sig")

    measures, no_sunday, issues = practical_measures(t, per_day, curves, label)
    measures.to_csv(OUT / "practical_measures.csv", index=False, encoding="utf-8-sig")
    no_sunday.to_csv(OUT / "busy_routes_without_sunday_service.csv", index=False, encoding="utf-8-sig")
    issues.to_csv(OUT / "feed_issues_to_fix.csv", index=False, encoding="utf-8-sig")

    c1 = chart_vehicles(curves)
    c2 = chart_speed(k, label)
    c3 = chart_headway_heatmap(tt, k, label)
    c4, busiest = chart_busiest_stops(st, t["stops"])
    busiest.to_csv(OUT / "busiest_stops_weekday.csv", encoding="utf-8-sig")

    agency = t.get("agency", pd.DataFrame())
    agency_names = ", ".join(agency["agency_name"]) if "agency_name" in agency else ""
    start, end = feed_window(t)
    show = k[[label, "trips", "first_dep", "last_arr", "span_h", "peak_headway_min", "km", "minutes", "speed_kmh", "vehicle_km"]].head(25)
    show.columns = ["Route", "Trips", "First", "Last", "Span (h)", "AM peak headway (min)", "Length (km)",
                    "Run time (min)", "Speed (km/h)", "Vehicle-km"]
    html = (ROOT / "src" / "report_template.html").read_text(encoding="utf-8").format(
        feed=feed.name, agencies=agency_names, start=start.isoformat(), end=end.isoformat(),
        filter=(", ".join(agency.loc[agency["agency_id"].isin(t["routes"]["agency_id"]), "agency_name"]) + " routes"
                if route_filter and "agency_id" in agency else (route_filter or "all routes in the feed")),
        summary=summary.to_html(border=0, classes="t"),
        measures=measures.to_html(border=0, classes="t", index=False),
        no_sunday=no_sunday.rename(columns={"route": "Route", "weekday_trips": "Weekday trips"}).to_html(border=0, classes="t", index=False),
        n_issues=f"{len(issues):,}", c1=c1, c2=c2, c3=c3, c4=c4,
        routes=html_table(show.reset_index(drop=True)), quality=q.to_html(border=0, classes="t", index=False),
        generated=datetime.now().strftime("%d %B %Y"))
    findings = ROOT / "src" / "findings.html"
    if findings.exists():
        html = html.replace("<!--FINDINGS-->", findings.read_text(encoding="utf-8"))
    (OUT / "report.html").write_text(html, encoding="utf-8")
    print("Report:", OUT / "report.html")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else None)
