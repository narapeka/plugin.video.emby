import json
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPException
from time import monotonic, time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import xbmc

from database import dbio
from . import utils


SCRAPER_CONFIG = "special://xbmc/addons/metadata.tvshows.themoviedb.org.python/lib/config.py"
API_BASE = "https://api.tmdb.org/3"
CONCURRENCY = 12
IDLE_SECONDS = 5
NOT_FOUND_TTL = 30 * 24 * 60 * 60
_not_found_lock = threading.Lock()

# All Emby servers share Kodi's video database. Workers may overlap or call one another.
_active_syncs = 0
_resume_at = 0


@contextmanager
def pause_during_sync():
    global _active_syncs, _resume_at
    with utils.SafeLock(utils.SyncPauseCondition):
        _active_syncs += 1
    try:
        yield
    finally:
        with utils.SafeLock(utils.SyncPauseCondition):
            _resume_at = monotonic() + IDLE_SECONDS
            _active_syncs -= 1


def is_idle():
    return not _active_syncs and monotonic() >= _resume_at


def cached_404s(new_ids=()):
    # TMDb IDs are shared across servers. Merge each batch under the same profile lock.
    path = utils.FolderAddonUserdata + "series_regions_404.json"
    with _not_found_lock:
        now = int(time())
        saved = json.loads(utils.readFileString(path) or "{}")
        active = {key: expiry for key, expiry in saved.items() if expiry > now}
        if new_ids or len(active) != len(saved):
            active.update(dict.fromkeys(new_ids, now + NOT_FOUND_TTL))
            utils.writeFileAtomic(path, json.dumps(active).encode("utf-8"))
        return active


# Keep short names aligned with the Kodi movie library.
COUNTRIES = {
    "CN": "China", "HK": "Hong Kong", "MO": "Macao", "TW": "Taiwan",
    "JP": "Japan", "KR": "South Korea", "KP": "North Korea", "TH": "Thailand",
    "US": "United States of America", "GB": "United Kingdom", "CA": "Canada",
    "DE": "Germany", "FR": "France", "IT": "Italy", "ES": "Spain", "IN": "India",
    "RU": "Russia", "SU": "Soviet Union", "IR": "Iran", "CZ": "Czech Republic",
    "MK": "Macedonia", "VN": "Vietnam", "TR": "Turkey", "YU": "Yugoslavia",
}
ALIASES = {"USA": "US", "UNITED STATES": "US", "UK": "GB", "MACAU": "MO",
           "HONG KONG SAR CHINA": "HK", "MACAU SAR CHINA": "MO"}


def country_names(locations, names=COUNTRIES):
    result = []
    for location in locations or ():
        value = location.strip()
        code = value.upper()
        name = names.get(ALIASES.get(code, code), value)
        if name and name not in result:
            result.append(name)
    return result


def request(path, key):
    # urlopen uses the HTTP(S)_PROXY environment supplied by Kodi.
    url = f"{API_BASE}/{path}?api_key={key}&language=en-US"
    with urlopen(Request(url, headers={"Accept": "application/json"}), timeout=5) as response:
        return json.load(response)


def lookup(tmdb_id, key, names):
    try:
        show = request(f"tv/{tmdb_id}", key)
    except HTTPError as error:
        error.close()
        if error.code == 404:
            return None  # A valid show with no country data returns an empty list.
        raise
    codes = show.get("origin_country") or [
        country["iso_3166_1"] for country in show.get("production_countries", ())
    ]
    return country_names(codes, names)


class SeriesRegions:
    def __init__(self, library):
        self.library = library
        self.lock = threading.Lock()
        self.running = False
        self.pending = False
        self.retry_at = 0
        self.names = {}

    def schedule(self):
        if utils.SystemShutdown or not self.library.SettingsLoaded or monotonic() < self.retry_at:
            return
        with self.lock:
            if self.running:
                self.pending = True
                return
            self.running = True
        utils.start_thread(self.run, ())

    def run(self):
        try:
            self.fill_missing()
        except (OSError, HTTPException, ValueError, sqlite3.Error) as error:
            self.retry_at = monotonic() + 60
            xbmc.log(f"EMBY.series_regions: Region sync deferred ({type(error).__name__})", xbmc.LOGDEBUG)
        finally:
            with self.lock:
                self.running = False
                pending = self.pending
                self.pending = False
            if pending:
                self.schedule()

    def missing_series(self, server_id, worker):
        emby = dbio.DBOpenRO(server_id, worker)
        try:
            ids = emby.get_synced_series_ids()
        finally:
            dbio.DBCloseRO(server_id, worker)
        if not ids or not self.library.open_Worker(worker, IdleOnly=True):
            return {}
        video = dbio.DBOpenRO("video", worker)
        try:
            return video.get_missing_series_countries(ids)
        finally:
            dbio.DBCloseRO("video", worker)

    def fill_missing(self):
        server_id = self.library.ServerData["ServerId"]
        worker = f"{server_id}_series_regions"
        if not self.library.open_Worker(worker, IdleOnly=True):
            return
        with self.lock:
            # This scan includes all changes queued while we were waiting.
            self.pending = False
        missing = self.missing_series(server_id, worker)
        if not missing:
            return
        not_found = cached_404s()
        tmdb_ids = [tmdb_id for tmdb_id in missing if tmdb_id not in not_found]
        if not tmdb_ids:
            return

        # Read only the bundled TV scraper's constant without executing its addon initialization.
        config = utils.readFileString(SCRAPER_CONFIG)
        match = re.search(r"""^TMDB_API_KEY\s*=\s*['"]([^'"]+)['"]""", config, re.MULTILINE)
        if not match:
            xbmc.log("EMBY.series_regions: Bundled TMDb TV scraper key unavailable", xbmc.LOGDEBUG)
            return
        key = match[1]
        if not self.names:
            if not self.library.open_Worker(worker, IdleOnly=True):
                return
            self.names = {row["iso_3166_1"]: row["english_name"]
                          for row in request("configuration/countries", key)}
            self.names.update(COUNTRIES)

        with ThreadPoolExecutor(max_workers=CONCURRENCY, thread_name_prefix="EmbyRegions") as pool:
            for start in range(0, len(tmdb_ids), CONCURRENCY):
                if not self.library.open_Worker(worker, IdleOnly=True):
                    return
                begin = monotonic()
                batch = tmdb_ids[start:start + CONCURRENCY]
                requests = {tmdb_id: pool.submit(lookup, tmdb_id, key, self.names) for tmdb_id in batch}
                new_404s = []
                updates = []
                deferred = None
                for tmdb_id, future in requests.items():
                    try:
                        countries = future.result()
                    except (OSError, HTTPException, ValueError) as error:
                        # Save the rest of this batch before deferring further requests.
                        deferred = error
                        continue
                    if countries is None:
                        new_404s.append(tmdb_id)
                    elif countries:
                        updates.extend((kodi_id, tmdb_id, countries) for kodi_id in missing[tmdb_id])
                if new_404s:
                    if not self.library.open_Worker(worker, IdleOnly=True):
                        return
                    cached_404s(new_404s)
                if updates and not self.save(worker, updates):
                    return
                if deferred:
                    raise deferred
                delay = 1 - (monotonic() - begin)
                if delay > 0 and start + CONCURRENCY < len(tmdb_ids) and utils.sleep(delay):
                    return

    def save(self, worker, updates):
        # Retain the HTTP results while yielding. Never wait for idle with a transaction open.
        while self.library.open_Worker(worker, IdleOnly=True):
            sqls = {}
            try:
                dbio.DBOpenRW("video", worker, sqls, TryOnly=True)
            except BlockingIOError:
                if utils.sleep(1):
                    return False
                continue

            commit = False
            try:
                for update in updates:
                    if not is_idle():
                        break
                    sqls["video"].fill_series_countries(*update)
                else:
                    commit = is_idle()
            finally:
                dbio.DBCloseRW("video", worker, sqls, Commit=commit)
            if commit:
                return True
        return False
