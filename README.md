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

### Editing the shelves

**`discover_shelves.json`** lists every Discover shelf, in order (`{"shelves": [...]}`). Each entry:

- **Ranked**: `{"name", "description", "field", "filters"}`. Devices rank the ports they can run by `field`
  (`trend`, `new`, `d7`, `d30`, `total`, or `added` / `updated`: newest first), keeping those matching every one of the `filters` (a genre, `rtr`, `!rtr`).
- **Porter**: `{"name", "description", "porter": "Cebion"}`. That porter's ports, ranked by `field` (default `d30`).
- **Genres**: `{"genres": {"action": {"name", "description"}, ...}, "field", "min_ports"}`. A ranked shelf for each
  genre with at least `min_ports` ports.
- **Hand-made**: `{"name", "description", "ports": [...]}`. These ports in this order (Port of the Month, a style
  such as Metroidvanias, a season).

Any entry can have an `id` (default: made from its name) and **`requires`**, conditions that must all hold:
`[["date.month", "==", 2], ["date.day", ">=", 8], ["date.day", "<=", 18]]`. Values: `date.year`, `date.month`,
`date.day`, `date.weekday` (1 Monday .. 7 Sunday). Operators: `==`, `!=`, `<`, `<=`, `>`, `>=`, `in` (a list).

An entry with a mistake is skipped with a warning; the others still publish. A change to `discover_shelves.json`
is published within minutes (the `discover_shelves` workflow rebuilds just the shelves, over today's figures), and
every port_stats run does the same; the download figures themselves update once a day. Locally:
`python3 tools/port_trends.py --shelves`; `--dry-run` shows the shelves and any warnings.
To add a Port of the Month, put it first in the `potm` shelf's `ports`.

`featured_ports.json` is not touched: older PortMasters and themes without a Discover screen show those lists.

It won't publish if the figures look broken (few ports with downloads, data older than 3 days, a 70% drop in a
week); the job fails and yesterday's `port_trends.json` stays. `--dry-run` prints the shelves, `--backtest 12` shows
them as of each of the last 12 Sundays, `--bootstrap` rebuilds the history from the git history of `port_stats.json`.
