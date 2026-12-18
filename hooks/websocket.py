import threading
from time import monotonic
import json
import sqlite3
import xbmc
from helper import utils, playerops, queue, player, cache
from database import dbio

class WebSocket:
    def __init__(self, ServerData, ThreadsRunningCondition, EmbySession, API, Library, WebsocketRunning, WebsocketMessageQueue):
        self.ServerData = ServerData
        self.EmbySession = EmbySession
        self.API = API
        self.library = Library
        self.WebsocketRunning = WebsocketRunning
        self.WebsocketMessageQueue = WebsocketMessageQueue
        self.ConnectionInProgress = False
        self.Tasks = {}
        self.RefreshProgressRunning = False
        self.RefreshProgressInit = False
        self.LibraryChangedQueue = queue.Queue()
        self.ProgressCondition = threading.Condition()
        self.ThreadsRunningCondition = ThreadsRunningCondition
        self.EmbyServerSyncCheckIdleEvent = threading.Event()
        self.RefreshProgressId = f"{self.ServerData['ServerId']}_refresh_progress"
        self.RefreshTaskId = f"{self.ServerData['ServerId']}_task"

    def Message(self):  # threaded
        self.RefreshProgressId = f"{self.ServerData['ServerId']}_refresh_progress"
        self.RefreshTaskId = f"{self.ServerData['ServerId']}_task"
        self.WebsocketRunning[0] = True
        utils.start_thread(self.EmbyServerSyncCheck, ())
        utils.start_thread(self.LibraryChanged, ())

        with utils.SafeLock(self.ThreadsRunningCondition):
            self.ThreadsRunningCondition.notify_all()

        with utils.SafeLock(self.ProgressCondition):
            self.ProgressCondition.notify_all()

        try:
            while True:
                IncomingData = self.WebsocketMessageQueue.get()

                if IncomingData == "QUIT":
                    break

                if IncomingData in ("DISCONNECTED", "RECONNECTED"):
                    self.close_EmbyServerBusy()
                    if IncomingData == "RECONNECTED":
                        self.LibraryChangedQueue.put((("reconnect", ()),))
                    continue

                try:
                    IncomingData = json.loads(IncomingData)
                except Exception as Error: # connection interrupted and data corrupted
                    xbmc.log(f"EMBY.hooks.websocket: Invalid message from {self.ServerData['ServerId']}: {type(Error).__name__}", xbmc.LOGERROR)
                    continue

                try:
                    if IncomingData['MessageType'] == 'GeneralCommand':
                        if 'Text' in IncomingData['Data']['Arguments']:
                            Text = IncomingData['Data']['Arguments']['Text']
                        else:
                            Text = ""

                        if IncomingData['Data']['Name'] == 'DisplayMessage':
                            if IncomingData['Data']['Arguments']['Header'] == "remotecommand":
                                continue
                            utils.Dialog.notification(heading=IncomingData['Data']['Arguments']['Header'], message=Text, icon=utils.icon, time=utils.displayMessage)
                        elif IncomingData['Data']['Name'] == 'SetCurrentPlaylistItem':
                            playerops.PlayPlaylistItem(playerops.PlayerId, IncomingData['Data']['Arguments']['PlaylistItemId'])
                        elif IncomingData['Data']['Name'] == 'RemoveFromPlaylist':
                            PlaylistItemIds = IncomingData['Data']['Arguments']['PlaylistItemIds'].split(",")

                            for PlaylistItemId in PlaylistItemIds:
                                playerops.RemovePlaylistItem(playerops.PlayerId, int(PlaylistItemId))
                        elif IncomingData['Data']['Name'] in ('Mute', 'Unmute'):
                            xbmc.executebuiltin('Mute')
                        elif IncomingData['Data']['Name'] == 'SetVolume':
                            xbmc.executebuiltin(f"SetVolume({IncomingData['Data']['Arguments']['Volume']},showvolumebar)")
                        elif IncomingData['Data']['Name'] == 'SetRepeatMode':
                            RepeatModeEmby = IncomingData["Data"]["Arguments"]["RepeatMode"].lower()

                            if RepeatModeEmby == "repeatall":
                                RepeatMode = "RepeatAll"
                            elif RepeatModeEmby == "repeatone":
                                RepeatMode = "RepeatOne"
                            elif RepeatModeEmby == "repeatnone":
                                RepeatMode = "RepeatOff"
                            else:
                                continue

                            xbmc.executebuiltin(f"PlayerControl({RepeatMode})")
                        elif IncomingData['Data']['Name'] == 'SetShuffle':
                            Shuffle = IncomingData["Data"]["Arguments"]["Shuffle"].lower()
                            ShuffleCommand = {"true": "RandomOn", "false": "RandomOff"}.get(Shuffle)

                            if ShuffleCommand:
                                xbmc.executebuiltin(f"PlayerControl({ShuffleCommand})")
                        elif IncomingData['Data']['Name'] == 'SetPlaybackRate':
                            PlaybackRate = IncomingData["Data"]["Arguments"]["PlaybackRate"]
                            playerops.SetSpeed(float(PlaybackRate))
                        elif IncomingData['Data']['Name'] == 'SetAudioStreamIndex':
                            StreamIndexEmby = str(IncomingData["Data"]["Arguments"]["Index"])

                            if StreamIndexEmby in player.PlayingItem["IndexMappingAudioEmby"]:
                                utils.SendJson("Player.SetAudioStream", f'{{"playerid": {playerops.PlayerId}, "stream": {player.PlayingItem["IndexMappingAudioEmby"][StreamIndexEmby]}}}', True)
                        elif IncomingData['Data']['Name'] == 'SetSubtitleStreamIndex':
                            StreamIndexEmby = str(IncomingData["Data"]["Arguments"]["Index"])

                            if StreamIndexEmby in player.PlayingItem["IndexMappingSubtitleEmby"]:
                                utils.SendJson("Player.SetSubtitle", f'{{"playerid": {playerops.PlayerId}, "subtitle": {player.PlayingItem["IndexMappingSubtitleEmby"][StreamIndexEmby]}}}', True)
                        elif IncomingData['Data']['Name'] == 'GoHome':
                            utils.ActivateWindow("home", "")
                        elif IncomingData['Data']['Name'] == 'Guide':
                            utils.ActivateWindow("tvguide", "")
                        elif IncomingData['Data']['Name'] == 'MoveUp':
                            xbmc.executebuiltin("Action(Up)")
                        elif IncomingData['Data']['Name'] == 'MoveDown':
                            xbmc.executebuiltin("Action(Down)")
                        elif IncomingData['Data']['Name'] == 'MoveRight':
                            xbmc.executebuiltin("Action(Right)")
                        elif IncomingData['Data']['Name'] == 'MoveLeft':
                            xbmc.executebuiltin("Action(Left)")
                        elif IncomingData['Data']['Name'] == 'ToggleFullscreen':
                            xbmc.executebuiltin('Action(FullScreen)')
                        elif IncomingData['Data']['Name'] == 'ToggleOsdMenu':
                            xbmc.executebuiltin('Action(OSD)')
                        elif IncomingData['Data']['Name'] == 'ToggleContextMenu':
                            xbmc.executebuiltin('Action(ContextMenu)')
                        elif IncomingData['Data']['Name'] == 'Select':
                            xbmc.executebuiltin('Action(Select)')
                        elif IncomingData['Data']['Name'] == 'Back':
                            xbmc.executebuiltin('Action(back)')
                        elif IncomingData['Data']['Name'] == 'NextLetter':
                            xbmc.executebuiltin('Action(NextLetter)')
                        elif IncomingData['Data']['Name'] == 'PreviousLetter':
                            xbmc.executebuiltin('Action(PrevLetter)')
                        elif IncomingData['Data']['Name'] == 'GoToSearch':
                            xbmc.executebuiltin('VideoLibrary.Search')
                        elif IncomingData['Data']['Name'] == 'GoToSettings':
                            utils.ActivateWindow("settings", "")
                        elif IncomingData['Data']['Name'] == 'PageUp':
                            xbmc.executebuiltin('Action(PageUp)')
                        elif IncomingData['Data']['Name'] == 'PageDown':
                            xbmc.executebuiltin('Action(PageDown)')
                        elif IncomingData['Data']['Name'] == 'TakeScreenshot':
                            xbmc.executebuiltin('TakeScreenshot')
                        elif IncomingData['Data']['Name'] == 'ToggleMute':
                            xbmc.executebuiltin('Mute')
                        elif IncomingData['Data']['Name'] == 'VolumeUp':
                            xbmc.executebuiltin('Action(VolumeUp)')
                        elif IncomingData['Data']['Name'] == 'VolumeDown':
                            xbmc.executebuiltin('Action(VolumeDown)')
                    elif IncomingData['MessageType'] == 'ScheduledTasksInfo':
                        self.update_scheduled_tasks(IncomingData['Data'])
                    elif IncomingData['MessageType'] == 'RefreshProgress':
                        if not utils.PauseRefreshLibrary:
                            continue

                        with utils.SafeLock(self.ProgressCondition):
                            self.RefreshProgressRunning = True
                            if not self.RefreshProgressInit:
                                self.RefreshProgressInit = True
                                if utils.busyMsg:
                                    utils.create_ProgressBar(self.RefreshProgressId, utils.Translate(33199), utils.Translate(33411))
                                self.EmbyServerSyncCheckIdleEvent.set()
                            self.ProgressCondition.notify_all()

                        if utils.busyMsg:
                            utils.update_ProgressBar(self.RefreshProgressId, float(IncomingData['Data']['Progress']), utils.Translate(33199), utils.Translate(33414))
                    elif IncomingData['MessageType'] == 'UserDataChanged':
                        if IncomingData['Data']['UserId'] != self.ServerData['UserId']:
                            continue

                        ItemsUserData = IncomingData['Data']['UserDataList']
                        for ItemData in ItemsUserData:
                            cache.update_userdata_Emby(ItemData.get("ItemId"), self.ServerData['ServerId'],
                                ItemData.get("PlaybackPositionTicks"), ItemData.get("PlayCount"), ItemData.get("IsFavorite"),
                                ItemData.get("Played"), ItemData.get("LastPlayedDate"), ItemData.get("PlayedPercentage"))

                        RelatedMovies = []
                        UpdateData = self.get_userdata_updates(ItemsUserData, RelatedMovies)
                        if UpdateData:
                            self.LibraryChangedQueue.put((("userdata", UpdateData),))
                        if RelatedMovies:
                            self.LibraryChangedQueue.put((("movie_favorites", RelatedMovies),))
                    elif IncomingData['MessageType'] in ('UserUpdated', 'UserConfigurationUpdated'):
                        self.LibraryChangedQueue.put((("views", ()),))
                    elif IncomingData['MessageType'] == 'LibraryChanged':
                        ItemsUpdated = IncomingData['Data']['ItemsUpdated'] + IncomingData['Data']['ItemsAdded']
                        ItemsRemoved = IncomingData['Data']['ItemsRemoved']

                        # A previously hidden synced view can reappear with the same id.
                        if any(str(ItemId) in self.library.LibrarySyncedNames for ItemId in ItemsUpdated + ItemsRemoved):
                            self.LibraryChangedQueue.put((("views", ()),))

                        # Reset cache
                        for ItemId in ItemsRemoved:
                            cache.remove(ItemId, self.ServerData['ServerId'])

                        for ItemId in ItemsUpdated:
                            cache.remove(ItemId, self.ServerData['ServerId'])


                        UpdateItemIds = len(ItemsUpdated) * [None] # preallocate memory

                        for Index, ItemId in enumerate(ItemsUpdated):
                            UpdateItemIds[Index] = (ItemId, "unknown", "unknown")

                        UpdateItemIds = list(dict.fromkeys(UpdateItemIds)) # filter duplicates

                        if ItemsRemoved:
                            self.LibraryChangedQueue.put((("remove", IncomingData['Data']['ItemsRemoved']),))

                        if UpdateItemIds:
                            self.LibraryChangedQueue.put((("update", UpdateItemIds),))
                    elif IncomingData['MessageType'] == 'ServerRestarting':
                        xbmc.log(f"EMBY.hooks.websocket: [ Emby server {self.ServerData['ServerId']}: ServerRestarting ]", xbmc.LOGINFO)
                        self.close_EmbyServerBusy()

                        if utils.restartMsg:
                            utils.Dialog.notification(heading=utils.addon_name, message=utils.Translate(33006), icon=utils.icon, time=utils.displayMessage)

                        if self.ServerData['ServerId'] in utils.EmbyServers:
                            utils.EmbyServers[self.ServerData['ServerId']].ServerReconnect(False)
                    elif IncomingData['MessageType'] == 'ServerShuttingDown':
                        xbmc.log(f"EMBY.hooks.websocket: [ Emby server {self.ServerData['ServerId']}: ServerShuttingDown ]", xbmc.LOGINFO)
                        self.close_EmbyServerBusy()
                        utils.Dialog.notification(heading=utils.addon_name, message=utils.Translate(33236), time=utils.displayMessage)

                        if self.ServerData['ServerId'] in utils.EmbyServers:
                            utils.EmbyServers[self.ServerData['ServerId']].ServerReconnect(False)
                    elif IncomingData['MessageType'] == 'RestartRequired':
                        xbmc.log(f"EMBY.hooks.websocket: [ Emby server {self.ServerData['ServerId']}: RestartRequired ]", xbmc.LOGDEBUG)
                        utils.Dialog.notification(heading=utils.addon_name, message=utils.Translate(33237), time=utils.displayMessage)
                    elif IncomingData['MessageType'] == 'Play':
                        Data = IncomingData['Data']
                        StartPosition = Data.get('StartPositionTicks')
                        playerops.PlayEmby(Data['ItemIds'], Data['PlayCommand'], int(Data.get('StartIndex') or 0),
                                           int(StartPosition) if StartPosition is not None else -1,
                                           self.ServerData, self.API, Data.get('MediaSourceId'))
                    elif IncomingData['MessageType'] == 'Playstate':
                        if playerops.PlayerId != -1:
                            if IncomingData['Data']['Command'] == 'Seek':
                                playerops.Seek(int(IncomingData['Data']['SeekPositionTicks']))
                            elif IncomingData['Data']['Command'] == 'SeekRelative':
                                playerops.Seek(int(IncomingData['Data']['SeekPositionTicks']), Relative=True)
                            elif IncomingData['Data']['Command'] == "Stop":
                                playerops.Stop()
                            elif IncomingData['Data']['Command'] == "Unpause":
                                playerops.Unpause()
                            elif IncomingData['Data']['Command'] == "Pause":
                                playerops.Pause(WaitForPlayback=True)
                            elif IncomingData['Data']['Command'] == "PlayPause": # Toggle pause
                                playerops.PauseToggle()
                            elif IncomingData['Data']['Command'] == "NextTrack":
                                playerops.Next()
                            elif IncomingData['Data']['Command'] == "PreviousTrack":
                                playerops.Previous()
                except Exception as Error:
                    xbmc.log(f"EMBY.hooks.websocket: Message handling failed for {self.ServerData['ServerId']}: {type(Error).__name__}", xbmc.LOGERROR)
        finally:
            self.LibraryChangedQueue.put("QUIT")
            self.WebsocketRunning[0] = False

            with utils.SafeLock(self.ThreadsRunningCondition):
                self.ThreadsRunningCondition.notify_all()

            with utils.SafeLock(self.ProgressCondition):
                self.ProgressCondition.notify_all()

            self.EmbyServerSyncCheckIdleEvent.set()


    @staticmethod
    def _is_paused_task(Task):
        Key = (Task.get("Key") or "").lower()
        return (Task.get("State") == "Running"
                and ((utils.PauseRefreshLibrary and Key.startswith("refreshlibrary"))
                     or (utils.PauseRefreshChapterImages and Key.startswith("refreshchapterimages"))))

    def clear_disabled_scheduled_tasks(self):
        with utils.SafeLock(self.ProgressCondition):
            Disabled = [Name for Name, Task in self.Tasks.items() if not self._is_paused_task(Task)]
            for Name in Disabled:
                utils.close_ProgressBar(f"{self.RefreshTaskId}_{Name}")
                del self.Tasks[Name]
            if Disabled:
                self.ProgressCondition.notify_all()

    def update_scheduled_tasks(self, Tasks):
        with utils.SafeLock(self.ProgressCondition):
            RunningTasks = {}
            for Task in Tasks:
                if self._is_paused_task(Task):
                    RunningTasks[Task["Name"]] = Task

            for Name in self.Tasks.keys() - RunningTasks.keys():
                utils.close_ProgressBar(f"{self.RefreshTaskId}_{Name}")
            if utils.busyMsg:
                for Name in RunningTasks.keys() - self.Tasks.keys():
                    utils.create_ProgressBar(f"{self.RefreshTaskId}_{Name}", utils.Translate(33199), utils.Translate(33411))
            self.Tasks = RunningTasks
            if RunningTasks:
                self.EmbyServerSyncCheckIdleEvent.set()
            self.ProgressCondition.notify_all()
            ProgressTasks = list(RunningTasks.items()) if utils.busyMsg else ()

        for Name, Task in ProgressTasks:
            Progress = float(Task.get("CurrentProgressPercentage") or 0)
            utils.update_ProgressBar(f"{self.RefreshTaskId}_{Name}", Progress,
                utils.Translate(33199), f"{utils.Translate(33411)}: {Name}")

    def get_userdata_updates(self, Items, RelatedMovies=None):
        SkipIds = {ItemId for ItemId in utils.ItemSkipUpdate if not ItemId.startswith("KODI")}
        RelatedItems = set()
        SeriesKeys = set()
        Updates = []
        Favorites = {Item['ItemId']: Item['IsFavorite'] for Item in Items
                     if Item.get('IsFavorite') is not None and utils.SyncFavorites}

        if SkipIds or Favorites:
            ServerId = self.ServerData['ServerId']
            EmbyDB = dbio.DBOpenRO(ServerId, "UserDataChanged")
            try:
                if Favorites:
                    ChangedMovies, RelatedIds = EmbyDB.movie_favorite_changes(Favorites)
                    if RelatedMovies is not None:
                        RelatedMovies.extend(RelatedIds)
                    # Keep the favorite confirmation even when local playback data takes precedence.
                    for ItemId in SkipIds.intersection(ChangedMovies):
                        Updates.append((ItemId, "Movie", None, None, Favorites[ItemId], None, None, None, None))

                for SkipId in SkipIds:
                    SeriesKey = (EmbyDB.get_embypresentationkey_by_id_embytype(SkipId, ("Episode",)) or "").partition("_")[0]
                    if SeriesKey:
                        SeriesKeys.add(SeriesKey)
                    else:
                        AlbumId = EmbyDB.get_albumid_by_id(SkipId)
                        if AlbumId:
                            RelatedItems.add(AlbumId)
                            RelatedItems.update(EmbyDB.get_id_by_albumid(AlbumId))

                if SeriesKeys:
                    for Item in Items:
                        Key = (EmbyDB.get_embypresentationkey_by_id_embytype(Item['ItemId'], ("Season", "Series")) or "").partition("_")[0]
                        if Key in SeriesKeys:
                            RelatedItems.add(Item['ItemId'])
            finally:
                dbio.DBCloseRO(ServerId, "UserDataChanged")

        for Item in Items:
            ItemId = Item['ItemId']
            if ItemId in SkipIds:
                try:
                    utils.ItemSkipUpdate.remove(ItemId)
                except ValueError:
                    pass
            elif ItemId not in RelatedItems:
                Updates.append((ItemId, None, Item.get("PlaybackPositionTicks"), Item.get("PlayCount"),
                    Item.get("IsFavorite"), Item.get("Played"), Item.get("LastPlayedDate"),
                    Item.get("PlayedPercentage"), Item.get("UnplayedItemCount"), Item.get("RunTimeTicks")))
        return Updates

    def sync_movie_favorites(self, Ids):
        # Emby may share user data across libraries but notify only one item.
        # Check the actual flags on this server without copying any playstate.
        Updates = []
        for Offset in range(0, len(Ids), 100):
            Params = {"Ids": ",".join(Ids[Offset:Offset + 100]), "Fields": "UserData",
                      "EnableImages": False, "EnableTotalRecordCount": False}
            Result = self.API.request_items(f"Users/{self.ServerData['UserId']}/Items", Params, None)
            for Item in Result.get("Items", ()):
                Favorite = Item.get("UserData", {}).get("IsFavorite")
                if Favorite is not None:
                    cache.update_userdata_Emby(Item["Id"], self.ServerData["ServerId"], None, None, Favorite, None, None, None)
                    Updates.append((Item["Id"], "Movie", None, None, Favorite, None, None, None, None))
        self.library.userdata(Updates, True)

    def EmbyServerSyncCheck(self):

        while True:
            while True:
                if self.EmbyServerSyncCheckIdleEvent.wait(timeout=0.1) or not self.WebsocketRunning[0] or utils.SystemShutdown:
                    break

            with utils.SafeLock(self.ProgressCondition):
                if self.EmbyServerSyncCheckIdleEvent.is_set():
                    utils.update_SyncPause(self.library.ServerBusyId, True)
                    QuietUntil = 0
                    while self.WebsocketRunning[0] and not utils.SystemShutdown:
                        if self.RefreshProgressRunning:
                            self.RefreshProgressRunning = False
                            QuietUntil = monotonic() + 4
                        Wait = 1 if self.Tasks else QuietUntil - monotonic()
                        if Wait <= 0:
                            break
                        self.ProgressCondition.wait(timeout=Wait)
                    self.close_EmbyServerBusy()

            if self.WebsocketRunning[0] and not utils.SystemShutdown:
                utils.unset_SyncLock()


            if not self.WebsocketRunning[0] or utils.SystemShutdown:
                return

    def close_EmbyServerBusy(self):
        with utils.SafeLock(self.ProgressCondition):
            if utils.busyMsg:
                utils.close_ProgressBar(self.RefreshProgressId)
                for TaskName in self.Tasks:
                    utils.close_ProgressBar(f"{self.RefreshTaskId}_{TaskName}")

            self.Tasks.clear()
            self.RefreshProgressRunning = False
            self.RefreshProgressInit = False
            self.EmbyServerSyncCheckIdleEvent.clear()
            utils.update_SyncPause(self.library.ServerBusyId, False)
            self.ProgressCondition.notify_all()


    def LibraryChanged(self):

        while True:
            IncomingData = self.LibraryChangedQueue.get()

            if IncomingData == "QUIT":
                break

            Event, Items = IncomingData
            if Event in ("reconnect", "views"):
                if self.WebsocketRunning[0] and not utils.SystemShutdown:
                    try:
                        self.library.Views.refresh_views()
                    except Exception as Error:
                        xbmc.log(f"EMBY.hooks.websocket: View refresh failed: {type(Error).__name__}", xbmc.LOGERROR)
                if Event == "reconnect" and self.WebsocketRunning[0] and not utils.SystemShutdown:
                    try:
                        self.library.KodiStartSync(False)
                    except Exception as Error:
                        xbmc.log(f"EMBY.hooks.websocket: Reconnect sync failed: {type(Error).__name__}", xbmc.LOGERROR)
                continue

            for Attempt in range(2):
                try:
                    if Event == "remove":
                        self.library.removed(Items, True, False)
                    elif Event == "update":
                        self.library.updated(Items, True, False)
                    elif Event == "userdata":
                        self.library.userdata(Items, True, False)
                    elif Event == "movie_favorites":
                        self.sync_movie_favorites(Items)
                    break
                except sqlite3.OperationalError as Error:
                    if Attempt == 0 and not utils.sleep(1):
                        continue
                    xbmc.log(f"EMBY.hooks.websocket: Could not queue {Event}: {Error}", xbmc.LOGERROR)
                except Exception as Error:
                    if utils.SystemShutdown:
                        return
                    xbmc.log(f"EMBY.hooks.websocket: Could not queue {Event}: {Error}", xbmc.LOGERROR)
                    break
            else:
                continue

            if Event == "userdata":
                self.library.worker_userdata(True)
            elif Event != "movie_favorites" and not self.EmbyServerSyncCheckIdleEvent.is_set():
                utils.unset_SyncLock()
