import threading
import json
import marshal
import sqlite3
from contextlib import ExitStack, closing
from functools import partial
from collections import Counter
import xbmc
from core import movies, videos, musicvideo, folder, boxsets, genre, musicgenre, musicartist, musicalbum, audio, tag, person, studio, playlist, series, season, episode, common
from helper import utils, cache, copy, xmls, series_regions
from hooks import favorites
from . import dbio, emby_db
from emby.api import ItemQueryError

LockPause = threading.Lock()
LockPauseBusy = threading.Lock()
LockLowPriorityWorkers = threading.Lock()
LockLibraryOps = threading.Lock()

class Library:
    def __init__(self, ServerData, API, Views, LibrarySynced, LibrarySyncedNames, LibrarySyncedContent, LibrarySyncedKodiDBs):
        self.ServerData = ServerData
        self.API = API
        self.Views = Views
        self.LibrarySynced = LibrarySynced
        self.LibrarySyncedKodiDBs = LibrarySyncedKodiDBs
        self.LibrarySyncedNames = LibrarySyncedNames
        self.LibrarySyncedContent = LibrarySyncedContent
        self.SettingsLoaded = False
        self.FirstSyncPending = False
        self.FirstSyncLock = threading.Lock()
        self.SeriesRegions = series_regions.SeriesRegions(self)
        self.SeriesRegionsChanged = False
        self.MovieResumeSession = None
        self.LockKodiStartSync = threading.Lock()
        self.Recovery = None
        self.BackgroundRecovery = None
        self.UserDataLock = threading.Lock()
        self.StartupLiveData = None
        self.StartupLocalPlayback = set()
        self.StartupProgressThread = None
        self.LockDBRWOpen = threading.Lock()
        self.DatabaseInitCondition = threading.Condition(threading.Lock())
        self.SettingsLoadedCondition = threading.Condition(threading.Lock())
        self.ServerStartingId = f"{ServerData['ServerId']}_server_starting"
        self.ServerBusyId = f"{ServerData['ServerId']}_server_busy"
        self.ServerDatabaseInitId = f"{ServerData['ServerId']}_database_init"
        self.ServerReconnectingId = f"{ServerData['ServerId']}_server_reconnecting"
        self.ServerStartSyncId = f"{ServerData['ServerId']}_server_startscync"
        self.RemoveId = f"{ServerData['ServerId']}_remove"
        self.LibraryRemoveId = f"{ServerData['ServerId']}_library_remove"
        self.LibraryAddId = f"{ServerData['ServerId']}_library_add"
        self.UserDataId = f"{ServerData['ServerId']}_userdata"
        self.UpdateId = f"{ServerData['ServerId']}_update"
        self.UpdateParentsId = f"{ServerData['ServerId']}_update_parents"
        self.LibraryRemoveCleanId = f"{ServerData['ServerId']}_library_remove_clean"
        self.KodiStartSyncId = f"{ServerData['ServerId']}_kodi_start_sync"
        self.SelectLibrariesId = f"{ServerData['ServerId']}_select_libraries"
        self.JobBusy = False
        self.StartupProgressValue = 50

    # Wait for database init
    def wait_DatabaseInit(self, WorkerId):

        with utils.SafeLock(self.DatabaseInitCondition):
            while utils.SyncPause.get(self.ServerDatabaseInitId, False):
                if utils.SystemShutdown or not self.SettingsLoaded:
                    return False
                self.DatabaseInitCondition.wait(timeout=0.1)

        return self.SettingsLoaded and not utils.SystemShutdown

    def open_Worker(self, WorkerId, *, IdleOnly=False):
        with utils.SafeLock(utils.SyncPauseCondition):
            while self.Worker_is_paused(WorkerId) or (IdleOnly and not series_regions.is_idle()):
                utils.SyncPauseCondition.wait(timeout=0.1)

                if utils.SystemShutdown or not self.SettingsLoaded or self.recovery_stopped():
                    return False

        return self.SettingsLoaded and not utils.SystemShutdown

    def create_worker_progress(self, WorkerId, MessageId):
        if self.StartupProgressThread != threading.get_ident():
            utils.create_ProgressBar(WorkerId, utils.Translate(33199), utils.Translate(MessageId))

    def update_worker_progress(self, WorkerId, Value, Header, Message):
        if self.StartupProgressThread == threading.get_ident():
            Start, End = self.StartupProgressRanges[WorkerId]
            self.StartupProgressValue = max(self.StartupProgressValue, Start + (End - Start) * min(Value, 100) / 100)
            utils.update_ProgressBar(self.KodiStartSyncId, self.StartupProgressValue, Header, Message)
        else:
            utils.update_ProgressBar(WorkerId, Value, Header, Message)

    def close_Worker(self, WorkerId, RefreshVideo, RefreshAudio, SQLs, *, ShowCompletion=False):
        self.close_EmbyDBRW(WorkerId, SQLs)
        if self.SeriesRegionsChanged and WorkerId in (self.UpdateId, self.LibraryAddId) and not self.LockKodiStartSync.locked():
            self.SeriesRegionsChanged = False
            self.SeriesRegions.schedule()
        if ShowCompletion:
            self.update_worker_progress(WorkerId, 100, utils.Translate(33925), "")
        utils.close_ProgressBar(WorkerId)

        if RefreshVideo:
            utils.refresh_widgets(True)

        if RefreshAudio:
            utils.refresh_widgets(False)

    def open_EmbyDBRW(self, WorkerId, Priority):
        # if worker in progress, interrupt workers database ops (worker has lower priority) compared to all other Emby database (rw) ops
        if Priority and LockLowPriorityWorkers.locked() and self.LockDBRWOpen.locked():
            utils.update_SyncPause('priority', True)

        while not self.LockDBRWOpen.acquire(timeout=0.1):
            if utils.SystemShutdown:
                raise InterruptedError("Database open cancelled")

        SQLs = {}
        try:
            dbio.DBOpenRW(self.ServerData['ServerId'], WorkerId, SQLs)
        except Exception:
            self.LockDBRWOpen.release()
            utils.update_SyncPause('priority', False)
            raise
        return SQLs

    def close_EmbyDBRW(self, WorkerId, SQLs, Commit=True):
        try:
            dbio.DBCloseRW(self.ServerData['ServerId'], WorkerId, SQLs, Commit=Commit)
        finally:
            if self.LockDBRWOpen.locked():
                self.LockDBRWOpen.release()
            utils.update_SyncPause('priority', False)

    def abort_Worker(self, WorkerId, SQLs):
        # SQLs contains only this worker's currently open connections.
        OwnsEmby = bool(SQLs.get("emby"))
        Databases = [self.ServerData['ServerId'] if Key == "emby" else Key for Key, Value in SQLs.items() if Value]
        try:
            if Databases:
                dbio.DBCloseRW(",".join(Databases), WorkerId, SQLs, Commit=False)
        finally:
            if OwnsEmby:
                if self.LockDBRWOpen.locked():
                    self.LockDBRWOpen.release()
                utils.update_SyncPause('priority', False)
            self.API.update_Progress(WorkerId, -1)
            utils.close_ProgressBar(WorkerId)

    def restore_indexes(self, Databases):
        SQLs = {}
        try:
            SQLs = self.open_EmbyDBRW(self.LibraryAddId, False)
            for Database in Databases:
                dbio.DBOpenRW(Database, self.LibraryAddId, SQLs)
                SQLs[Database].add_Index()
                dbio.DBCloseRW(Database, self.LibraryAddId, SQLs)
            SQLs["emby"].add_Index()
            self.load_LibrarySynced(SQLs)
            self.close_EmbyDBRW(self.LibraryAddId, SQLs)
        except Exception as Error:
            # Startup also repairs these indexes if a disk/permission error persists.
            xbmc.log(f"EMBY.database.library: Index recovery failed: {type(Error).__name__}", xbmc.LOGERROR)
        finally:
            self.abort_Worker(self.LibraryAddId, SQLs)

    def rebuild_bulk_indexes(self, Database, Name, Position, DatabaseCount):
        def show_stage(Stage, TextId):
            Progress = 95 + (Position * 3 + Stage) * 4 // (DatabaseCount * 3 - 1)
            self.update_worker_progress(self.LibraryAddId, Progress, utils.Translate(TextId), Name)

        def analyze(Cursor):
            show_stage(1, 33923)
            PreviousLimit = Cursor.execute("PRAGMA analysis_limit").fetchone()
            Cursor.execute("PRAGMA analysis_limit=1000")
            try:
                Cursor.execute("ANALYZE")
            finally:
                if PreviousLimit is not None:
                    Cursor.execute(f"PRAGMA analysis_limit={PreviousLimit[0]}")
            show_stage(2, 33924)

        show_stage(0, 33922)
        Database._AnalyzeBulkIndexes = analyze
        try:
            Database.add_Index()
        finally:
            del Database._AnalyzeBulkIndexes

    @series_regions.pause_during_sync()
    def write_EmbyDB(self, WorkerId, Write):
        SQLs = self.open_EmbyDBRW(WorkerId, True)
        try:
            Write(SQLs["emby"])
        except Exception:
            self.abort_Worker(WorkerId, SQLs)
            raise
        self.close_EmbyDBRW(WorkerId, SQLs)

    def set_syncdate(self, TimestampUTC, DeletionSyncDate=None):
        def save(EmbyDB):
            EmbyDB.update_LastIncrementalSync(DeletionSyncDate or TimestampUTC)
            EmbyDB.update_LastIncrementalSyncStart(TimestampUTC)

        self.write_EmbyDB("set_syncdate", save)

    def load_LibrarySynced(self, SQLs):
        self.LibrarySynced[:] = SQLs["emby"].get_LibrarySynced()
        self.LibrarySyncedKodiDBs.clear()
        self.LibrarySyncedNames.clear()
        self.LibrarySyncedContent.clear()
        LibrarySyncedMirrows = SQLs["emby"].get_LibrarySyncedMirrow()

        for LibrarySyncedMirrowId, LibrarySyncedMirrowName, LibrarySyncedMirrowEmbyType, LibrarySyncedMirrowKodiDBs in LibrarySyncedMirrows:
            self.LibrarySyncedKodiDBs[f"{LibrarySyncedMirrowId}{LibrarySyncedMirrowEmbyType}"] = LibrarySyncedMirrowKodiDBs
            self.LibrarySyncedNames[LibrarySyncedMirrowId] = LibrarySyncedMirrowName

            if LibrarySyncedMirrowId in self.LibrarySyncedContent:
                self.LibrarySyncedContent[LibrarySyncedMirrowId] += (LibrarySyncedMirrowEmbyType,)
            else:
                self.LibrarySyncedContent[LibrarySyncedMirrowId] = (LibrarySyncedMirrowEmbyType,)

    def load_settings(self):
        self.MovieResumeLimits = xmls.load_video_resume_limits()
        self.ServerStartingId = f"{self.ServerData['ServerId']}_server_starting"
        self.ServerBusyId = f"{self.ServerData['ServerId']}_server_busy"
        self.ServerDatabaseInitId = f"{self.ServerData['ServerId']}_database_init"
        self.ServerReconnectingId = f"{self.ServerData['ServerId']}_server_reconnecting"
        self.ServerStartSyncId = f"{self.ServerData['ServerId']}_server_startscync"
        self.RemoveId = f"{self.ServerData['ServerId']}_remove"
        self.LibraryRemoveId = f"{self.ServerData['ServerId']}_library_remove"
        self.LibraryAddId = f"{self.ServerData['ServerId']}_library_add"
        self.UserDataId = f"{self.ServerData['ServerId']}_userdata"
        self.UpdateId = f"{self.ServerData['ServerId']}_update"
        self.UpdateParentsId = f"{self.ServerData['ServerId']}_update_parents"
        self.LibraryRemoveCleanId = f"{self.ServerData['ServerId']}_library_remove_clean"
        self.KodiStartSyncId = f"{self.ServerData['ServerId']}_kodi_start_sync"
        self.SelectLibrariesId = f"{self.ServerData['ServerId']}_select_libraries"
        utils.update_SyncPause(self.ServerDatabaseInitId, True)

        self.SettingsLoaded = False
        SQLs = {}
        try:
            # Load essential data and prefetching Media tags
            SQLs = self.open_EmbyDBRW("load_settings", True)
            HasPendingRetirements = False

            if SQLs["emby"].init_EmbyDB():
                self.migrate_movie_tmdb_ids(SQLs["emby"])
                if not utils.MovieResumeOwnerEnabled:
                    SQLs["emby"].clear_movie_resume_owners()
                elif hasattr(SQLs["emby"], "get_movie_resume_retirements"):
                    HasPendingRetirements = bool(SQLs["emby"].get_movie_resume_retirements(self.ServerData['UserId']))
                self.load_LibrarySynced(SQLs)
            else:
                utils.set_settings('MinimumSetup', "INVALID DATABASE")
                self.close_EmbyDBRW("load_settings", SQLs)
                utils.restart_kodi()
                xbmc.log(f"EMBY.database.library: load settings: database corrupt: ---<[ Emby server {self.ServerData['ServerId']}: load settings ]", xbmc.LOGERROR)
                return False

            self.close_EmbyDBRW("load_settings", SQLs)

            # Init database
            dbio.DBOpenRW("video", "load_settings", SQLs)
            SQLs["video"].add_Index()
            SQLs["video"].get_add_path(f"{utils.ProxyBaseUrl}dynamic/{self.ServerData['ServerId']}/", None, None)
            dbio.DBCloseRW("video", "load_settings", SQLs)
            dbio.DBOpenRW("music", "load_settings", SQLs)
            SQLs["music"].add_Index()
            SQLs["music"].disable_rescan(utils.currenttime_kodi_format())
            dbio.DBCloseRW("music", "load_settings", SQLs)
            dbio.DBOpenRW("texture", "load_settings", SQLs)
            SQLs["texture"].add_Index()
            dbio.DBCloseRW("texture", "load_settings", SQLs)
            if HasPendingRetirements:
                try:
                    self.finish_movie_resume_retirements()
                except sqlite3.Error as Error:
                    xbmc.log(f"EMBY.database.library: Movie resume retirement remains pending: {type(Error).__name__}", xbmc.LOGWARNING)
            self.SettingsLoaded = True
        finally:
            try:
                self.abort_Worker("load_settings", SQLs)
            finally:
                utils.update_SyncPause(self.ServerDatabaseInitId, False)
                with utils.SafeLock(self.DatabaseInitCondition):
                    self.DatabaseInitCondition.notify_all()

        with utils.SafeLock(self.SettingsLoadedCondition):
            self.SettingsLoadedCondition.notify_all()

        with utils.SafeLock(utils.EmbyServerOnlineCondition):
            utils.EmbyServerOnlineCondition.notify_all()

    def migrate_movie_tmdb_ids(self, EmbyDB):
        Mappings = EmbyDB.get_movie_tmdb_migration()
        if Mappings is None:
            return

        Updates = []
        if Mappings:
            VideoDB = dbio.DBOpenRO("video", "movie_tmdb_migration")
            try:
                TmdbIds = VideoDB.get_movie_tmdb_ids()
            finally:
                dbio.DBCloseRO("video", "movie_tmdb_migration")
            Updates = [(TmdbIds[KodiId], EmbyId) for EmbyId, KodiId in Mappings if KodiId in TmdbIds]

        EmbyDB.complete_movie_tmdb_migration(Updates)
        xbmc.log(f"EMBY.database.library: Movie TMDB migration: backfilled {len(Updates)} of {len(Mappings)} mappings", xbmc.LOGINFO)

    def on_playback_report(self, Handler, Data, Accepted=False):
        # A local bookmark is saved by Kodi. Its echo may be filtered, or it
        # may never arrive. Invalidate playback fields read by an ongoing scan.
        if not Accepted and Data.get('ItemId') and self.StartupLiveData is not None:
            Key = str(Data['ItemId'])
            with utils.SafeLock(self.UserDataLock):
                if self.StartupLiveData is not None:
                    self.StartupLocalPlayback.add(Key)
                    if Key in self.StartupLiveData:
                        self.StartupLiveData[Key] = self.without_playstate(self.StartupLiveData[Key])

        if not utils.MovieResumeOwnerEnabled:
            return

        EmbyId = int(Data.get('ItemId') or 0)
        SessionId = Data.get('PlaySessionId')
        if Handler == "Sessions/Playing":
            if not self.MovieResumeSession or self.MovieResumeSession['Id'] != SessionId:
                self.MovieResumeSession = {'Id': SessionId, 'EmbyId': EmbyId, 'Recorded': False, 'PendingTmdbId': None}
            return

        Position = Data.get('PositionTicks', 0)
        Runtime = Data.get('RunTimeTicks', 0)
        Stopped = Handler == "Sessions/Playing/Stopped"
        Completed = Stopped and 0 < Runtime <= Position
        if Accepted:
            if EmbyId and Completed:
                self.clear_movie_resume_source(EmbyId)
            return

        Session = self.MovieResumeSession
        if not SessionId or not Session or Session['Id'] != SessionId:
            return
        try:
            if not EmbyId or Position <= 0 or Completed:
                return

            AllowSwitch = False
            if Stopped and Runtime > 0:
                IgnoreStartSeconds, IgnoreEndPercent = self.MovieResumeLimits
                Remaining = Runtime - Position
                AllowSwitch = (Position >= IgnoreStartSeconds * 10_000_000
                               and Remaining > 10_000_000
                               and Remaining * 100 >= Runtime * IgnoreEndPercent)

            # Keep the reported source before Emby can echo it, but wait for stop to replace an existing card.
            if not Session['Recorded'] or (Session['PendingTmdbId'] and AllowSwitch):
                self.record_movie_resume_source(EmbyId, Session, AllowSwitch)
                Session['Recorded'] = True
        finally:
            if Stopped:
                self.MovieResumeSession = None

    def clear_movie_resume_source(self, EmbyId):
        TaskId = "movie_resume_owner"
        SQLs = self.open_EmbyDBRW(TaskId, True)
        Commit = False
        try:
            SQLs['emby'].clear_movie_resume_owner(self.ServerData['UserId'], EmbyId)
            Commit = True
        finally:
            self.close_EmbyDBRW(TaskId, SQLs, Commit)

    def record_movie_resume_source(self, EmbyId, Session, AllowSwitch):
        UserId = self.ServerData['UserId']
        TaskId = "movie_resume_owner"
        SQLs = self.open_EmbyDBRW(TaskId, True)
        Commit = False
        Refresh = False
        try:
            Owner = SQLs['emby'].get_movie_resume_owner(UserId, EmbyId)
            if not Owner:
                return

            TmdbId, KodiId, PreviousId, PreviousKodiId, PendingRetirement = Owner
            RetiredEmbyId = PreviousId if PreviousKodiId and PreviousKodiId != KodiId else None
            if RetiredEmbyId and not AllowSwitch:
                Session['PendingTmdbId'] = TmdbId
                return

            if PendingRetirement:
                Refresh = self.retire_movie_resume_sources(SQLs, TaskId)
            if PreviousId != EmbyId:
                SQLs['emby'].set_movie_resume_owner(UserId, TmdbId, EmbyId, RetiredEmbyId)
            Commit = True
        finally:
            self.close_EmbyDBRW(TaskId, SQLs, Commit)

        # Commit the new owner before clearing the old bookmark in the other database.
        # A pending retirement survives interruption and is retried when Gen starts.
        if RetiredEmbyId:
            self.finish_movie_resume_retirements()
        if Refresh:
            utils.refresh_widgets(True)

    def retire_movie_resume_sources(self, SQLs, TaskId):
        UserId = self.ServerData['UserId']
        Pending = SQLs['emby'].get_movie_resume_retirements(UserId)
        if not Pending:
            return False

        Changed = False
        Commit = False
        dbio.DBOpenRW("video", TaskId, SQLs)
        try:
            for (KodiId,) in Pending:
                if KodiId:
                    Changed = SQLs['video'].delete_movie_resume_bookmarks(KodiId) or Changed
            Commit = True
        finally:
            dbio.DBCloseRW("video", TaskId, SQLs, Commit=Commit)

        SQLs['emby'].clear_movie_resume_retirements(UserId)
        return Changed

    def finish_movie_resume_retirements(self):
        if not utils.MovieResumeOwnerEnabled:
            return

        TaskId = "movie_resume_retire"
        SQLs = self.open_EmbyDBRW(TaskId, True)
        Commit = False
        try:
            Refresh = self.retire_movie_resume_sources(SQLs, TaskId)
            Commit = True
        finally:
            self.close_EmbyDBRW(TaskId, SQLs, Commit)
        if Refresh:
            utils.refresh_widgets(True)

    STARTUP_BATCHABLE_VIDEO_TYPES = ("Movie", "Video", "Series", "Season", "Episode", "MusicVideo")
    STARTUP_METADATA_ONLY_TYPES = ("Folder", "Person", "Genre", "Tag", "Studio", "MusicGenre")

    def get_startup_changes(self, LastContentSync):
        Queries = []
        Libraries = []
        DeferredQueries = []
        DeferredLibraries = []
        VideoBatches = {}

        for LibraryId, LibraryName, MediaType, _ in tuple(self.LibrarySynced):
            if LibraryId not in self.Views.ViewItems and MediaType != "Person":
                continue

            if MediaType in self.STARTUP_BATCHABLE_VIDEO_TYPES and str(LibraryId) != "999999999":
                Batch = VideoBatches.get(LibraryId)
                if Batch is None:
                    Batch = [LibraryName, []]
                    VideoBatches[LibraryId] = Batch
                    Libraries.append((LibraryId, LibraryName, Batch[1]))
                    Queries.append(None)  # Filled once all batchable types for this library are collected.
                Batch[1].append(MediaType)
                continue

            if MediaType in self.STARTUP_METADATA_ONLY_TYPES:
                Params = {'MinDateLastSaved': LastContentSync, 'EnableUserData': False}
            else:
                Params = {'MinDateLastSavedForUser': LastContentSync, 'Fields': "UserDataLastPlayedDate"}

            if MediaType == "Person" and str(LibraryId) == "999999999":
                # Run the global Person scan last so it cannot head-of-line stall library queries.
                DeferredLibraries.append((LibraryId, LibraryName, (MediaType,)))
                DeferredQueries.append((LibraryId, MediaType, Params))
            else:
                Libraries.append((LibraryId, LibraryName, (MediaType,)))
                Queries.append((LibraryId, MediaType, Params))

        for Index, Query in enumerate(Queries):
            if Query is None:
                LibraryId, _, BatchTypes = Libraries[Index]
                Queries[Index] = (
                    LibraryId,
                    ",".join(BatchTypes),
                    {'MinDateLastSavedForUser': LastContentSync, 'Fields': "UserDataLastPlayedDate"},
                )

        Libraries.extend(DeferredLibraries)
        Queries.extend(DeferredQueries)

        Stream = (self.API.get_Changes(Queries, Cancel=self.recovery_interrupted)
                  if self.BackgroundRecovery else self.API.get_Changes(Queries))
        with closing(Stream) as Changes:
            for (LibraryId, LibraryName, MediaTypes), (_, Items) in zip(Libraries, Changes):
                if len(MediaTypes) == 1:
                    yield (LibraryId, LibraryName, MediaTypes[0], Items)
                else:
                    ByType = {MediaType: [] for MediaType in MediaTypes}
                    for Item in Items:
                        Bucket = ByType.get(Item['Type'])
                        if Bucket is not None:
                            Bucket.append(Item)
                    for MediaType in MediaTypes:
                        yield (LibraryId, LibraryName, MediaType, ByType[MediaType])

    def get_startup_userdata_only(self, Candidates, DeletionSyncComplete=True):
        if not Candidates:
            return set()

        ServerId = self.ServerData['ServerId']
        with ExitStack() as Databases:
            EmbyDB = dbio.DBOpenRO(ServerId, self.KodiStartSyncId)
            Databases.callback(dbio.DBCloseRO, ServerId, self.KodiStartSyncId)
            # A pending removal can invalidate an item or one of its parents.
            if EmbyDB.get_RemoveItem():
                return set()

            VideoDB = dbio.DBOpenRO("video", self.KodiStartSyncId)
            Databases.callback(dbio.DBCloseRO, "video", self.KodiStartSyncId)
            UserDataOnly = set()

            for (EmbyId, EmbyType, LibraryId), (HasResume, HasRuntime) in Candidates.items():
                Reference = EmbyDB.get_UserData_MetaData(EmbyId, EmbyType)
                KodiItemId, KodiFileId = Reference['KodiItemId'], Reference['KodiFileId']
                if (KodiItemId and KodiFileId
                        and (str(LibraryId),) in EmbyDB.get_LibraryIds_by_EmbyId(EmbyId)
                        and VideoDB.can_update_startup_userdata(
                            EmbyType, KodiItemId, KodiFileId, HasResume, HasRuntime, DeletionSyncComplete)):
                    UserDataOnly.add((EmbyId, EmbyType, LibraryId))

        return UserDataOnly

    def queue_startup_removals(self, LastDeletionSync, Abort=None):
        try:
            if Abort is not None and getattr(self.API.get_sync_queue, "__func__", None) is type(self.API).get_sync_queue:
                Result = self.API.get_sync_queue(LastDeletionSync, Abort=Abort)
            else:
                Result = self.API.get_sync_queue(LastDeletionSync)
        except ItemQueryError as Error:
            if Abort and Abort():
                return False
            xbmc.log(f"EMBY.database.library: Startup delete sync deferred: {Error}", xbmc.LOGWARNING)
            return False

        if Abort and Abort():
            return False
        if Result.get('ItemsRemoved'):
            self.removed(Result['ItemsRemoved'], False, False)
        return True

    def queue_startup_changes(self, LastContentSync, DeletionSyncComplete=True, *, WaitRemovals=None):
        # KodiStartSync serializes scans, but live updates can commit and leave
        # the queue while pages are still in flight. Never lock across network I/O.
        with utils.SafeLock(self.UserDataLock):
            self.StartupLiveData = {}
        try:
            return self._queue_startup_changes(LastContentSync, DeletionSyncComplete, WaitRemovals)
        finally:
            with utils.SafeLock(self.UserDataLock):
                self.StartupLiveData = None
                self.StartupLocalPlayback.clear()

    def _queue_startup_changes(self, LastContentSync, DeletionSyncComplete, WaitRemovals):
        Recovery = self.Recovery
        UpdateItems = []
        UserDataItems = []
        Candidates = {}

        with closing(self.get_startup_changes(LastContentSync)) as Changes:
            for Index, (LibraryId, _, EmbyType, Items) in enumerate(Changes, 1):
                if utils.SystemShutdown or (Recovery and Recovery.stopped):
                    return False

                LibraryName = self.Views.ViewItems.get(LibraryId, ("",))[0]
                utils.update_ProgressBar(self.KodiStartSyncId, Index * 50 / len(self.LibrarySynced),
                                         utils.Translate(33199), f"{LibraryName} / {EmbyType}")
                if not LibraryName and EmbyType != "Person":
                    xbmc.log(f"EMBY.database.library: [ {self.KodiStartSyncId} ] remove library {LibraryId}", xbmc.LOGDEBUG)
                    continue

                if EmbyType == "Person":
                    Items = self.filter_PersonUpdates(Items)

                for Item in Items:
                    if utils.SystemShutdown:
                        return False

                    Row = (Item['Id'], Item['Type'], LibraryId)
                    UpdateItems.append(Row)
                    UserData = Item.get('UserData')
                    if Item['Type'] in utils.FavoriteTypes and UserData:
                        UserDataItems.append((
                            Item['Id'], Item['Type'], UserData.get("PlaybackPositionTicks"),
                            UserData.get("PlayCount"), UserData.get("IsFavorite"), UserData.get("Played"),
                            UserData.get("LastPlayedDate"), UserData.get("PlayedPercentage"),
                            UserData.get("UnplayedItemCount"), Item.get("RunTimeTicks")))
                        if Item.get("UserDataOnly"):
                            Position = UserData.get("PlaybackPositionTicks")
                            Candidates[Row] = (bool(Position), bool(self.get_userdata_runtime(
                                Position, UserData.get("PlayedPercentage"), Item.get('RunTimeTicks'))))

        if WaitRemovals is not None:
            DeletionSyncComplete = WaitRemovals()
        if (Recovery and Recovery.stopped) or (self.BackgroundRecovery and self.recovery_interrupted()):
            return False
        UserDataOnly = self.get_startup_userdata_only(Candidates, DeletionSyncComplete)
        Details = [Row for Row in dict.fromkeys(UpdateItems) if Row not in UserDataOnly]
        UserDataItems = list(dict.fromkeys(UserDataItems))
        self.updated(Details, False, False)
        self.userdata(UserDataItems, False, False)
        return True

    def recovery_ready(self):
        return (self.SettingsLoaded and not self.JobBusy and not LockLowPriorityWorkers.locked()
                and not self.LockDBRWOpen.locked() and not self.Worker_is_paused("RunSyncJobsAsync")
                and not xbmc.getCondVisibility("Player.HasMedia"))

    def recovery_interrupted(self):
        return (utils.SystemShutdown or not utils.startsyncenabled or self.BackgroundRecovery.stopped
                or utils.SyncPause.get('kodi_sleep') or utils.SyncPause.get('kodi_rw')
                or utils.SyncPause.get(self.ServerBusyId) or xbmc.getCondVisibility("Player.HasMedia"))

    def recovery_stopped(self):
        return (self.BackgroundRecovery and self.BackgroundRecovery.stopped
                and self.StartupProgressThread == threading.get_ident())

    def schedule_regions(self, Background):
        if not Background or self.SeriesRegionsChanged:
            self.SeriesRegionsChanged = False
            self.SeriesRegions.schedule()

    @series_regions.pause_during_sync()
    def KodiStartSync(self, Firstrun, Recovery=None, Background=False):
        with ExitStack() as Startup:
            Startup.callback(self.schedule_regions, Background)
            Startup.callback(utils.unset_SyncLock)
            Startup.enter_context(utils.SafeLock(self.LockKodiStartSync))
            if Recovery and not Recovery.begin():
                return False
            RetryDeletions = Background and Recovery.deletions_only
            if not utils.startsyncenabled or utils.SystemShutdown:
                return
            if Background:
                self.BackgroundRecovery = Recovery
                Startup.callback(setattr, self, 'BackgroundRecovery', None)
                if self.recovery_interrupted():
                    return False

            # Verify time sync
            _, UnixTime = utils.currenttime_kodi_format_and_unixtime()

            if UnixTime < 946684800: # 01-01-2000
                if not Background:
                    utils.Dialog.notification(heading=utils.addon_name, message=utils.Translate(33751), icon=utils.icon, time=60000, sound=True)
                return

            NewSyncData = utils.currenttime()

            with utils.SafeLock(self.SettingsLoadedCondition):
                while not self.SettingsLoaded:
                    self.SettingsLoadedCondition.wait(timeout=0.1)

                    if utils.SystemShutdown or (Recovery and Recovery.stopped):

                        return

            if Firstrun:
                self.select_libraries("AddLibrarySelection")
                with utils.SafeLock(self.FirstSyncLock):
                    self.FirstSyncPending = True

            embydb = dbio.DBOpenRO(self.ServerData['ServerId'], self.KodiStartSyncId)
            try:
                LastDeletionSync = embydb.get_LastIncrementalSync()
                LastContentSync = embydb.get_LastIncrementalSyncStart() or LastDeletionSync
            finally:
                dbio.DBCloseRO(self.ServerData['ServerId'], self.KodiStartSyncId)

            if utils.SystemShutdown or (Recovery and Recovery.stopped):
                return

            DeletionSyncComplete = True

            try:
                if LastContentSync:
                    # Older releases could advance LastIncrementalSync past the startup scan.
                    LastDeletionSync = min(LastDeletionSync or LastContentSync, LastContentSync)
                    self.StartupProgressThread = threading.get_ident()
                    self.StartupProgressValue = 50
                    self.StartupProgressRanges = {
                        self.UserDataId: (50, 62), self.RemoveId: (62, 70), self.UpdateId: (70, 95),
                        self.LibraryRemoveId: (95, 97), self.LibraryAddId: (97, 99),
                    }
                    if not Background:
                        utils.create_ProgressBar(self.KodiStartSyncId, utils.Translate(33199),
                                                 utils.Translate(33445), Delay=0.5)
                    utils.update_SyncPause(self.ServerStartSyncId, True)
                    xbmc.log(f"EMBY.database.library: Startup sync checkpoints: content={LastContentSync} / deletion={LastDeletionSync}", xbmc.LOGDEBUG)
                    try:
                        if Background:
                            DeletionSyncComplete = self.queue_startup_removals(LastDeletionSync, Abort=self.recovery_interrupted)
                            if self.recovery_interrupted():
                                return False
                            if not RetryDeletions and not self.queue_startup_changes(LastContentSync, DeletionSyncComplete):
                                return False
                        elif getattr(self.queue_startup_changes, "__func__", None) is type(self).queue_startup_changes:
                            CancelRemovals = threading.Event()
                            RemovalResult = [False, None]
                            def abort_removals():
                                return CancelRemovals.is_set() or bool(Recovery and Recovery.stopped)

                            def run_removals():
                                try:
                                    if getattr(self.queue_startup_removals, "__func__", None) is type(self).queue_startup_removals:
                                        RemovalResult[0] = self.queue_startup_removals(LastDeletionSync, Abort=abort_removals)
                                    else:
                                        RemovalResult[0] = self.queue_startup_removals(LastDeletionSync)
                                except Exception as RemovalError:
                                    RemovalResult[1] = RemovalError

                            RemovalThread = threading.Thread(target=run_removals, name="EmbyStartupRemovals", daemon=True)
                            RemovalThread.start()
                            def wait_removals():
                                RemovalThread.join()
                                if RemovalResult[1] is not None:
                                    raise RemovalResult[1]
                                return RemovalResult[0]
                            try:
                                if not self.queue_startup_changes(LastContentSync, True, WaitRemovals=wait_removals):
                                    return
                                DeletionSyncComplete = RemovalResult[0]
                            finally:
                                CancelRemovals.set()
                                RemovalThread.join()
                        else:
                            DeletionSyncComplete = self.queue_startup_removals(LastDeletionSync)
                            if not self.queue_startup_changes(LastContentSync, DeletionSyncComplete):
                                return
                    except Exception as Error:
                        if Background and self.recovery_interrupted():
                            return False
                        xbmc.log(f"EMBY.database.library: Startup change discovery failed; checkpoint retained: {Error}", xbmc.LOGERROR)
                        return
                    finally:
                        utils.update_SyncPause(self.ServerStartSyncId, False)

                    utils.update_ProgressBar(self.KodiStartSyncId, 50, utils.Translate(33199),
                                             utils.Translate(33178))

                if (Recovery and Recovery.stopped) or (Background and self.recovery_interrupted()):
                    return False
                if utils.SystemShutdown or self.RunJobs(False, True) is False or (Recovery and Recovery.stopped):
                    return

                if RetryDeletions:
                    if DeletionSyncComplete:
                        self.set_syncdate(LastContentSync, NewSyncData)
                elif DeletionSyncComplete:
                    self.set_syncdate(NewSyncData)
                else:
                    self.set_syncdate(NewSyncData, LastDeletionSync)
                    if Recovery:
                        Recovery.retry_deletions()
                self.finish_first_sync()
                return DeletionSyncComplete
            finally:
                if LastContentSync:
                    self.StartupProgressThread = None
                    if not Background:
                        utils.close_ProgressBar(self.KodiStartSyncId)

    def finish_first_sync(self):
        with utils.SafeLock(self.FirstSyncLock):
            if self.FirstSyncPending and not utils.SystemShutdown:
                xbmc.executebuiltin('ReloadSkin()')
                self.FirstSyncPending = False

    # Userdata change is an high priority task
    @series_regions.pause_during_sync()
    def worker_userdata(self, IncrementalSync, *, SkipEmptyCheck=False):
        if not self.wait_DatabaseInit(self.UserDataId):
            return False
        SQLs = {}
        try:
            if not SkipEmptyCheck:
                EmbyDB = dbio.DBOpenRO(self.ServerData['ServerId'], self.UserDataId)
                try:
                    if not EmbyDB.has_Userdata():
                        return True
                finally:
                    dbio.DBCloseRO(self.ServerData['ServerId'], self.UserDataId)

            # Read and acknowledge the same snapshot so a newer event cannot be deleted.
            SQLs = self.open_EmbyDBRW(self.UserDataId, True)
            UserDataItems = SQLs["emby"].get_Userdata()
            if not UserDataItems:
                return True

            Runtimes = SQLs["emby"].get_UserdataRuntimes()
            UserDataItems = [(*Item, Runtimes.get(Item[0])) for Item in UserDataItems]
            self.create_worker_progress(self.UserDataId, 33178)
            UpdateItems, Others = self.ItemsSort(self.worker_userdata_generator, SQLs, UserDataItems, False, len(UserDataItems) / 100)
            RefreshAudio = False
            RefreshVideo = False
            RefreshWidgets = False

            for KodiDBs, CategoryItems in list(UpdateItems.items()):
                if content_available(CategoryItems):
                    RecordsPercent = len(CategoryItems) / 100
                    dbio.DBOpenRW(KodiDBs, self.UserDataId, SQLs)

                    for Items in CategoryItems:
                        if not Items:
                            continue

                        RefreshVideo, RefreshAudio = get_content_database(KodiDBs, Items, RefreshVideo, RefreshAudio)
                        ClassObject = None
                        ReleaseCounter = 0

                        for index, Item in enumerate(Items, 1):
                            ReleaseCounter += 1

                            if ReleaseCounter % 50 == 0:
                                xbmc.sleep(0) # release GIL
                                if (self.BackgroundRecovery and self.StartupProgressThread == threading.get_ident()
                                        and self.recovery_interrupted()):
                                    return False

                            Item = marshal.loads(Item)

                            if not ClassObject:
                                ClassObject = self.load_libraryObject(Item['Type'], SQLs)

                            if Item['Type'] in ("Movie", "Episode") and SQLs["emby"].exist_UpdateItem(Item["Id"]):
                                continue  # Media details can change the file behind queued playback state.

                            SQLs["emby"].delete_Userdata(Item["Id"])
                            Continue, Update = self.update_UserData(index / RecordsPercent, index, Item, SQLs, KodiDBs, IncrementalSync, ClassObject, True, self.UserDataId, True)
                            common.set_RunTimeTicks(Item)

                            if Update:
                                RefreshWidgets = True

                            if not Continue:
                                del ClassObject
                                return False

                        del ClassObject

                    dbio.DBCloseRW(KodiDBs, self.UserDataId, SQLs)

            for Other in Others: # Unsynced content
                Other = marshal.loads(Other)
                if not SQLs["emby"].exist_UpdateItem(Other['Id']): # Do not remove items which are flagged for update
                    SQLs["emby"].delete_Userdata(Other['Id'])
                    common.set_RunTimeTicks(Other)

            if RefreshWidgets:
                self.close_Worker(self.UserDataId, RefreshVideo, RefreshAudio, SQLs)
            else:
                self.close_Worker(self.UserDataId, False, False, SQLs)

                if Others:
                    utils.refresh_library_widgets()
            return True
        except Exception as Error:
            xbmc.log(f"EMBY.database.library: Worker failed; pending work retained: {self.UserDataId} / {type(Error).__name__}", xbmc.LOGERROR)
            return False
        finally:
            if SQLs:
                self.abort_Worker(self.UserDataId, SQLs)

    def filter_PersonUpdates(self, Items):
        WorkerId = f"{self.KodiStartSyncId}_people"
        embydb = dbio.DBOpenRO(self.ServerData['ServerId'], WorkerId)

        try:
            for Item in Items:
                # Skip before enqueueing full detail queries for unselected people.
                if embydb.get_item_exists_by_id(Item['Id'], "Person"):
                    yield Item
        finally:
            dbio.DBCloseRO(self.ServerData['ServerId'], WorkerId)

    def worker_userdata_generator(self, SQLs, UserDataItems, RecordsPercent):
        for index, UserDataItem in enumerate(UserDataItems, 1): # UserDataItem = EmbyId, EmbyType, EmbyPlaybackPositionTicks, EmbyPlayCount, EmbyIsFavorite, EmbyPlayed, EmbyLastPlayedDate
            self.update_worker_progress(self.UserDataId, index / RecordsPercent, utils.Translate(33178), str(UserDataItem[0]))
            MetaData = SQLs["emby"].get_UserData_MetaData(UserDataItem[0], UserDataItem[1])
            MetaData.update({"Id": UserDataItem[0], 'PlaybackPositionTicks': UserDataItem[2], 'PlayCount': UserDataItem[3], 'IsFavorite': UserDataItem[4], 'LastPlayedDate': UserDataItem[6], 'Played': UserDataItem[5], 'PlayedPercentage': UserDataItem[7], 'UnplayedItemCount': UserDataItem[8]})

            # Old queued percentages may have been merged with a different playback position.
            if MetaData['Type'] == 'Movie' or (len(UserDataItem) > 9 and UserDataItem[9]):
                MetaData['RunTimeTicks'] = UserDataItem[9] if len(UserDataItem) > 9 else None

            if MetaData['KodiItemId']:
                yield True, MetaData
            else: # skip if item is not synced
                yield False, MetaData

    @series_regions.pause_during_sync()
    def worker_update(self, IncrementalSync):
        while True: # While running update additional updates migth be addded
            with utils.SafeLock(LockLowPriorityWorkers):
                if not self.wait_DatabaseInit(self.UpdateId):
                    return False

                embydb = dbio.DBOpenRO(self.ServerData['ServerId'], self.UpdateId)
                UpdateItems, UpdateItemsCount, KodiDBMappingUpdate = embydb.get_UpdateItem()
                RemoveItems = embydb.empty_RemoveItem()
                dbio.DBCloseRO(self.ServerData['ServerId'], self.UpdateId)
                del embydb

            # Re-run if removed items are added while waiting for updates
            if RemoveItems:
                if self.worker_remove(IncrementalSync) is False:
                    return False

            # Process updates
            with utils.SafeLock(LockLowPriorityWorkers):

                if not UpdateItemsCount: # Job done

                    return True

                if not self.open_Worker(self.UpdateId):
                    return False

                self.create_worker_progress(self.UpdateId, 33178)
                RecordsPercent = UpdateItemsCount / 100
                index = 0
                try:
                    Generator = partial(self.worker_update_generator, IncrementalSync=IncrementalSync)
                    UpdateItems, Others = self.ItemsSort(Generator, {}, UpdateItems, False, RecordsPercent)
                except ItemQueryError as Error:
                    xbmc.log(f"EMBY.database.library: Detail query failed; pending updates retained: {Error}", xbmc.LOGERROR)
                    utils.close_ProgressBar(self.UpdateId)
                    return False
                RefreshAudio = False
                RefreshVideo = False
                SQLs = {}
                try:
                    SQLs = self.open_EmbyDBRW(self.UpdateId, False)

                    for KodiDBs, CategoryItems in list(UpdateItems.items()):
                        if content_available(CategoryItems):
                            dbio.DBOpenRW(KodiDBs, self.UpdateId, SQLs)

                            for Items in CategoryItems:
                                if not Items:
                                    continue

                                RefreshVideo, RefreshAudio = get_content_database(KodiDBs, Items, RefreshVideo, RefreshAudio)
                                ClassObject = None
                                ReleaseCounter = 0

                                for Item in Items:
                                    ReleaseCounter += 1

                                    if ReleaseCounter % 50 == 0:
                                        xbmc.sleep(0) # release GIL

                                    Item = marshal.loads(Item)

                                    if not ClassObject:
                                        ClassObject = self.load_libraryObject(Item['Type'], SQLs)
                                        if Item['Type'] == 'Movie':
                                            ClassObject.RefreshedMovieIds = set()

                                    SQLs["emby"].delete_UpdateItem(Item['Id'])

                                    index += 1

                                    if Item['Id'] in KodiDBMappingUpdate:
                                        ClassObject.KodiDBMapping = KodiDBMappingUpdate[Item['Id']]

                                    if not self.update_Item(index / RecordsPercent, index, Item, SQLs, KodiDBs, IncrementalSync, ClassObject, self.UpdateId):
                                        del ClassObject
                                        return False

                                del ClassObject

                            dbio.DBCloseRW(KodiDBs, self.UpdateId, SQLs)


                    for Other in Others:
                        Other = marshal.loads(Other)

                        SQLs["emby"].delete_UpdateItem(Other['Id'])

                    if RefreshVideo or RefreshAudio:
                        self.close_Worker(self.UpdateId, RefreshVideo, RefreshAudio, SQLs)
                    else:
                        self.close_Worker(self.UpdateId, False, False, SQLs)

                        if Others:
                            utils.refresh_library_widgets()
                except Exception as Error:
                    xbmc.log(f"EMBY.database.library: Worker failed; pending work retained: {self.UpdateId} / {type(Error).__name__}", xbmc.LOGERROR)
                    return False
                finally:
                    self.abort_Worker(self.UpdateId, SQLs)

    def worker_update_generator(self, SQLs, UpdateItems, RecordsPercent, IncrementalSync=False):
        ProcessedCount = 0
        BoxSets = {}

        for LibraryId, UpdateItemsArray in list(UpdateItems.items()):
            for ContentType, UpdateItemsData in list(UpdateItemsArray.items()):
                if not UpdateItemsData:
                    continue


                if LibraryId in self.Views.ViewItems:
                    LibraryName = self.Views.ViewItems[LibraryId][0]
                else:
                    LibraryName = LibraryId

                self.update_worker_progress(self.UpdateId, ProcessedCount / RecordsPercent, utils.Translate(33734), f"{LibraryName} / {ContentType}")

                if ContentType == "unknown":
                    AllTypes = ("Person", "Studio", "Genre", "Tag", "BoxSet", "Movie", "Video", "Series", "Season", "Episode", "MusicArtist", "MusicGenre", "MusicVideo", "MusicAlbum", "Audio", "Playlist", "Folder")
                    if self.LibrarySyncedContent:
                        SyncedTypes = {Type for Types in self.LibrarySyncedContent.values() for Type in Types}
                        ContentType = [Type for Type in AllTypes if Type in SyncedTypes]
                    else:
                        ContentType = list(AllTypes)
                else:
                    ContentType = [ContentType]

                UpdateItemsDataTemp = UpdateItemsData.copy()

                for Item in self.API.get_Items_Ids(UpdateItemsData, ContentType, False, False, "", LibraryId, {}, {"Object": self.pause_workers, "Params": ("Startsync_http", SQLs, None)}, False, Strict=True):
                    ProcessedCount += 1
                    if IncrementalSync and Item['Type'] in ("Movie", "Video") and not Item.get("ExtraType"):
                        ParentId = Item.get('ParentId')
                        if ParentId not in BoxSets:
                            BoxSets[ParentId] = self.API.get_boxset_ids(ParentId) if ParentId else ()
                        Item['BoxSetUpdates'] = BoxSets[ParentId]

                    yield True, Item

                # Remove not detected Items
                PendingIds = Counter(UpdateItemsData)
                for UpdateItemsIdTemp in UpdateItemsDataTemp:
                    if PendingIds[UpdateItemsIdTemp]:
                        PendingIds[UpdateItemsIdTemp] -= 1
                        yield False, {'Id': UpdateItemsIdTemp}
                UpdateItemsData.clear()

    @series_regions.pause_during_sync()
    def worker_remove(self, IncrementalSync):
        with utils.SafeLock(LockLowPriorityWorkers):
            if not self.wait_DatabaseInit(self.RemoveId):
                return False

            while True: # Removed items can add additional subitems to be removed
                EmbyDB = dbio.DBOpenRO(self.ServerData['ServerId'], self.RemoveId)
                RemoveItems = EmbyDB.get_RemoveItem()
                dbio.DBCloseRO(self.ServerData['ServerId'], self.RemoveId)
                del EmbyDB

                if not RemoveItems:
                    return True

                if not self.open_Worker(self.RemoveId):
                    return False

                RefreshAudio = False
                RefreshVideo = False
                self.create_worker_progress(self.RemoveId, 33261)
                RecordsPercent = len(RemoveItems) / 100
                SQLs = {}
                try:
                    SQLs = self.open_EmbyDBRW(self.RemoveId, False)
                    UpdateItems, Others = self.ItemsSort(self.worker_remove_generator, SQLs, RemoveItems, True, RecordsPercent)

                    if not SQLs['emby']:
                        return False

                    for KodiDBs, CategoryItems in list(UpdateItems.items()):
                        if content_available(CategoryItems):
                            dbio.DBOpenRW(KodiDBs, self.RemoveId, SQLs)

                            for Items in CategoryItems:
                                if not Items:
                                    continue

                                RecordsPercent = len(Items) / 100
                                RefreshVideo, RefreshAudio = get_content_database(KodiDBs, Items, RefreshVideo, RefreshAudio)
                                ClassObject = None
                                ReleaseCounter = 0

                                for index, Item in enumerate(Items, 1):
                                    ReleaseCounter += 1

                                    if ReleaseCounter % 50 == 0:
                                        xbmc.sleep(0) # release GIL

                                    Item = marshal.loads(Item)

                                    if not ClassObject:
                                        ClassObject = self.load_libraryObject(Item['Type'], SQLs)

                                    SQLs["emby"].delete_RemoveItem(Item['Id'])

                                    if not self.remove_Item(index / RecordsPercent, index, Item, SQLs, KodiDBs, IncrementalSync, ClassObject):
                                        del ClassObject
                                        return False

                                del ClassObject

                            dbio.DBCloseRW(KodiDBs, self.RemoveId, SQLs)

                    for Other in Others:
                        Other = marshal.loads(Other)
                        SQLs["emby"].delete_RemoveItem(Other['Id'])

                    if RefreshVideo or RefreshAudio:
                        self.close_Worker(self.RemoveId, RefreshVideo, RefreshAudio, SQLs)
                    else:
                        self.close_Worker(self.RemoveId, False, False, SQLs)

                        if Others:
                            utils.refresh_library_widgets()
                except Exception as Error:
                    xbmc.log(f"EMBY.database.library: Worker failed; pending work retained: {self.RemoveId} / {type(Error).__name__}", xbmc.LOGERROR)
                    return False
                finally:
                    self.abort_Worker(self.RemoveId, SQLs)

    def worker_remove_generator(self, SQLs, RemoveItems, RecordsPercent):
        for index, RemoveItem in enumerate(RemoveItems, 1):
            if not self.pause_workers(self.RemoveId, SQLs, None):
                break

            self.update_worker_progress(self.RemoveId, index / RecordsPercent, utils.Translate(33261), str(RemoveItem[0]))
            FoundRemoveItems = SQLs["emby"].get_remove_generator_items(RemoveItem[0], RemoveItem[1])

            for FoundRemoveItem in FoundRemoveItems:
                if RemoveItem[1]:
                    FoundRemoveItem['LibraryId'] = str(RemoveItem[1])
                else:
                    FoundRemoveItem['LibraryId'] = ""

                yield True, FoundRemoveItem

            if not FoundRemoveItems:
                yield False, {'Id': RemoveItem[0]}

    @series_regions.pause_during_sync()
    def worker_library_remove(self):
        with utils.SafeLock(LockLibraryOps):
            with utils.SafeLock(LockLowPriorityWorkers):
                if not self.wait_DatabaseInit(self.LibraryRemoveId):
                    return False

                embydb = dbio.DBOpenRO(self.ServerData['ServerId'], self.LibraryRemoveId)
                RemovedLibraries = embydb.get_LibraryRemove()
                dbio.DBCloseRO(self.ServerData['ServerId'], self.LibraryRemoveId)
                del embydb

                if not RemovedLibraries:
                    return True

                if not self.open_Worker(self.LibraryRemoveId):
                    return False

                self.create_worker_progress(self.LibraryRemoveId, 33184)
                RemovedLibrariesPercent = len(RemovedLibraries) / 100
                SQLs = {}
                try:
                    SQLs = self.open_EmbyDBRW(self.LibraryRemoveId, False)

                    for RemovedLibraryIndex, RemovedLibrary in enumerate(RemovedLibraries, 1):
                        self.update_worker_progress(self.LibraryRemoveId, RemovedLibraryIndex / RemovedLibrariesPercent, utils.Translate(33184), RemovedLibrary[1])
                        SQLs["emby"].add_remove_library_items(RemovedLibrary[0])
                        xbmc.log(f"EMBY.database.library: Removed Emby library {RemovedLibrary[0]}", xbmc.LOGINFO)
                        dbio.DBOpenRW("video", self.LibraryRemoveId, SQLs)
                        SQLs["video"].delete_path(f"{utils.ProxyBaseUrl}tvshows/{self.ServerData['ServerId']}/{RemovedLibrary[0]}/")
                        SQLs["video"].delete_path(f"{utils.ProxyBaseUrl}movies/{self.ServerData['ServerId']}/{RemovedLibrary[0]}/")
                        SQLs["video"].delete_path(f"{utils.ProxyBaseUrl}musicvideos/{self.ServerData['ServerId']}/{RemovedLibrary[0]}/")
                        dbio.DBCloseRW("video", self.LibraryRemoveId, SQLs)
                        dbio.DBOpenRW("music", self.LibraryRemoveId, SQLs)
                        SQLs["music"].delete_path(f"{utils.ProxyBaseUrl}audio/{self.ServerData['ServerId']}/{RemovedLibrary[0]}/")
                        dbio.DBCloseRW("music", self.LibraryRemoveId, SQLs)
                        self.Views.delete_node_by_id(RemovedLibrary[0])

                    self.load_LibrarySynced(SQLs)
                    self.close_Worker(self.LibraryRemoveId, True, True, SQLs)
                except Exception as Error:
                    xbmc.log(f"EMBY.database.library: Worker failed; pending work retained: {self.LibraryRemoveId} / {type(Error).__name__}", xbmc.LOGERROR)
                    return False
                finally:
                    self.abort_Worker(self.LibraryRemoveId, SQLs)

        if RemovedLibraries:
            if self.worker_remove(False):
                SQLs = {}
                try:
                    SQLs = self.open_EmbyDBRW(self.LibraryRemoveCleanId, True)
                    for RemovedLibrary in RemovedLibraries:
                        SQLs["emby"].remove_LibrarySyncedMirrow(RemovedLibrary[0])
                        # Keep the durable task until item removal and metadata cleanup succeed.
                        SQLs["emby"].remove_LibraryRemove(RemovedLibrary[0])
                    self.load_LibrarySynced(SQLs)
                    self.close_EmbyDBRW(self.LibraryRemoveCleanId, SQLs)
                except Exception as Error:
                    xbmc.log(f"EMBY.database.library: Library cleanup remains pending: {type(Error).__name__}", xbmc.LOGERROR)
                    return False
                finally:
                    self.abort_Worker(self.LibraryRemoveCleanId, SQLs)
                if self.worker_library_add() is False:
                    return False
            else:
                return False

            self.Views.update_nodes(RemoveEmpty=True)

        return True

    @series_regions.pause_during_sync()
    def worker_library_add(self):
        with utils.SafeLock(LockLibraryOps):
            with utils.SafeLock(LockLowPriorityWorkers):
                if not self.wait_DatabaseInit(self.LibraryAddId):
                    return False

                embydb = dbio.DBOpenRO(self.ServerData['ServerId'], self.LibraryAddId)
                AddedLibraries = embydb.get_LibraryAdd()
                dbio.DBCloseRO(self.ServerData['ServerId'], self.LibraryAddId)
                del embydb

                if not AddedLibraries:
                    return True

                if not self.open_Worker(self.LibraryAddId):
                    return False

                self.create_worker_progress(self.LibraryAddId, 33238)
                from time import monotonic
                SyncStart = monotonic()
                WaitSeconds = 0.0
                WriteSeconds = 0.0
                TypeStats = {}
                MusicArtistUpdate = False
                Completed = False
                SQLs = {}
                Databases = tuple(Database for Database in ("video", "music")
                                  if any(Database in (Library[3] or "").split(",") for Library in AddedLibraries))
                OpenKodiDBs = ",".join(Databases)
                SetDateCache = getattr(utils, "set_convert_to_local_cache", None)
                try:
                    if callable(SetDateCache):
                        SetDateCache(True)
                    SQLs = self.open_EmbyDBRW(self.LibraryAddId, False)
                    SQLs["emby"].delete_Index()

                    if OpenKodiDBs:
                        dbio.DBOpenRW(OpenKodiDBs, self.LibraryAddId, SQLs)
                        for Database in Databases:
                            SQLs[Database].delete_Index()

                    # Use a larger SQLite page cache during bulk import.
                    for DbKey in ("emby",) + Databases:
                        DbObj = SQLs.get(DbKey)
                        Cursor = getattr(DbObj, "cursor", None)
                        Conn = getattr(Cursor, "connection", None)
                        if Conn is not None and hasattr(Conn, "execute"):
                            try:
                                Conn.execute("PRAGMA cache_size=-65536")
                            except Exception:
                                pass

                    VideoDB = SQLs.get("video")
                    if VideoDB is not None and hasattr(type(VideoDB), "enable_fresh_path_fastpath"):
                        VideoDB.enable_fresh_path_fastpath()
                        if hasattr(type(VideoDB), "drop_bulk_native_indexes"):
                            VideoDB.drop_bulk_native_indexes()

                    # Add libraries
                    for AddedLibraryIndex, AddedLibrary in enumerate(AddedLibraries, 1): # AddedLibrary -> LibraryId, LibraryName, EmbyType, KodiDB, KodiDBs
                        AddedLibraryProgress = AddedLibraryIndex * 95 // len(AddedLibraries)
                        EmbyType = AddedLibrary[2]

                        if EmbyType == "MusicArtist":
                            MusicArtistUpdate = True

                        self.update_worker_progress(self.LibraryAddId, AddedLibraryProgress, utils.Translate(33238), AddedLibrary[1])
                        SQLs["emby"].add_LibrarySyncedMirrow(AddedLibrary[0], AddedLibrary[1], EmbyType, AddedLibrary[3])
                        self.load_LibrarySynced(SQLs)
                        self.API.update_Progress(self.LibraryAddId, 0)

                        TypeSQLs = self._scoped_sqls(SQLs, AddedLibrary[3])

                        if EmbyType in ("Movie", "Video", "MusicVideo", "Series") and TypeSQLs.get("video"):
                            TagObject = tag.Tag(self, TypeSQLs)
                            TagObject.change({"LibraryId": AddedLibrary[0], "Type": "Tag", "Id": f"{utils.MappingIds['Tag']}00{AddedLibrary[0]}", "Name": AddedLibrary[1], "Memo": "library"}, False) # add library name as tag

                            if EmbyType in ("Movie", "Video"):
                                TagObject.change({"LibraryId": AddedLibrary[0], "Type": "Tag", "Id": f"{utils.MappingIds['Tag']}01{AddedLibrary[0]}", "Name": "Movies (Favorites)", "Memo": "favorite"}, False) # add library favorits as tag
                            elif EmbyType == "MusicVideo":
                                TagObject.change({"LibraryId": AddedLibrary[0], "Type": "Tag", "Id": f"{utils.MappingIds['Tag']}02{AddedLibrary[0]}", "Name": "Musicvideos (Favorites)", "Memo": "favorite"}, False) # add library favorits as tag
                            elif EmbyType == "Series":
                                TagObject.change({"LibraryId": AddedLibrary[0], "Type": "Tag", "Id": f"{utils.MappingIds['Tag']}03{AddedLibrary[0]}", "Name": "TVShows (Favorites)", "Memo": "favorite"}, False) # add library favorits as tag

                            del TagObject

                        EmbyDB = SQLs["emby"]
                        if hasattr(type(EmbyDB), "preload_sync_kodi_ids"):
                            if EmbyType in ("Movie", "Video", "MusicVideo", "Series", "Episode"):
                                for CacheType in ("Person", "Genre", "Tag", "Studio"):
                                    EmbyDB.preload_sync_kodi_ids(CacheType)
                            if EmbyType == "Episode":
                                EmbyDB.preload_sync_kodi_ids("Series")
                                EmbyDB.preload_sync_kodi_ids("Season")
                        if hasattr(type(EmbyDB), "enable_existing_id_index") and EmbyType in ("Movie", "Episode", "Series", "Season", "Video", "BoxSet", "Genre", "Tag", "Studio", "Folder", "Audio", "MusicAlbum", "MusicArtist", "MusicGenre", "MusicVideo"):
                            EmbyDB.enable_existing_id_index(EmbyType)

                        # Add Item
                        ClassObject = self.load_libraryObject(EmbyType, TypeSQLs)
                        if ClassObject is not None:
                            try:
                                ClassObject._ScopedDBs = AddedLibrary[3]
                            except AttributeError:
                                pass
                        TrackUserData = EmbyType in getattr(utils, "FavoriteTypes", ())
                        ItemsStream = self.API.get_Items(AddedLibrary[0], (EmbyType,), False, {}, self.LibraryAddId, {"Object": self.pause_workers, "Params": (self.LibraryAddId, SQLs, ClassObject)}, True)
                        if EmbyType == "BoxSet" and hasattr(type(self.API), "prefetch_boxset_contents"):
                            ItemsStream = self.API.prefetch_boxset_contents(ItemsStream)

                        TypeWait = 0.0
                        TypeWrite = 0.0
                        TypeCount = 0
                        ActiveKodiDBs = OpenKodiDBs or AddedLibrary[3]

                        try:
                            ItemIter = iter(ItemsStream)
                            ItemIndex = 0
                            while True:
                                FetchStart = monotonic()
                                try:
                                    Item = next(ItemIter)
                                except StopIteration:
                                    TypeWait += monotonic() - FetchStart
                                    break
                                TypeWait += monotonic() - FetchStart
                                ItemIndex += 1
                                TypeCount += 1

                                # Add Content
                                Item["LibraryId"] = AddedLibrary[0]
                                ItemWriteStart = monotonic()

                                if not self.update_Item(AddedLibraryProgress, ItemIndex, Item, SQLs, ActiveKodiDBs, False, ClassObject, self.LibraryAddId):
                                    del ClassObject
                                    self.API.update_Progress(self.LibraryAddId, -1)
                                    return False

                                # Add UserData (skip newly inserted unwatched/unfavorited items to avoid redundant DB + FavoriteQueue work)
                                if TrackUserData and self.needs_initial_userdata(Item):
                                    UpdateKodiFavorites = EmbyType != "MusicArtist" # skip favorite updates, they must be refreshed last

                                    with utils.SafeLock(LockPause):
                                        Continue, _ = self.update_UserData(AddedLibraryProgress, ItemIndex, Item, SQLs, ActiveKodiDBs, False, ClassObject, UpdateKodiFavorites, self.LibraryAddId, False)

                                    if not Continue:
                                        del ClassObject
                                        self.API.update_Progress(self.LibraryAddId, -1)
                                        utils.close_ProgressBar(self.LibraryAddId)
                                        return False

                                TypeWrite += monotonic() - ItemWriteStart
                        finally:
                            CloseStream = getattr(ItemsStream, "close", None)
                            if CloseStream:
                                CloseStream()

                        del ClassObject
                        WaitSeconds += TypeWait
                        WriteSeconds += TypeWrite
                        PrevCount, PrevWait, PrevWrite = TypeStats.get(EmbyType, (0, 0.0, 0.0))
                        TypeStats[EmbyType] = (PrevCount + TypeCount, PrevWait + TypeWait, PrevWrite + TypeWrite)

                        if not SQLs["emby"]:
                            return False

                        SQLs["emby"].add_LibrarySynced(AddedLibrary[0], AddedLibrary[1], EmbyType, AddedLibrary[3])
                        SQLs["emby"].remove_LibraryAdd(AddedLibrary[0], AddedLibrary[1], EmbyType, AddedLibrary[3])
                        self.load_LibrarySynced(SQLs)

                    IndexStart = monotonic()
                    KodiDatabases = tuple(Database for Database in Databases if SQLs.get(Database))
                    DatabaseCount = len(KodiDatabases) + 1
                    DatabaseNames = {"video": 33926, "music": 33927}
                    for Position, Database in enumerate(KodiDatabases):
                        self.rebuild_bulk_indexes(SQLs[Database], utils.Translate(DatabaseNames[Database]), Position, DatabaseCount)
                    if KodiDatabases:
                        dbio.DBCloseRW(",".join(KodiDatabases), self.LibraryAddId, SQLs)
                    self.rebuild_bulk_indexes(SQLs["emby"], utils.Translate(33928), len(KodiDatabases), DatabaseCount)
                    self.close_Worker(self.LibraryAddId, True, True, SQLs, ShowCompletion=True)
                    IndexSeconds = monotonic() - IndexStart
                    Completed = True


                    # Update favorites for subitems
                    if MusicArtistUpdate:
                        favorites.update_MusicArtist(self)

                    # refresh
                    PostStart = monotonic()
                    self.Views.update_nodes()
                    cache.reset()
                    PostSeconds = monotonic() - PostStart
                    TotalSeconds = monotonic() - SyncStart
                    TopTypes = ", ".join(
                        f"{Kind}:{Count}(wait={Wait:.1f}s,write={Write:.1f}s)"
                        for Kind, (Count, Wait, Write) in sorted(TypeStats.items(), key=lambda Entry: Entry[1][1] + Entry[1][2], reverse=True)
                        if Count > 0
                    )
                    xbmc.log(
                        f"EMBY.database.library: Full sync timing: total={TotalSeconds:.2f}s wait={WaitSeconds:.2f}s "
                        f"write={WriteSeconds:.2f}s index_commit={IndexSeconds:.2f}s post={PostSeconds:.2f}s | {TopTypes}",
                        getattr(xbmc, "LOGINFO", 1),
                    )
                except Exception as Error:
                    xbmc.log(f"EMBY.database.library: Worker failed; pending work retained: {self.LibraryAddId} / {type(Error).__name__}", xbmc.LOGERROR)
                    return False
                finally:
                    if callable(SetDateCache):
                        SetDateCache(False)
                    self.abort_Worker(self.LibraryAddId, SQLs)
                    if not Completed and not utils.SystemShutdown:
                        self.restore_indexes(Databases)

        self.RunJobs(False, False)
        return True

    # Process item operations
    def update_Item(self, ProgressValue, ItemIndex, Item, SQLs, KodiDBs, IncrementalSync, ClassObject, WorkerId):
        # Ignore extras received through generic scans or later server events.
        if Item['Type'] not in emby_db.EmbyTypes or Item.get('ExtraType'):
            return True


        with utils.SafeLock(LockPause):
            ClassObject.change(Item, IncrementalSync)

        if "Name" in Item:
            ProgressMsg = Item.get('Name', "unknown")
        elif "Path" in Item:
            ProgressMsg = Item['Path']
        else:
            ProgressMsg = "unknown"

        self.update_worker_progress(WorkerId, ProgressValue, f"{Item['Type']}: {ItemIndex}", ProgressMsg)


        if not self.pause_workers(WorkerId, SQLs, ClassObject):
            return False

        if utils.SystemShutdown:
            dbio.DBCloseRW(KodiDBs, WorkerId, SQLs)
            self.close_Worker(WorkerId, False, False, SQLs)
            return False

        del Item
        return True

    @staticmethod
    def needs_initial_userdata(Item):
        if Item.get('UpdateItem') is not False or Item.get('ReusedKodiItem') or Item.get('Type') == 'Playlist':
            return True
        UserData = Item.get('UserData') or {}
        return bool(
            UserData.get('IsFavorite')
            or Item.get('IsFavorite')
            or UserData.get('Played')
            or UserData.get('PlayCount')
            or UserData.get('PlaybackPositionTicks')
            or UserData.get('LastPlayedDate')
        )

    def update_UserData(self, ProgressValue, ItemIndex, Item, SQLs, KodiDBs, IncrementalSync, ClassObject, UpdateFavorite, WorkerId, UpdateProgress):
        if UpdateProgress:
            self.update_worker_progress(WorkerId, ProgressValue, f"{Item['Type']}: {ItemIndex}", str(Item['Id']))

        Update = False

        if Item['Type'] in utils.FavoriteTypes:
            Update = ClassObject.userdata(Item, IncrementalSync, UpdateFavorite)

        if utils.SystemShutdown:
            dbio.DBCloseRW(KodiDBs, WorkerId, SQLs)
            self.close_Worker(WorkerId, False, False, SQLs)
            return False, False

        del Item
        return True, Update

    def remove_Item(self, ProgressValue, ItemIndex, Item, SQLs, KodiDBs, IncrementalSync, ClassObject):
        self.update_worker_progress(self.RemoveId, ProgressValue, f"{Item['Type']}: {ItemIndex}", str(Item['Id']))

        with utils.SafeLock(LockPause):
            ClassObject.remove(Item, IncrementalSync)

        if not self.pause_workers(self.RemoveId, SQLs, ClassObject):
            return False

        if utils.SystemShutdown:
            dbio.DBCloseRW(KodiDBs, self.RemoveId, SQLs)
            self.close_Worker(self.RemoveId, False, False, SQLs)
            return False

        del Item
        return True

    def pause_workers(self, WorkerId, SQLs, ClassObject):
        with utils.SafeLock(LockPauseBusy):
            if not self.Worker_is_paused(WorkerId):
                return True
            # Persist Kodi changes before acknowledging the corresponding Emby jobs.
            Databases = [Key for Key, Value in SQLs.items() if Value and Key != "emby"]
            if SQLs.get("emby"):
                Databases.append(self.ServerData['ServerId'])
            Databases = ",".join(Databases)
            while not LockPause.acquire(timeout=0.1):
                if utils.SystemShutdown:
                    return False
            try:
                if Databases:
                    OwnsEmby = bool(SQLs.get("emby"))
                    try:
                        dbio.DBCloseRW(Databases, WorkerId, SQLs)
                    finally:
                        if OwnsEmby and self.LockDBRWOpen.locked():
                            self.LockDBRWOpen.release()
                with utils.SafeLock(utils.SyncPauseCondition):
                    while self.Worker_is_paused(WorkerId):
                        if utils.SystemShutdown or self.recovery_stopped():
                            utils.close_ProgressBar(WorkerId)
                            return False
                        utils.SyncPauseCondition.wait(timeout=0.1)
                if Databases:
                    while not self.LockDBRWOpen.acquire(timeout=0.1):
                        if utils.SystemShutdown:
                            return False
                    try:
                        dbio.DBOpenRW(Databases, WorkerId, SQLs)
                    except Exception:
                        self.LockDBRWOpen.release()
                        raise
                if ClassObject:
                    ScopedDBs = getattr(ClassObject, "_ScopedDBs", None)
                    ClassObject.update_SQLs(self._scoped_sqls(SQLs, ScopedDBs) if isinstance(ScopedDBs, str) else SQLs)
            finally:
                LockPause.release()
        return True

    @staticmethod
    def _scoped_sqls(SQLs, KodiDBs):
        Allowed = ("emby",) + tuple(Db for Db in (KodiDBs or "").split(",") if Db in ("video", "music"))
        return {Key: SQLs[Key] for Key in Allowed if Key in SQLs}

    def load_libraryObject(self, MediaType, SQLs):
        if MediaType == "Movie":
            return movies.Movies(self, SQLs)

        if MediaType == "Video":
            return videos.Videos(self, SQLs)

        if MediaType == "MusicVideo":
            return musicvideo.MusicVideo(self, SQLs)

        if MediaType == "MusicAlbum":
            return musicalbum.MusicAlbum(self, SQLs)

        if MediaType == 'Audio':
            return audio.Audio(self, SQLs)

        if MediaType == "Episode":
            return episode.Episode(self, SQLs)

        if MediaType == "Season":
            return season.Season(self, SQLs)

        if MediaType == "Folder":
            return folder.Folder(SQLs)

        if MediaType == "BoxSet":
            return boxsets.BoxSets(self, SQLs)

        if MediaType == "Genre":
            return genre.Genre(self, SQLs)

        if MediaType == "Series":
            return series.Series(self, SQLs)

        if MediaType == "MusicGenre":
            return musicgenre.MusicGenre(self, SQLs)

        if MediaType == "MusicArtist":
            return musicartist.MusicArtist(self, SQLs)

        if MediaType == "Tag":
            return tag.Tag(self, SQLs)

        if MediaType == "Person":
            return person.Person(self, SQLs)

        if MediaType == "Studio":
            return studio.Studio(self, SQLs)

        if MediaType == "Playlist":
            return playlist.Playlist(self, SQLs)


        return None

    def _get_pending_jobs(self):
        LibraryType = type(self)
        for MethodName in ("worker_userdata", "worker_remove", "worker_update", "worker_library_remove", "worker_library_add"):
            if getattr(getattr(self, MethodName, None), "__func__", None) is not getattr(LibraryType, MethodName):
                return None
        ServerId = self.ServerData.get("ServerId")
        if not ServerId:
            return None
        try:
            EmbyDB = dbio.DBOpenRO(ServerId, "RunJobs")
            try:
                GetPending = getattr(EmbyDB, "get_pending_jobs", None)
                return GetPending() if GetPending else None
            finally:
                dbio.DBCloseRO(ServerId, "RunJobs")
        except sqlite3.Error:
            return None

    @series_regions.pause_during_sync()
    def RunJobs(self, IncrementalSync, DropJobs):
        if utils.SystemShutdown or not self.SettingsLoaded or self.JobBusy:
            return False

        if DropJobs:
            self.JobBusy = True
        try:
            Pending = self._get_pending_jobs()
            if Pending is None:
                UserDataComplete = self.worker_userdata(IncrementalSync) is not False
            elif Pending["userdata"]:
                UserDataComplete = self.worker_userdata(IncrementalSync, SkipEmptyCheck=True) is not False
            else:
                UserDataComplete = True

            Busy = utils.SyncPause.get(self.ServerBusyId, False)
            if Busy:
                Complete = False
                RanContent = False
            else:
                RanRemove = Pending is None or Pending["remove"]
                RemoveOk = self.worker_remove(IncrementalSync) if RanRemove else True
                RanUpdate = RemoveOk and (Pending is None or Pending["update"] or RanRemove)
                UpdateOk = self.worker_update(IncrementalSync) if RanUpdate else True
                Complete = bool(RemoveOk and UpdateOk)
                RanContent = RanRemove or RanUpdate

            if Busy or Complete:
                RanLibRemove = Pending is None or Pending["library_remove"]
                LibRemoveOk = self.worker_library_remove() if RanLibRemove else True
                if LibRemoveOk:
                    RanLibAdd = Pending is None or Pending["library_add"] or RanLibRemove
                    if RanLibAdd and self.worker_library_add() is False:
                        Complete = False
                    RanContent = RanContent or RanLibRemove or RanLibAdd
                else:
                    Complete = False

            if Pending is None or RanContent:
                UserDataComplete = self.worker_userdata(IncrementalSync) is not False and UserDataComplete

            Complete = bool(Complete and UserDataComplete and not utils.SystemShutdown)
            # Startup owns its final checkpoint and reload; background retries may finish later.
            if Complete and not self.LockKodiStartSync.locked():
                self.finish_first_sync()
            return Complete
        finally:
            if DropJobs:
                self.JobBusy = False

    # Select from libraries synced. Either update or repair libraries.
    # Send event back to service.py
    def select_libraries(self, mode):
        self.Views.refresh_views()
        LibrariesSelected = ()
        LibrariesSelectedIds = ()
        cache.reset()
        embydb = dbio.DBOpenRO(self.ServerData['ServerId'], self.SelectLibrariesId)

        if mode in ('RepairLibrarySelection', 'RemoveLibrarySelection', 'UpdateLibrarySelection'):
            PendingSyncRemoved = embydb.get_LibraryRemove_EmbyLibraryIds()

            for LibrarySyncedId, LibrarySyncedName, _, _ in self.LibrarySynced:
                if LibrarySyncedName != "shared" and LibrarySyncedId not in PendingSyncRemoved:
                    if LibrarySyncedId not in LibrariesSelectedIds:
                        LibrariesSelectedIds += (LibrarySyncedId,)
                        Name = self.Views.ViewItems.get(LibrarySyncedId, (LibrarySyncedName,))[0]
                        LibrariesSelected += ({'Id': LibrarySyncedId, 'Name': Name},)
        else: # AddLibrarySelection
            AvailableLibs = copy.Object(self.Views.ViewItems)
            PendingSyncAdded = embydb.get_LibraryAdd_EmbyLibraryIds()

            for AvailableLibId, AvailableLib in list(AvailableLibs.items()):
                if AvailableLib[1] in ("movies", "musicvideos", "tvshows", "music", "audiobooks", "podcasts", "mixed", "homevideos", "playlists") and AvailableLibId not in self.LibrarySyncedNames and AvailableLibId not in PendingSyncAdded:
                    LibrariesSelected += ({'Id': AvailableLibId, 'Name': AvailableLib[0]},)

        SelectionMenu = [x['Name'] for x in LibrariesSelected]
        SelectionMenu.insert(0, utils.Translate(33121))

        if mode == 'RepairLibrarySelection':
            Text = utils.Translate(33432)
        elif mode == 'RemoveLibrarySelection':
            Text = utils.Translate(33434)
        elif mode == 'UpdateLibrarySelection':
            Text = utils.Translate(33433)
        elif mode == 'AddLibrarySelection':
            Text = utils.Translate(33120)
        else:
            dbio.DBCloseRO(self.ServerData['ServerId'], self.SelectLibrariesId)
            return

        Selections = utils.Dialog.multiselect(Text, SelectionMenu)

        if not Selections:
            dbio.DBCloseRO(self.ServerData['ServerId'], self.SelectLibrariesId)
            return

        # "All" selected
        if 0 in Selections:
            Selections = list(range(1, len(LibrariesSelected) + 1))

        utils.close_dialog(10146) # addoninformation
        LibraryIdsRemove = ()
        LibraryRemoveItems = ()
        LibraryIdsAdd = ()

        if mode in ('AddLibrarySelection', 'UpdateLibrarySelection'):
            for x in Selections:
                LibraryIdsAdd += (LibrariesSelected[x - 1]['Id'],)
        elif mode == 'RepairLibrarySelection':
            for x in Selections:
                LibraryRemoveItems += (LibrariesSelected[x - 1],)
                LibraryIdsRemove += (LibrariesSelected[x - 1]['Id'],)
                LibraryIdsAdd += (LibrariesSelected[x - 1]['Id'],)
        elif mode == 'RemoveLibrarySelection':
            for x in Selections:
                LibraryRemoveItems += (LibrariesSelected[x - 1],)
                LibraryIdsRemove += (LibrariesSelected[x - 1]['Id'],)

        dbio.DBCloseRO(self.ServerData['ServerId'], self.SelectLibrariesId)
        SQLs = self.open_EmbyDBRW(self.SelectLibrariesId, True)

        if LibraryRemoveItems:
            # detect shared content type
            removeGlobalVideoContent = True

            for LibrarySyncedId, _, LibrarySyncedEmbyType, _ in self.LibrarySynced:
                if LibrarySyncedId not in LibraryIdsRemove + ('999999999', '999999998') and LibrarySyncedEmbyType in ('Movie', 'Series', 'Video', 'MusicVideo'):
                    removeGlobalVideoContent = False
                    break

            if removeGlobalVideoContent:
                SQLs["emby"].remove_LibrarySynced("999999999")
                SQLs["emby"].add_LibraryRemove("999999999", "Person")
                SQLs["emby"].remove_LibrarySynced("999999998")
                SQLs["emby"].add_LibraryRemove("999999998", "Video")

            # Remove libraries
            for LibraryIdRemove in LibraryRemoveItems:
                SQLs["emby"].remove_LibrarySynced(LibraryIdRemove["Id"])
                SQLs["emby"].add_LibraryRemove(LibraryIdRemove["Id"], LibraryIdRemove["Name"])

            self.load_LibrarySynced(SQLs)

        if LibraryIdsAdd:
            # detect shared content type
            syncGlobalVideoContent = False

            for LibraryIdAdd in LibraryIdsAdd:
                if LibraryIdAdd in self.Views.ViewItems:
                    ViewData = self.Views.ViewItems[LibraryIdAdd]

                    if ViewData[1] in ('movies', 'tvshows', 'mixed', 'musicvideos'):
                        syncGlobalVideoContent = True
                        break

            for LibrarySyncedId, _, LibrarySyncedEmbyType, _ in self.LibrarySynced:
                if LibrarySyncedId == "999999999" and LibrarySyncedEmbyType == "Person":
                    syncGlobalVideoContent = False

            if syncGlobalVideoContent:
                # Keep the shared scope for retained people's deltas, without a global preload.
                SQLs["emby"].add_LibraryAdd("999999999", "shared", "Person", "video")

            # Add libraries
            for LibraryId in LibraryIdsAdd:
                if LibraryId in self.Views.ViewItems:
                    ViewData = self.Views.ViewItems[LibraryId]
                    library_type = ViewData[1]
                    # Updating an existing sync keeps its Kodi tag. Repair creates a fresh sync.
                    library_name = self.LibrarySyncedNames[LibraryId] if mode == 'UpdateLibrarySelection' else ViewData[0]

                    # content specific libraries
                    if library_type == 'mixed':
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "MusicGenre", "video,music")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "MusicArtist", "video,music")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Genre", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Tag", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Studio", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Movie", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Video", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Series", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Season", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Episode", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "MusicVideo", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "MusicAlbum", "music")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Audio", "music")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "BoxSet", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Folder", "none")
                    elif library_type == 'movies':
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Genre", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Tag", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Movie", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "BoxSet", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Folder", "none")
                    elif library_type == 'musicvideos':
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "MusicGenre", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "MusicArtist", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Tag", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "MusicVideo", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Folder", "none")
                    elif library_type == 'homevideos':
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Genre", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Tag", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Video", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "BoxSet", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Folder", "none")
                    elif library_type == 'tvshows':
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Tag", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Studio", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Genre", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Series", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Season", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Episode", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Folder", "none")
                    elif library_type in ('music', 'audiobooks', 'podcasts'):
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "MusicGenre", "music")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "MusicArtist", "music")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "MusicAlbum", "music")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Audio", "music")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Folder", "none")
                    elif library_type == 'playlists':
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Studio", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "MusicGenre", "video,music")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "MusicArtist", "video,music")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "MusicAlbum", "music")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Genre", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Tag", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Series", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Season", "video")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "MusicAlbum", "music")
                        SQLs["emby"].add_LibraryAdd(LibraryId, library_name, "Playlist", "video,music")

                    xbmc.log(f"EMBY.database.library: Queued Emby library {LibraryId} for sync", xbmc.LOGINFO)
                else:
                    xbmc.log(f"EMBY.database.library: Requested Emby library {LibraryId} was not found", xbmc.LOGWARNING)

        self.close_EmbyDBRW(self.SelectLibrariesId, SQLs)

        if LibraryIdsRemove:
            utils.start_thread(self.worker_library_remove, ())

        if LibraryIdsAdd and not LibraryIdsRemove:
            utils.start_thread(self.worker_library_add, ())

    def refresh_boxsets(self):  # threaded by caller
        utils.close_dialog(10146) # addoninformation
        SQLs = self.open_EmbyDBRW("refresh_boxsets", False)

        for LibrarySyncedLibraryId, LibrarySyncedLibraryName, LibrarySyncedEmbyType, _ in self.LibrarySynced:
            if LibrarySyncedEmbyType == "BoxSet":
                items = SQLs["emby"].get_boxsets()

                for item in items:
                    SQLs["emby"].add_RemoveItem(item[0], LibrarySyncedLibraryId)

                SQLs["emby"].add_LibraryAdd(LibrarySyncedLibraryId, LibrarySyncedLibraryName, "BoxSet", "video")

        self.close_EmbyDBRW("refresh_boxsets", SQLs)
        self.worker_remove(False)
        self.worker_library_add()

    # Add item_id to userdata queue
    @staticmethod
    def get_userdata_runtime(Position, Percentage, Runtime):
        if Runtime and Runtime > 0:
            return Runtime
        # A percentage is usable only with the position from that same event.
        if Position and Position > 0 and Percentage and 0 < Percentage < 100:
            return round(Position * 100 / Percentage)
        return None

    @staticmethod
    def without_playstate(Item):
        return (Item[0], Item[1], None, None, Item[4], None, None, None, *Item[8:])

    @staticmethod
    def merge_userdata(Older, Newer):
        # A favorite-only update must not replace playback data. Zero and False
        # are explicit changes. Keep positions paired with their own percentages.
        Id, Type, Position, Count, Favorite, Played, Date, Percent, Unplayed, *Runtime = Newer
        return (Id, Type or Older[1], Position if Position is not None else Older[2],
                Count if Count is not None or Played is not None else Older[3],
                Favorite if Favorite is not None else Older[4],
                Played if Played is not None or Count is not None else Older[5],
                Date if Date is not None else Older[6],
                Percent if Position is not None else Older[7],
                Unplayed if Unplayed is not None else Older[8],
                Runtime[0] if Runtime and Runtime[0] else (Older[9] if len(Older) > 9 else None))

    def userdata(self, Items, IncrementalSync, ProcessUpdates=True):  # threaded by caller -> websocket via monitor

        # WebSocket events omit the type; the worker resolves it from the local mapping.
        Items = tuple(Item for Item in (Items or ()) if Item[1] is None or Item[1] in utils.FavoriteTypes)

        if Items:
            def SaveUserdata(EmbyDB):
                EmbyDB.add_Userdatas(Item[:9] for Item in Items)
                Runtimes = []
                for Item in Items:
                    if Item[1] not in (None, 'Movie', 'Episode', 'Video', 'MusicVideo'):
                        continue
                    ExactRuntime = Item[9] if len(Item) > 9 else None
                    Runtime = self.get_userdata_runtime(Item[2], Item[7], ExactRuntime)
                    if Runtime:
                        Runtimes.append((Item[0], Runtime, bool(ExactRuntime and ExactRuntime > 0)))
                if Runtimes:
                    EmbyDB.add_UserdataRuntimes(Runtimes)

            with utils.SafeLock(self.UserDataLock):
                Live = self.StartupLiveData
                if not IncrementalSync and (Live or self.StartupLocalPlayback):
                    Merged = []
                    for Item in Items:
                        Key = str(Item[0])
                        if Key in self.StartupLocalPlayback:
                            Item = self.without_playstate(Item)
                        Merged.append(self.merge_userdata(Item, Live[Key]) if Key in Live else Item)
                    Items = Merged
                self.write_EmbyDB("userdata", SaveUserdata)
                if Live is not None and IncrementalSync:
                    for Item in Items:
                        Key = str(Item[0])
                        Live[Key] = self.merge_userdata(Live[Key], Item) if Key in Live else Item

            if ProcessUpdates:
                self.worker_userdata(IncrementalSync)

    # Add item_id to updated queue
    def updated(self, Items, IncrementalSync, ProcessUpdates=True):  # threaded by caller

        if Items:
            self.write_EmbyDB("updated", lambda EmbyDB: EmbyDB.add_UpdateItems(Items))

            if ProcessUpdates:
                if not utils.SyncPause.get(self.ServerBusyId, False):
                    self.worker_update(IncrementalSync)

    # Add item_id to removed queue
    def removed(self, Ids, IncrementalSync, ProcessUpdates=True):  # threaded by caller

        if Ids:
            self.write_EmbyDB("removed", lambda EmbyDB: EmbyDB.add_RemoveItems_EmbyId(Ids))

            if ProcessUpdates:
                if not utils.SyncPause.get(self.ServerBusyId, False):
                    self.worker_remove(IncrementalSync)

    # Add item_id to removed queue

    def Worker_is_paused(self, WorkerId):
        if self.BackgroundRecovery and self.StartupProgressThread == threading.get_ident() and xbmc.getCondVisibility("Player.HasMedia"):
            return True
        if WorkerId == "RunSyncJobsAsync" and self.LockKodiStartSync.locked():
            return True

        for Key, Busy in list(utils.SyncPause.items()):
            if Busy:
                if WorkerId.endswith("remove") and Key == self.ServerBusyId: # Continue removes, even emby server is busy
                    continue

                if Key.endswith("server_busy") and Key != self.ServerBusyId:
                    continue

                if Key.endswith("server_starting") and Key != self.ServerStartingId:
                    continue

                if Key.endswith("database_init") and Key != self.ServerDatabaseInitId:
                    continue

                if Key.endswith("server_reconnecting") and Key != self.ServerReconnectingId:
                    continue


                if Key.endswith("server_startscync") and Key != self.ServerStartSyncId:
                    continue

                return True

        return False


    def ItemsSort(self, GeneratorFunction, SQLs, Items, Reverse, RecordsPercent):
        # Pack temporary records in memory to keep large updates compact. These bytes
        # are produced and consumed here. Use JSON equality only for repeated IDs.
        SortItems = {MediaType: [] for MediaType in
            ('Movie', 'Video', 'BoxSet', 'MusicVideo', 'Series', 'Episode', 'MusicAlbum', 'MusicArtist',
             'AlbumArtist', 'Season', 'Folder', 'Audio', 'Genre', 'MusicGenre', 'Tag', 'Person', 'Studio', 'Playlist')}
        Others = []
        Seen = {}

        for Index, (Valid, Item) in enumerate(GeneratorFunction(SQLs, Items, RecordsPercent), 1):
            if Index % 100 == 0:
                xbmc.sleep(0) # release GIL

            if not Item:
                continue

            MediaType = Item['Type'] if Valid else None
            if MediaType in SortItems:
                Group = SortItems[MediaType]
            else:
                if Valid:  # e.g. PlaceHolder
                    xbmc.log(f"EMBY.database.library: Unsupported item type: {MediaType}", xbmc.LOGDEBUG)
                MediaType = None
                Group = Others

            Key = (MediaType, Item.get('Id'))
            Previous = Seen.get(Key)
            if Previous is not None:
                if isinstance(Previous, bytes):
                    Previous = {json.dumps(marshal.loads(Previous))}
                    Seen[Key] = Previous
                Serialized = json.dumps(Item)
                if Serialized in Previous:
                    continue
                Previous.add(Serialized)

            Packed = marshal.dumps(Item)
            if Previous is None:
                Seen[Key] = Packed
            Group.append(Packed)

        if Reverse: # on remove, reverse sort order
            return {"video": [SortItems['Person'], SortItems['Studio'], SortItems['Genre'], SortItems['Tag'], SortItems['BoxSet'], SortItems['Video'], SortItems['Movie'], SortItems['Episode'], SortItems['Season'], SortItems['Series']], "music,video": [SortItems['MusicGenre'], SortItems['Audio'], SortItems['MusicVideo'], SortItems['MusicAlbum'], SortItems['MusicArtist'], SortItems['Playlist']], "none": [SortItems['Folder']]}, Others

        return {"video": [SortItems['Person'], SortItems['Studio'], SortItems['Genre'], SortItems['Tag'], SortItems['Series'], SortItems['Season'], SortItems['Episode'], SortItems['Movie'], SortItems['Video'], SortItems['BoxSet']], "music,video": [SortItems['MusicGenre'], SortItems['MusicArtist'], SortItems['MusicAlbum'], SortItems['MusicVideo'], SortItems['Audio'], SortItems['Playlist']], "none": [SortItems['Folder']]}, Others


def content_available(CategoryItems):
    for CategoryItem in CategoryItems:
        if CategoryItem:
            return True

    return False


def get_content_database(KodiDBs, Items, RefreshVideo, RefreshAudio):
    if Items:
        if KodiDBs.find("music") != -1:
            RefreshAudio = True

        if KodiDBs.find("video") != -1:
            RefreshVideo = True

    return RefreshVideo, RefreshAudio
