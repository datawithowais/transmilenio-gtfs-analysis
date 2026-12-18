# TransMilenio, Bogotá: scheduled service analysis from open GTFS data

What a BRT network's published timetable says about its service: fleet in use through the day, frequency, speed, the busiest stations and the quality of the data itself. It uses only the open static GTFS feed, with no operator data.

**Read the report online:** https://datawithowais.github.io/transmilenio-gtfs-analysis/output/report.html

The KPI tables are CSV files in [`output/`](output/). The list of feed errors to correct is [`output/feed_issues_to_fix.csv`](output/feed_issues_to_fix.csv).

![Scheduled trips running through the day](output/charts/vehicles_in_service.png)

## Findings and actions (trunk and dual routes, feed of 27 October 2026)

- **The fleet is sized for two short peaks.** Up to 1,865 trips run at once on a weekday, against about 900 at midday, so 969 buses are not needed between 11:00 and 14:00. *Action:* plan maintenance and driver breaks into that window. Peak-spreading measures reduce the fleet that has to be bought.
- **Speed is the largest lever on cost.** Trips with sparse stops run at 23.7 km/h against 17.7 km/h for all-stop patterns. If the 58 routes slower than the 20 km/h median ran at the median, they would need about 1,800 fewer bus-hours a weekday (8% of all scheduled hours). *Action:* target those routes first with bus priority, express patterns and faster boarding.
- **Sunday service is cut by withdrawing routes.** 9 of the 25 busiest weekday routes do not run on Sunday, while the routes that do run keep similar frequencies. *Action:* test a lower-frequency Sunday service on the busiest withdrawn routes.
- **The central interchange carries the heaviest schedule.** Ricaurte has 5,137 scheduled departures a weekday and Avenida Jiménez 4,417. *Action:* put these stations first in capacity and dwell-time monitoring.
- **The feed has errors to fix before anyone is paid on it.** 14 trips on route MK86 are scheduled above 60 km/h, four low-volume routes have shapes that disagree with their timetables, and two stops are duplicated. All 24 items are listed in [`output/feed_issues_to_fix.csv`](output/feed_issues_to_fix.csv), ready to send to the publisher.

## Electric bus feasibility (second study on the same feed)

**Read it online:** https://datawithowais.github.io/transmilenio-gtfs-analysis/output/ebus/

[`src/ebus_feasibility.py`](src/ebus_feasibility.py) chains the weekday trips into about 2,300 bus duties, close to the real trunk fleet, including empty running between stations. It then tests each duty against battery ranges of 200, 250 and 300 km.

- **The timetable already suits today's battery buses.** With 250 km of usable range, 94% of duties work on overnight depot charging alone, 6% need one top-up during a long terminal layover, and only 11 need more. The median bus covers 198 km a day.
- **Plan for an aged battery.** At 200 km, only 53% of duties manage on depot charging alone. Specify 250 km usable range at end of battery life, or plan terminal chargers from the start.
- **Depot power is the critical path.** A weekday needs about 613 MWh. If every bus plugs in on return, up to 919 charge at once (138 MW), against 346 MW for one charger per bus. Grid connections and charging management take longer than buying buses.
- **Start with the shorter-day routes.** On F23, E42, J74, 7 and 1, three quarters of duties work on depot charging alone even at 200 km.

![Charging strategy by battery range](output/ebus/charts/scenarios.png)

All assumptions (energy per km, charger power, layovers, empty running) sit at the top of the script.

## What the code measures

| Measure | How |
|---|---|
| Typical day | The weekday, Saturday and Sunday with the most trips in the five weeks after publication, which avoids public holidays |
| Trips running at once | Trip start and end times at 5-minute steps; this gives the minimum fleet in service before spares |
| Peak headway | Median gap between departures from the first stop, 06:00 to 09:00 |
| Scheduled speed | Shape length (haversine over shape points) divided by scheduled run time |
| Span, vehicle-km, departures per hour | Per route, from trips and shapes |
| Busiest stations | Departures summed to the parent station |
| Data quality | Missing coordinates, trips without shapes, routes without trips, implausible speeds, duplicate stops; every issue listed by trip ID |
| Planning numbers | Fleet with spares, buses idle at midday, bus-hours saved if slow routes reached the median speed, busy routes with no Sunday service |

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
