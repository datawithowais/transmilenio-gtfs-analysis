# TransMilenio, Bogotá: scheduled service analysis from open GTFS data

What a BRT network's published timetable says about its service: fleet in use through the day, frequency, speed, the busiest stations and the quality of the data itself. It uses only the open static GTFS feed, with no operator data.

**Read the report online:** https://datawithowais.github.io/transmilenio-gtfs-analysis/output/report.html The KPI tables are CSV files in [`output/`](output/).

![Scheduled trips running through the day](output/charts/vehicles_in_service.png)

## Findings (trunk and dual routes, feed of 27 October 2026)

- **A two-peak operation.** On a weekday the trunk network runs 19,851 trips on 126 routes and 434,000 scheduled vehicle-km. Up to 1,865 trips run at the same time (18:10), against about 900 at midday, so the fleet is sized for two short peaks.
- **Stop spacing drives speed.** Trips that stop at fewer than 0.6 stations per km run at a median 23.7 km/h, while trips that stop more than once per km run at 17.7 km/h. Routes that run partly in mixed traffic are the slowest group (17.8 against 21.4 km/h).
- **Sunday service falls steeply.** Sunday has 48% of weekday trips and 29% of the weekday peak buses.
- **The central interchange is the pressure point.** Ricaurte has 5,137 scheduled departures a weekday and Avenida Jiménez 4,417.
- **The feed needs fixes before it is used for performance measurement.** On four routes the shapes and timetables disagree, giving impossible scheduled speeds of 50 to 67 km/h. A further 17 trips exceed 60 km/h, and two stops are duplicated.

## What the code measures

| Measure | How |
|---|---|
| Typical day | The weekday, Saturday and Sunday with the most trips in the five weeks after publication, which avoids public holidays |
| Trips running at once | Trip start and end times at 5-minute steps; this gives the minimum fleet in service before spares |
| Peak headway | Median gap between departures from the first stop, 06:00 to 09:00 |
| Scheduled speed | Shape length (haversine over shape points) divided by scheduled run time |
| Span, vehicle-km, departures per hour | Per route, from trips and shapes |
| Busiest stations | Departures summed to the parent station |
| Data quality | Missing coordinates, trips without shapes, routes without trips, implausible speeds, duplicate stops |

## Run it

```
pip install pandas matplotlib
python src/gtfs_brt.py data/raw/GTFS_20261027.zip "agency_id=1|6"
```

The second argument is optional. It keeps only some routes; here, agencies 1 (TransMilenio trunk) and 6 (dual services). Leave it out to analyse the whole feed. The large `stop_times.txt` file is read in chunks, so the feed of about 600 MB (uncompressed) runs in under a minute on a laptop.

Get the feed from the [TransMilenio open data portal](https://datosabiertos-transmilenio.hub.arcgis.com/) (search "GTFS") and put the zip in `data/raw/`. The feed is not stored in this repository.

## Data and licence

Data: TransMilenio S.A., static GTFS feed, published under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) through Bogotá's open data portal. The derived tables and charts in `output/` are shared under the same licence. Code: MIT.

This is an independent analysis of the published timetable. It does not describe actual operations or ridership.

## Author

Muhammad Owais: data scientist for public transport and mobility, with eleven years in BRT and electric bus operations.
