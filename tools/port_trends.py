#!/usr/bin/env python3
"""
Download charts for PortMaster's Discover screen, made from port_stats.json.

port_stats.json holds each port's total downloads so far. This keeps a daily history of how many downloads each port
got over the last few weeks (port_stats_history.json), and from it writes:

- port_trends.json: each port's downloads over the last 7 and 30 days, its total, and its trending and new-port
  scores, plus the shelves the Discover screen shows (Trending, New & Popular, ..., one per genre), for newer
  PortMaster GUIs (and anything else that wants them).

featured_ports.json (the hand-made lists) is not touched: older PortMasters, and themes without a Discover screen,
keep showing it.

    python3 tools/port_trends.py              # once a day: update everything (does nothing if it already ran today)
    python3 tools/port_trends.py --force      # run even if it already ran today
    python3 tools/port_trends.py --bootstrap  # rebuild the history from the git history of port_stats.json
    python3 tools/port_trends.py --dry-run    # print the charts, write nothing
    python3 tools/port_trends.py --backtest 12  # print the charts as of each of the last 12 Sundays

Standard library only (it runs in the port_stats workflow and on anyone's machine).
"""

import argparse
import datetime
import json
import math
import subprocess
import sys

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

STATS_FILE = ROOT / 'port_stats.json'
PORTS_FILE = ROOT / 'ports.json'
## The Discover screen's shelves: discover/shelves.json (their order and what each shows), and a file for each
## hand-made one (Port of the Month, seasonal ones). See build_shelves().
DISCOVER_DIR = ROOT / 'discover'
SHELVES_FILE = DISCOVER_DIR / 'shelves.json'

## What a ranked shelf can rank by: port_trends.json's numbers for each port.
SHELF_FIELDS = ('trend', 'new', 'd7', 'd30', 'total')
HISTORY_FILE = ROOT / 'port_stats_history.json'
TRENDS_FILE = ROOT / 'port_trends.json'

## Daily history kept, in days. Trending needs 35, new ports 45. (A backtest rebuilds a longer one from git, as can
## monthly figures if a "best of the month" list is ever wanted.)
KEEP_DAYS = 63

## Ports per list when printing the charts.
LIST_LENGTH = 30

## Trending: downloads in the last 7 days against the 28 days before.
TREND_RECENT = 7
TREND_BASELINE = 28
## Added to the expected downloads under the square root, so a port going from 3 to 12 downloads isn't top.
TREND_DAMPING = 50
## At least this many downloads in the last 7 days to be trending at all.
TREND_MIN_RECENT = 70

## New & popular: ports added in the last NEW_DAYS days.
NEW_DAYS = 45


## Sanity checks before anything is written (see check_sane).
MIN_PORTS_WITH_DOWNLOADS = 200
MAX_DATA_AGE_DAYS = 3
MAX_WEEKLY_DROP = 0.7

TREND_FORMAT = 1

## Dates and times.

def utc(text):
    when = datetime.datetime.fromisoformat(text.replace('Z', '+00:00'))
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return when.astimezone(datetime.timezone.utc)


def day_start(day):
    return datetime.datetime(day.year, day.month, day.day, tzinfo=datetime.timezone.utc)


def parse_day(text):
    return datetime.date.fromisoformat(text)


## The history.

def empty_history():
    return {
        'version': 1,
        'last': None,
        'start': None,
        'days': 0,
        'daily': {},
        }


def load_json(path, default=None):
    if not path.is_file():
        return default
    with path.open('r') as fh:
        return json.load(fh)


def stats_counts(stats):
    """The {port: downloads} part of port_stats.json, numbers only."""
    ports = stats.get('ports', {}) if isinstance(stats, dict) else {}
    return {
        name: count
        for name, count in ports.items()
        if isinstance(count, int) and not isinstance(count, bool)}


def extend_days(history, last_day):
    """Make the daily arrays reach last_day."""
    if history['start'] is None:
        history['start'] = last_day.isoformat()
        history['days'] = 1
        return

    start = parse_day(history['start'])
    want = (last_day - start).days + 1
    if want > history['days']:
        extra = want - history['days']
        for counts in history['daily'].values():
            counts.extend([0] * extra)
        history['days'] = want


def add_snapshot(history, when, counts):
    """
    Spread the downloads since the last snapshot over the days between the two, in proportion to the time each day
    covers. A drop in a port's total (an asset deleted from a release) counts as no downloads.
    """
    last = history['last']
    history['last'] = {'time': when.isoformat(), 'ports': counts}

    if last is None:
        extend_days(history, when.date())
        return

    then = utc(last['time'])
    if when <= then:
        return

    extend_days(history, when.date())
    start = parse_day(history['start'])
    span = (when - then).total_seconds()

    ## The fraction of the span that has passed by the end of each day it covers.
    pieces = []
    day = then.date()
    while day <= when.date():
        end = min(when, day_start(day + datetime.timedelta(days=1)))
        pieces.append((day, (end - then).total_seconds() / span))
        day += datetime.timedelta(days=1)

    old_counts = last['ports']
    for name, count in counts.items():
        delta = count - old_counts.get(name, 0)
        if delta <= 0:
            continue

        daily = history['daily'].get(name)
        if daily is None:
            daily = history['daily'][name] = [0] * history['days']

        given = 0
        for day, fraction in pieces:
            share = round(delta * fraction) - given
            if share <= 0:
                continue
            given += share

            index = (day - start).days
            if index >= 0:
                daily[index] += share


def trim_history(history, keep_days):
    if history['start'] is None or history['days'] <= keep_days:
        return

    drop = history['days'] - keep_days
    history['start'] = (parse_day(history['start']) + datetime.timedelta(days=drop)).isoformat()
    history['days'] = keep_days
    for name in list(history['daily']):
        counts = history['daily'][name][drop:]
        if any(counts):
            history['daily'][name] = counts
        else:
            del history['daily'][name]


def git(*args):
    return subprocess.check_output(('git', '-C', str(ROOT)) + args)


def stats_snapshot_time():
    """When the current port_stats.json was made: its last commit, or now if it has changed since."""
    changed = subprocess.call(('git', '-C', str(ROOT), 'diff', '--quiet', 'HEAD', '--', STATS_FILE.name))
    if changed == 0:
        text = git('log', '-1', '--format=%cI', '--', STATS_FILE.name).decode().strip()
        if text:
            return utc(text)

    return datetime.datetime.now(datetime.timezone.utc)


def git_snapshots(until=None):
    """(time, counts) for every commit of port_stats.json, oldest first."""
    log = git('log', '--reverse', '--format=%H %cI', '--', STATS_FILE.name).decode().split('\n')
    commits = []
    for line in log:
        if not line.strip():
            continue
        sha, when = line.split()
        when = utc(when)
        if until is not None and when >= until:
            break
        commits.append((sha, when))

    batch = subprocess.Popen(
        ('git', '-C', str(ROOT), 'cat-file', '--batch'),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    for sha, when in commits:
        batch.stdin.write(f'{sha}:{STATS_FILE.name}\n'.encode())
        batch.stdin.flush()
        header = batch.stdout.readline().decode().split()
        if len(header) < 3 or header[1] == 'missing':
            continue
        data = batch.stdout.read(int(header[2]))
        batch.stdout.read(1)

        try:
            counts = stats_counts(json.loads(data))
        except ValueError:
            continue

        yield when, counts

    batch.stdin.close()
    batch.wait()


def bootstrap(until=None, keep_days=KEEP_DAYS):
    history = empty_history()
    for when, counts in git_snapshots(until):
        add_snapshot(history, when, counts)
        trim_history(history, keep_days)
    return history


## The charts.

class Window:
    """Sums of a history's daily downloads in windows that end at the start of `end` (whole days only)."""

    def __init__(self, history, end):
        self.history = history
        self.end = end
        self.start = parse_day(history['start']) if history['start'] else end

    def index(self, day):
        return (day - self.start).days

    def days(self, name, first, last):
        """Downloads on days first..last (dates, last not included)."""
        daily = self.history['daily'].get(name)
        if daily is None:
            return 0
        lo = max(0, self.index(first))
        hi = max(0, min(len(daily), self.index(last)))
        return sum(daily[lo:hi])

    def last(self, name, days, skip=0):
        """Downloads in the `days` days before the end, leaving out the last `skip` days."""
        last = self.end - datetime.timedelta(days=skip)
        return self.days(name, last - datetime.timedelta(days=days), last)

    def covers(self, days):
        return self.index(self.end) >= days


def port_attr(port, key, default=None):
    attr = port.get('attr')
    if not isinstance(attr, dict):
        return default
    return attr.get(key, default)


def date_added(port):
    try:
        return parse_day(port['source']['date_added'])
    except (KeyError, TypeError, ValueError):
        return None


def chart_ports(ports_json, end):
    """The ports that can be in a chart as of `end`: in ports.json, not experimental, added before `end`."""
    result = {}
    for name, port in ports_json.get('ports', {}).items():
        if not isinstance(port, dict) or port_attr(port, 'exp', False):
            continue
        added = date_added(port)
        if added is not None and added >= end:
            continue
        result[name] = port
    return result


def compute_scores(history, ports_json, totals, end):
    """{port: scores} as of the start of `end`."""
    window = Window(history, end)
    ports = chart_ports(ports_json, end)
    trend_ok = window.covers(TREND_RECENT + TREND_BASELINE)

    ## How much busier the whole site was this week than in the weeks before, so a busy week doesn't make every
    ## port look like it's trending.
    site_recent = sum(window.last(name, TREND_RECENT) for name in ports)
    site_baseline = sum(window.last(name, TREND_BASELINE, skip=TREND_RECENT) for name in ports)
    site_factor = (site_recent / (site_baseline * TREND_RECENT / TREND_BASELINE)) if site_baseline else 1.0

    scores = {}
    for name, port in ports.items():
        d7 = window.last(name, 7)
        d30 = window.last(name, 30)
        entry = {
            'd7': d7,
            'd30': d30,
            'total': totals.get(name, 0),
            }

        added = date_added(port)
        age = (end - added).days if added is not None else None

        if age is not None and age < NEW_DAYS:
            ## Downloads per day since it was added; the launch day's spike left out once there are 3 days.
            first = added + datetime.timedelta(days=1) if age >= 3 else added
            days = max(1, (end - first).days)
            entry['new'] = round(window.days(name, first, end) / days, 1)

        elif trend_ok and (age is None or age >= TREND_RECENT + TREND_BASELINE) and d7 >= TREND_MIN_RECENT:
            expected = window.last(name, TREND_BASELINE, skip=TREND_RECENT) * TREND_RECENT / TREND_BASELINE
            expected *= site_factor
            entry['trend'] = round((d7 - expected) / math.sqrt(expected + TREND_DAMPING), 2)

        scores[name] = entry

    return scores


def top(scores, key, length=LIST_LENGTH, only=None):
    picked = [
        (entry[key], name)
        for name, entry in scores.items()
        if entry.get(key, 0) > 0 and (only is None or only(name))]
    picked.sort(key=lambda item: (-item[0], item[1]))
    return [name for _, name in picked[:length]]


class ShelfError(Exception):
    pass


def hand_made_shelf(shelf_id, ports_json, end):
    """
    discover/<id>.json, a hand-made shelf, or None when it isn't shown (out of its months, or no ports):

        {"name": "Port of the Month", "description": "...", "months": [10], "ports": ["rota.zip", ...]}

    months (optional, 1-12): only shown in those months, for seasonal shelves. ports: shown in this order; ones not
    in ports.json are left out (with a warning).
    """
    shelf_file = DISCOVER_DIR / f"{shelf_id}.json"
    try:
        data = json.loads(shelf_file.read_text())
    except (OSError, ValueError) as err:
        raise ShelfError(f"{shelf_file.name}: {err}")

    if not isinstance(data, dict) or not isinstance(data.get('name'), str) or not isinstance(data.get('ports'), list):
        raise ShelfError(f"{shelf_file.name}: needs a \"name\" and a \"ports\" list")

    months = data.get('months')
    if isinstance(months, list) and months and end.month not in months:
        return None

    known = ports_json.get('ports', {})
    ports = []
    for port_name in data['ports']:
        if port_name in known and port_name not in ports:
            ports.append(port_name)
        else:
            print(f"Warning: {shelf_file.name}: unknown or repeated port {port_name!r}", file=sys.stderr)

    if not ports:
        return None

    description = data.get('description')
    return {
        'id': shelf_id,
        'name': data['name'],
        'description': description if isinstance(description, str) else "",
        'ports': ports,
        }


def ranked_shelf(entry):
    if entry.get('field') not in SHELF_FIELDS:
        raise ShelfError(f"shelf {entry.get('id')!r}: \"field\" must be one of {', '.join(SHELF_FIELDS)}")

    shelf = {
        'id': entry['id'],
        'name': entry.get('name') or entry['id'],
        'description': entry.get('description', ""),
        'field': entry['field'],
        }
    if entry.get('filters'):
        shelf['filters'] = list(entry['filters'])

    return shelf


def genre_shelves(entry, scores, ports_json):
    """One ranked shelf per genre in the entry's "genres" ({genre: {"name", "description"}}), for each genre with at
    least "min_ports" ports with a score: ids "genre-<genre>", ranked by the entry's "field"."""
    ports = ports_json.get('ports', {})
    field = entry.get('field', 'd30')
    min_ports = entry.get('min_ports', 5)
    result = []
    for genre, info in (entry.get('genres') or {}).items():
        def in_genre(port_name, genre=genre):
            return genre in (port_attr(ports.get(port_name, {}), 'genres') or [])

        if len(top(scores, field, only=in_genre)) < min_ports:
            continue

        result.append(ranked_shelf({
            'id': f"genre-{genre}",
            'name': info.get('name', genre),
            'description': info.get('description', ""),
            'field': field,
            'filters': [genre] + list(entry.get('filters') or []),
            }))

    return result


def build_shelves(scores, ports_json, end):
    """
    The Discover screen's shelves, in discover/shelves.json's order. Each of its entries is one of:

    - ranked: {"id", "name", "description", "field", "filters"}: a GUI ranks the ports the device can run by `field`
      (a port_trends.json number, highest first), keeping those that match every one of `filters` (PortMaster's port
      filters: a genre, 'rtr', '!rtr').
    - genres: {"id", "field", "min_ports", "genres": {genre: {"name", "description"}}}: a ranked shelf per genre.
    - hand-made: {"id"} alone: discover/<id>.json (hand_made_shelf), shown as {"id", "name", "description", "ports"}.

    Raises ShelfError when shelves.json (or a shelf file) can't be used, so nothing is published.
    """
    try:
        entries = json.loads(SHELVES_FILE.read_text()).get('shelves')
    except (OSError, ValueError, AttributeError) as err:
        raise ShelfError(f"{SHELVES_FILE.name}: {err}")

    if not isinstance(entries, list):
        raise ShelfError(f"{SHELVES_FILE.name}: needs a \"shelves\" list")

    shelves = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get('id'), str):
            raise ShelfError(f"{SHELVES_FILE.name}: every shelf needs an \"id\": {entry!r}")

        if 'genres' in entry:
            shelves.extend(genre_shelves(entry, scores, ports_json))
        elif 'field' in entry:
            shelves.append(ranked_shelf(entry))
        else:
            shelf = hand_made_shelf(entry['id'], ports_json, end)
            if shelf is not None:
                shelves.append(shelf)

    listed = {entry['id'] for entry in entries}
    for shelf_file in sorted(DISCOVER_DIR.glob('*.json')):
        if shelf_file != SHELVES_FILE and shelf_file.stem not in listed:
            print(f"Warning: {shelf_file.name} isn't in {SHELVES_FILE.name}, so it isn't shown", file=sys.stderr)

    return shelves


def check_sane(scores, history, end, now, old_trends):
    """Reasons not to publish these charts (broken stats, a stopped history), or an empty list."""
    problems = []

    with_downloads = sum(1 for entry in scores.values() if entry['d30'] > 0)
    if with_downloads < MIN_PORTS_WITH_DOWNLOADS:
        problems.append(f"only {with_downloads} ports have downloads in the last 30 days")

    last = utc(history['last']['time']) if history.get('last') else None
    if last is None or (now - last).days > MAX_DATA_AGE_DAYS:
        problems.append(f"the newest download figures are from {last}")

    if not Window(history, end).covers(TREND_RECENT + TREND_BASELINE):
        problems.append(f"the history starts {history['start']}, not enough for trending")

    week = sum(entry['d7'] for entry in scores.values())
    old_week = old_trends.get('downloads_7d') if isinstance(old_trends, dict) else None
    if isinstance(old_week, int) and old_week > 0 and week < old_week * (1 - MAX_WEEKLY_DROP):
        problems.append(f"downloads this week fell from {old_week} to {week}")

    return problems



def trends_json(scores, shelves, end, now):
    return {
        'version': TREND_FORMAT,
        'generated': now.replace(microsecond=0).isoformat(),
        'as_of': end.isoformat(),
        'downloads_7d': sum(entry['d7'] for entry in scores.values()),
        'shelves': shelves,
        'ports': {name: scores[name] for name in sorted(scores)},
        }


## Output.

def print_shelves(shelves, scores, ports_json, rows=10):
    ports = ports_json.get('ports', {})
    for shelf in shelves:
        filters = shelf.get('filters', [])

        def matches(name):
            attr = ports.get(name, {}).get('attr', {})
            for f in filters:
                if f == 'rtr' and not attr.get('rtr'):
                    return False
                if f == '!rtr' and attr.get('rtr'):
                    return False
                if f not in ('rtr', '!rtr') and f not in (attr.get('genres') or []):
                    return False
            return True

        print(f"{shelf['name']} ({shelf['id']}): {shelf['description']}")
        if 'ports' in shelf:
            for rank, name in enumerate(shelf['ports'][:rows], 1):
                print(f"  {rank:2}. {port_attr(ports.get(name, {}), 'title', name)}")
            continue

        for rank, name in enumerate(top(scores, shelf['field'], length=rows, only=matches), 1):
            title = port_attr(ports.get(name, {}), 'title', name)
            entry = scores[name]
            print(f"  {rank:2}. {title[:34]:34} {shelf['field']}={entry.get(shelf['field'])}  d7={entry['d7']} d30={entry['d30']}")


def write_json(path, data, **kwargs):
    with path.open('w') as fh:
        json.dump(data, fh, **kwargs)
        fh.write('\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--bootstrap', action='store_true', help="rebuild the history from git")
    parser.add_argument('--dry-run', action='store_true', help="print the charts, write nothing")
    parser.add_argument('--force', action='store_true', help="run even if it already ran today")
    parser.add_argument('--backtest', type=int, metavar='WEEKS', help="print the charts as of the last WEEKS Sundays")
    args = parser.parse_args()

    now = datetime.datetime.now(datetime.timezone.utc)
    ports_json = load_json(PORTS_FILE, {})
    old_trends = load_json(TRENDS_FILE, {})

    if args.backtest:
        today = now.date()
        sunday = today - datetime.timedelta(days=(today.weekday() + 1) % 7)
        history = bootstrap(keep_days=TREND_RECENT + TREND_BASELINE + 7 * args.backtest + 7)
        totals = history['last']['ports']
        for week in range(args.backtest - 1, -1, -1):
            end = sunday - datetime.timedelta(days=7 * week)
            scores = compute_scores(history, ports_json, totals, end)
            print(f"===== As of {end} =====")
            shelves = build_shelves(scores, ports_json, end)
            print_shelves([shelf for shelf in shelves if shelf['id'] in ('trending', 'new', 'month')], scores, ports_json)
        return 0

    snapshot_time = stats_snapshot_time()
    end = snapshot_time.date()

    if not (args.force or args.bootstrap or args.dry_run) and old_trends.get('as_of') == end.isoformat():
        print(f"Charts for {end} are already made.")
        return 0

    if args.bootstrap:
        print("Rebuilding the history from git.")
        history = bootstrap()
    else:
        history = load_json(HISTORY_FILE) or empty_history()

    counts = stats_counts(load_json(STATS_FILE, {}))
    add_snapshot(history, snapshot_time, counts)
    trim_history(history, KEEP_DAYS)

    scores = compute_scores(history, ports_json, counts, end)
    try:
        shelves = build_shelves(scores, ports_json, end)
        shelf_problem = None
    except ShelfError as err:
        shelves, shelf_problem = [], f"the shelves: {err}"

    if args.dry_run:
        print(f"Charts as of {end} (history {history['start']}, {history['days']} days):")
        print_shelves(shelves, scores, ports_json)
        for problem in check_sane(scores, history, end, now, old_trends) + ([shelf_problem] if shelf_problem else []):
            print(f"Would not publish: {problem}")
        return 0

    write_json(HISTORY_FILE, history, separators=(',', ':'), sort_keys=True)

    problems = check_sane(scores, history, end, now, old_trends) + ([shelf_problem] if shelf_problem else [])
    if problems:
        for problem in problems:
            print(f"Not publishing the charts: {problem}", file=sys.stderr)
        return 1

    write_json(TRENDS_FILE, trends_json(scores, shelves, end, now), separators=(',', ':'))

    print(f"Charts for {end} written.")
    return 0


if __name__ == '__main__':
    sys.exit(main())
