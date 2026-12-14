# PortMaster-Info

This is a collection of json files used in various PortMaster utilities.

This is **not** a database.


# File Info

|  File Name                | Description of file                                                            |
|---------------------------|--------------------------------------------------------------------------------|
| `port_lists.json`         | Lists created by the community to wrangle the massive ports lists              |
| `port_info.json`          | Information about ports that is used by harbourmaster                          |
| `port_stats.json`         | The number of downloads for ports and total downloads so far from github.      |
| `port_stats_raw.json`     | Cache so we don't have to hammer github to update the `ports_stats.json` file. |
| `porters.json`            | Information about porters                                                      |
| `featured_ports.json`     | Hand-made featured ports lists, for PortMasters (and themes) without the Discover screen. |
| `port_stats_history.json` | Downloads per port per day, the last few weeks. Kept by `tools/port_trends.py`. |
| `port_trends.json`        | Each port's downloads over 7 and 30 days, total, trending / new scores, and the Discover screen's shelves. |
| `sources.json`            | Sources for ports.                                                             |


# Download charts

`tools/port_trends.py` runs once a day in the `port_stats` workflow. It turns the download counts into a daily
history and writes `port_trends.json`: each port's figures, and the shelves of PortMaster's Discover screen
(Trending, New & Popular, Top This Month, Top Ready to Run, All-Time Top, then one per genre).
A shelf names a figure to rank by and PortMaster's port filters (a genre, `rtr`, `!rtr`); each device ranks the
ports it can run. Change the shelves here and every new PortMaster shows them, no release needed.

- Trending: downloads in the last 7 days against the 28 before, `(d7 - expected) / sqrt(expected + 50)`, with
  `expected` scaled by how busy the whole site was that week. At least 70 downloads in the week; ports added in
  the last 35 days go in New & Popular instead.
- New & Popular: downloads per day since the port was added (launch day left out), ports added in the last 45 days.
- Top This Month / genre shelves: downloads in the last 30 days. All-Time: total downloads. (No weekly list: at
  the top, a week's and a month's downloads rank the same ports; Trending covers the week.)

Hand-made shelves go in `discover/`, one JSON file each (the file's name is the shelf's id):

```json
{
    "name": "Port of the Month",
    "description": "PortMaster's Port of the Month picks, newest first.",
    "position": 1,
    "ports": ["rollingbird.zip", "growseedpinball.zip", "..."]
}
```

- `position`: where the shelf goes among the ranked shelves (Trending, New & Popular, ...); 0 is the top, 1 is after Trending.
- `months` (optional, 1-12): only shown in those months, eg `[10]` for Halloween, `[12]` for Christmas.
- `ports`: shown in this order, filtered to what each device can run. A shelf with none isn't shown.

To add a Port of the Month, put it first in `discover/potm.json`. The change shows on devices after the next daily
run (or run `python3 tools/port_trends.py --force`).

`featured_ports.json` is not touched: older PortMasters and themes without a Discover screen show those lists.

It won't publish if the figures look broken (few ports with downloads, data older than 3 days, a 70% drop in a
week); the job fails and yesterday's `port_trends.json` stays. `--dry-run` prints the shelves, `--backtest 12` shows
them as of each of the last 12 Sundays, `--bootstrap` rebuilds the history from the git history of `port_stats.json`.
