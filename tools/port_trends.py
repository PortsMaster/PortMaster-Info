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

    python3 tools/port_trends.py              # the figures once a day; on later runs only the shelves
    python3 tools/port_trends.py --force      # run even if it already ran today
    python3 tools/port_trends.py --shelves    # only rebuild the shelves (discover_shelves.json), over today's figures
    python3 tools/port_trends.py --bootstrap  # rebuild the history from the git history of port_stats.json
    python3 tools/port_trends.py --dry-run    # print the charts, write nothing
    python3 tools/port_trends.py --backtest 12  # print the charts as of each of the last 12 Sundays

Standard library only (it runs in the port_stats workflow and on anyone's machine).
"""

import argparse
import datetime
import json
import math
import re
import subprocess
import sys

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

STATS_FILE = ROOT / 'port_stats.json'
PORTS_FILE = ROOT / 'ports.json'
## The Discover screen's shelves, in order, and what each shows. See build_shelves().
SHELVES_FILE = ROOT / 'discover_shelves.json'

## What a ranked shelf can rank by: port_trends.json's numbers for each port.
SHELF_FIELDS = ('trend', 'new', 'd7', 'd30', 'total', 'added', 'updated')
## Fields devices rank by the port's own dates (newest first) instead of port_trends.json's numbers.
SHELF_DATE_FIELDS = ('added', 'updated')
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


## "requires" conditions: [value, operator, operand], eg ["date.month", "==", 12].
SHELF_OPERATORS = {
    '==': lambda a, b: a == b, '!=': lambda a, b: a != b,
    '<': lambda a, b: a < b, '<=': lambda a, b: a <= b,
    '>': lambda a, b: a > b, '>=': lambda a, b: a >= b,
    'in': lambda a, b: a in b,
    }


def shelf_values(end):
    """What "requires" conditions can test."""
    return {
        'date.year': end.year, 'date.month': end.month, 'date.day': end.day,
        'date.weekday': end.isoweekday(),  ## 1 Monday .. 7 Sunday
        }


def shelf_number(value):
    if isinstance(value, list):
        return [shelf_number(item) for item in value]
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def shelf_required(requires, values):
    """True if every condition holds; ShelfError for one that can't be checked."""
    for condition in requires or []:
        if not (isinstance(condition, list) and len(condition) == 3):
            raise ShelfError(f"a condition must be [value, operator, operand]: {condition!r}")

        name, operator, operand = condition
        if name not in values:
            raise ShelfError(f"unknown value {name!r} (one of {', '.join(values)})")
        if operator not in SHELF_OPERATORS:
            raise ShelfError(f"unknown operator {operator!r} (one of {' '.join(SHELF_OPERATORS)})")

        try:
            if not SHELF_OPERATORS[operator](values[name], shelf_number(operand)):
                return False
        except TypeError as err:
            raise ShelfError(f"can't check {condition!r}: {err}")

    return True


def ranked_shelf(shelf_id, entry):
    field = entry.get('field')
    if field not in SHELF_FIELDS:
        raise ShelfError(f"\"field\" must be one of {', '.join(SHELF_FIELDS)}")

    filters = entry.get('filters') or []
    if not isinstance(filters, list) or not all(isinstance(value, str) for value in filters):
        raise ShelfError("\"filters\" must be a list of text")

    shelf = {'id': shelf_id, 'name': entry['name'], 'description': entry.get('description', ""), 'field': field}
    if filters:
        shelf['filters'] = list(filters)

    return shelf


def build_shelf(entry, scores, ports_json, values):
    """
    The shelves one discover_shelves.json entry makes (a list: a genres entry makes several, a shelf whose
    "requires" don't hold makes none). Raises ShelfError for an entry that can't be used.
    """
    if not isinstance(entry, dict):
        raise ShelfError("not an object")

    shelf_id = entry.get('id') or name_id(entry.get('name'))
    if not shelf_id:
        raise ShelfError("needs an \"id\" or a \"name\"")

    if not shelf_required(entry.get('requires'), values):
        return []

    if 'genres' in entry:
        ## A ranked shelf for each genre with enough ports: {"genres": {genre: {"name", "description"}}}.
        if not isinstance(entry['genres'], dict):
            raise ShelfError("\"genres\" must be an object")

        ports = ports_json.get('ports', {})
        field = entry.get('field', 'd30')
        result = []
        for genre, info in entry['genres'].items():
            info = info if isinstance(info, dict) else {}

            def in_genre(port_name, genre=genre):
                return genre in (port_attr(ports.get(port_name, {}), 'genres') or [])

            if len(top(scores, field, only=in_genre)) < entry.get('min_ports', 5):
                continue

            result.append(ranked_shelf(f"genre-{genre}", {
                'name': info.get('name', genre), 'description': info.get('description', ""),
                'field': field, 'filters': [genre] + list(entry.get('filters') or [])}))

        return result

    if not isinstance(entry.get('name'), str):
        raise ShelfError("needs a \"name\"")

    if 'porter' in entry:
        ## A porter's ports, ranked: PortMaster's port filters include porters.
        if not isinstance(entry['porter'], str):
            raise ShelfError("\"porter\" must be text")
        return [ranked_shelf(shelf_id, dict(entry, filters=[entry['porter'].casefold()] + list(entry.get('filters') or []),
                                            field=entry.get('field', 'd30')))]

    if 'ports' in entry:
        ## Hand-made: these ports, in this order.
        if not isinstance(entry['ports'], list):
            raise ShelfError("\"ports\" must be a list")

        known = ports_json.get('ports', {})
        ports = []
        for port_name in entry['ports']:
            if isinstance(port_name, str) and port_name in known and port_name not in ports:
                ports.append(port_name)
            else:
                print(f"Warning: shelf {shelf_id}: unknown or repeated port {port_name!r}", file=sys.stderr)

        if not ports:
            return []

        shelf = {'id': shelf_id, 'name': entry['name'], 'description': entry.get('description', ""), 'ports': ports}
        if entry.get('filters'):
            shelf['filters'] = list(entry['filters'])
        return [shelf]

    return [ranked_shelf(shelf_id, entry)]


def name_id(name):
    return re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-') if isinstance(name, str) else ""


def build_shelves(scores, ports_json, end):
    """
    The Discover screen's shelves, in discover_shelves.json's order ({"shelves": [entry, ...]}). An entry is:

    - ranked: {"name", "description", "field", "filters"}: devices rank the ports they can run by `field` (trend,
      new, d7, d30, total), keeping those matching every one of `filters` (port filters: a genre, 'rtr', '!rtr').
    - porter: {"name", "description", "porter": "..."}: that porter's ports, ranked by `field` (default d30).
    - genres: {"genres": {genre: {"name", "description"}}, "field", "min_ports"}: a ranked shelf per genre.
    - hand-made: {"name", "description", "ports": [...]}: those ports in that order.

    Each can have an "id" (default: from its name) and "requires": conditions that must all hold, eg
    [["date.month", "==", 12]] (values: date.year, date.month, date.day, date.weekday; operators: == != < <= > >= in).
    An entry with a mistake is skipped with a warning; ShelfError only when the file itself can't be read.
    """
    try:
        entries = json.loads(SHELVES_FILE.read_text()).get('shelves')
    except (OSError, ValueError, AttributeError) as err:
        raise ShelfError(f"{SHELVES_FILE.name}: {err}")

    if not isinstance(entries, list):
        raise ShelfError(f"{SHELVES_FILE.name}: needs a \"shelves\" list")

    values = shelf_values(end)
    shelves = []
    for number, entry in enumerate(entries, 1):
        try:
            shelves.extend(build_shelf(entry, scores, ports_json, values))
        ## A mistake in one shelf (a ShelfError, or a value of the wrong type it didn't check) skips just that one.
        except (ShelfError, TypeError, ValueError, KeyError, AttributeError) as err:
            label = entry.get('id') or entry.get('name') if isinstance(entry, dict) else None
            print(f"Warning: {SHELVES_FILE.name} shelf {number} ({label}): skipped, {err}", file=sys.stderr)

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



def refresh_shelves(old_trends, ports_json, day):
    """
    Rebuild just the shelves (discover_shelves.json) over the figures already in port_trends.json: the figures
    change once a day, the shelves whenever discover_shelves.json does. `day` is what "requires" check. Writes
    port_trends.json only when the shelves changed.
    """
    scores = old_trends.get('ports') if isinstance(old_trends, dict) else None
    if not isinstance(scores, dict) or not scores:
        print("No charts in port_trends.json to put the shelves on yet.", file=sys.stderr)
        return 1

    try:
        shelves = build_shelves(scores, ports_json, day)
    except ShelfError as err:
        print(f"Not updating the shelves: {err}", file=sys.stderr)
        return 1

    if shelves == old_trends.get('shelves'):
        print("The shelves are unchanged.")
        return 0

    old_trends['shelves'] = shelves
    write_json(TRENDS_FILE, old_trends, separators=(',', ':'))
    print(f"Shelves updated: {len(shelves)}.")
    return 0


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
                if f not in ('rtr', '!rtr') and f not in (attr.get('genres') or []) and f not in [porter.casefold() for porter in attr.get('porter') or []]:
                    return False
            return True

        print(f"{shelf['name']} ({shelf['id']}): {shelf['description']}")
        if shelf.get('field') in SHELF_DATE_FIELDS:
            key = 'date_' + shelf['field']
            dated = sorted((name for name in ports if matches(name)),
                           key=lambda name: ports[name].get('source', {}).get(key) or '', reverse=True)
            for rank, name in enumerate(dated[:rows], 1):
                print(f"  {rank:2}. {port_attr(ports.get(name, {}), 'title', name)[:34]:34} {key}={ports[name].get('source', {}).get(key)}")
            continue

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
    parser.add_argument('--shelves', action='store_true', help="only rebuild the shelves, over today's figures")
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

    ## The figures once a day; the shelves on every other run (and with --shelves), so a change to
    ## discover_shelves.json shows without waiting for the next day.
    if args.shelves or (not (args.force or args.bootstrap or args.dry_run) and old_trends.get('as_of') == end.isoformat()):
        return refresh_shelves(old_trends, ports_json, now.date())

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
