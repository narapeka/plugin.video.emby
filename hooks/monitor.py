import json
import threading
from time import monotonic
import xbmcvfs
import xbmc
import xbmcgui
from helper import pluginmenu, utils, xmls, player, queue, cache, artworkcache
from database import dbio
from emby import emby
from . import webservice, favorites

FullShutdown = False
utils.FavoriteQueue = queue.Queue()
syncEmbyLock = threading.Lock()
SettingsChangedEvent = threading.Event()
SystemEventsQueue = queue.Queue()
SystemScansQueue = queue.Queue()
SleepToken = None
RecoveryLock = threading.Lock()

class monitor(xbmc.Monitor):
    def onNotification(self, _sender, method, data):
        # Only decode the playback dictionaries consumed by the handlers below.
        if method in {
            "Player.OnPlay", "Player.OnStop", "Player.OnSeek", "Player.OnAVChange",
            "Player.OnAVStart", "Player.OnPause", "Player.OnResume",
            "Player.OnPropertyChanged", "Player.OnSpeedChanged",
            "Playlist.OnAdd", "Playlist.OnRemove", "Playlist.OnClear",
        }:
            try:
                Event = json.loads(data) if data else {}
            except (TypeError, ValueError):
                Event = {}

            if (Event.get('player', {}).get('playerid') == 2
                    or Event.get('playlistid') == 2
                    or Event.get('item', {}).get('type') == 'picture'):
                return

        if method == "Player.OnPlay":
            player.PlayerEventsQueue.put((("play", data),))
        elif method == "Player.OnStop":
            Item = Event.get('item', {})
            if Item.get('type') == 'episode' and Item.get('id'):
                webservice.release_cancelled_episode(Item['id'])
            player.PlayerEventsQueue.put((("stop", data),))
        elif method == 'Player.OnSeek':
            player.PlayerEventsQueue.put((("seek", data),))
        elif method == "Player.OnAVChange":
            player.PlayerEventsQueue.put((("avchange", data),))
        elif method == "Player.OnAVStart":
            player.PlayerEventsQueue.put((("avstart", data),))
        elif method == "Player.OnPause":
            player.PlayerEventsQueue.put((("pause",),))
        elif method == "Player.OnResume":
            player.PlayerEventsQueue.put((("resume",),))
        elif method == "Player.OnPropertyChanged":
            player.PlayerEventsQueue.put((("propertychanged", data),))
        elif method == "Player.OnSpeedChanged":
            player.PlayerEventsQueue.put((("speedchanged", data),))
        elif method == 'Application.OnVolumeChanged':
            player.PlayerEventsQueue.put((("volume", data),))
        elif method == "Playlist.OnAdd":
            player.PlayerEventsQueue.put((("add", data),))
        elif method == "Playlist.OnRemove":
            player.PlayerEventsQueue.put((("remove", data),))
        elif method == "Playlist.OnClear":
            player.PlayerEventsQueue.put((("clear", data),))
        else:
            SystemEventsQueue.put(((method, data),))

    def onScanStarted(self, library):
        SystemScansQueue.put((("scanstart", library),))

    def onScanFinished(self, library):
        SystemScansQueue.put((("scanstop", library),))

    def onCleanStarted(self, library):
        SystemScansQueue.put((("cleanstart", library),))

    def onCleanFinished(self, library):
        SystemScansQueue.put((("cleanfinsihed", library),))

    def onSettingsChanged(self):
        SystemEventsQueue.put((("settingschanged",),))

def SystemScans():

    while True:
        SystemScan = SystemScansQueue.get()

        if SystemScan == "QUIT":
            return

        if SystemScan[0] in ('scanstart', 'cleanstart'):
            utils.update_SyncPause('kodi_rw', True)
            utils.set_SyncLock()
        elif SystemScan[0] in ('scanstop', 'cleanfinsihed'):
            utils.WidgetRefresh[SystemScan[1]] = False

            if not utils.WidgetRefresh['music'] and not utils.WidgetRefresh['video']:
                utils.update_SyncPause('kodi_rw', False)
                utils.unset_SyncLock()

def SystemEvents():
    global SleepToken
    LastResume = None

    while True:
        SystemEvent = SystemEventsQueue.get()

        if SystemEvent == "QUIT":
            return

        if SystemEvent[0] in ('System.OnWake', 'resume_if_asleep'):
            if utils.SystemShutdown:
                continue
            if SystemEvent[0] == 'resume_if_asleep' and SystemEvent[1] is not SleepToken:
                continue
            # A native wake can arrive just after the fallback for the same sleep.
            if SleepToken is None and LastResume is not None and monotonic() - LastResume < 30:
                continue
            LastResume = monotonic()
            SleepToken = None
            utils.update_SyncPause('kodi_sleep', False)
            xbmc.log(f"EMBY.hooks.monitor: Resuming ({SystemEvent[0]})", xbmc.LOGINFO)
            try:
                webservice.start()
            except Exception as Error:
                xbmc.log(f"EMBY.hooks.monitor: Cannot restart web service: {type(Error).__name__}", xbmc.LOGERROR)
            for EmbyServer in list(utils.EmbyServers.values()):
                try:
                    EmbyServer.resume()
                except Exception as Error:
                    xbmc.log(f"EMBY.hooks.monitor: Cannot resume server: {type(Error).__name__}", xbmc.LOGERROR)
        elif SystemEvent[0] == 'System.OnSleep':
            if SleepToken is not None or utils.SystemShutdown:
                continue
            utils.update_SyncPause('kodi_sleep', True)
            xbmc.log("EMBY.hooks.monitor: Suspending server connections", xbmc.LOGINFO)
            try:
                wait_PlayerEventsQueue()
            except Exception as Error:
                xbmc.log(f"EMBY.hooks.monitor: Cannot finish playback: {type(Error).__name__}", xbmc.LOGWARNING)
            finally:
                EmbyServer_DisconnectAll()
                SleepToken = object()
        elif SystemEvent[0] == 'System.OnQuit':
            ShutDown()
        elif SystemEvent[0] == 'Other.managelibsselection':
            utils.start_thread(pluginmenu.select_managelibs, ())
        elif SystemEvent[0] == 'Other.settings':
            utils.start_thread(opensettings, ())
        elif SystemEvent[0] == 'Other.manageserver':
            utils.start_thread(pluginmenu.manage_servers, (ServerConnect,))
        elif SystemEvent[0] == 'Other.clearimagecache':
            utils.start_thread(pluginmenu.clear_image_cache, ())
        elif SystemEvent[0] == 'Other.nodesreset':
            utils.start_thread(utils.nodesreset, ())
        elif SystemEvent[0] == 'Other.databasevacuummanual':
            utils.start_thread(dbio.DBVacuum, ())
        elif SystemEvent[0] == 'Other.factoryreset':
            utils.start_thread(pluginmenu.factoryreset, ())
        elif SystemEvent[0] == 'VideoLibrary.OnUpdate':  # Buffer updated items -> not overloading threads
            player.ItemsUpdateQueue.put(SystemEvent[1])
        elif SystemEvent[0] == 'settingschanged':
            SettingsChangedEvent.set()

def opensettings():
    utils.close_dialog("all")
    xbmc.executebuiltin('Addon.OpenSettings(plugin.service.emby-next-gen)')

# Remove Items

def poll_Events(XbmcMonitor):
    IsScanningMusicOld = False
    IsScanningVideoOld = False
    ObservedSleep = None
    Remaining = 0
    NextCheck = 0

    while not utils.SystemShutdown:
        Interval = 0.2 if (IsScanningVideoOld or IsScanningMusicOld) else 0.5
        if XbmcMonitor.waitForAbort(Interval):
            return
        # Count time spent polling only after an actual OnSleep. A suspended
        # process cannot poll. No wall clock, screen state or wake timer needed.
        if SleepToken is not ObservedSleep:
            ObservedSleep = SleepToken
            Remaining = 30
        if ObservedSleep is not None and Remaining > 0:
            Remaining -= Interval
            if Remaining <= 0:
                SystemEventsQueue.put((("resume_if_asleep", ObservedSleep),))

        # Get scan status
        IsScanningMusic = xbmc.getCondVisibility('Library.IsScanningMusic')
        IsScanningVideo = xbmc.getCondVisibility('Library.IsScanningVideo')

        if IsScanningMusic != IsScanningMusicOld:
            IsScanningMusicOld = IsScanningMusic
            if IsScanningMusic:
                XbmcMonitor.onScanStarted("music")
            else:
                XbmcMonitor.onScanFinished("music")

        if IsScanningVideo != IsScanningVideoOld:
            IsScanningVideoOld = IsScanningVideo

            if IsScanningVideo:
                XbmcMonitor.onScanStarted("video")
            else:
                XbmcMonitor.onScanFinished("video")

        if monotonic() >= NextCheck and not utils.SystemShutdown and not utils.SyncPause.get('kodi_sleep'):
            NextCheck = monotonic() + 2
            for Server in list(utils.EmbyServers.values()):
                try:
                    Server.check_recovery(RecoveryLock, IsScanningVideo or IsScanningMusic or player.EmbyPlaying or player.PlayerBusyDelay)
                except Exception as Error:
                    xbmc.log(f"EMBY.hooks.monitor: Recovery check failed: {type(Error).__name__}", xbmc.LOGWARNING)

# Mark as watched/unwatched updates
def VideoLibrary_OnUpdate():
    # {"id":8418,"type":"episode"} and not played before, is reset progress
    # {"item":{"id":8418,"type":"episode"},"playcount":0} is mark as unwatched
    # {"item":{"id":8418,"type":"episode"},"playcount":1} is mark as watched
    # (video) playback stop send {"item":{"id":8418,"type":"episode"}}, skip it as Emby session progress keeps track
    # (video) playback end sends {"item":{"id":8418,"type":"episode"}} and {"item":{"id":8428,"type":"episode"},"playcount":1}, skip it as Emby session progress keeps track
    EmbyDBs = {}
    KodiDB = None

    while True:
        if player.ItemsUpdateQueue.isEmpty():
            if KodiDB:
                dbio.DBCloseRO("video", "VideoLibrary_OnUpdate")

            for EmbyDB in EmbyDBs:
                dbio.DBCloseRO(EmbyDB, "VideoLibrary_OnUpdate")

            EmbyDBs = {}
            KodiDB = None

        UpdateItem = player.ItemsUpdateQueue.get()

        if UpdateItem == "QUIT":
            return

        EmbyUpdateItem = {}
        data = json.loads(UpdateItem)

        if "DELETE" in data and data["DELETE"] in player.ItemKodiSkipUpdate:
            player.ItemKodiSkipUpdate.remove(data["DELETE"])
            continue

        if 'item' in data:
            KodiItemId = int(data['item']['id'])
            KodiType = data['item']['type']
        elif 'id' in data:
            KodiItemId = int(data['id'])
            KodiType = data['type']
        else:
            continue

        if [KodiItemId, KodiType] in player.ItemKodiSkipUpdate:
            continue

        EmbyId, ServerId = utils.get_EmbyId_ServerId_by_Fake_KodiId(KodiItemId)

        if EmbyId:
            EmbyServer = utils.EmbyServers[ServerId]
        else: # Update synced item
            for ServerId, EmbyServer in list(utils.EmbyServers.items()):
                if ServerId not in EmbyDBs:
                    EmbyDBs[ServerId] = dbio.DBOpenRO(ServerId, "VideoLibrary_OnUpdate")

                EmbyId = EmbyDBs[ServerId].get_EmbyId_by_KodiId_KodiType(KodiItemId, KodiType)

                if EmbyId:
                    break
            else: # EmbyId not found
                continue

        if 'item' in data and 'playcount' in data:
            if KodiType in ("tvshow", "season"):
                continue

            EmbyUpdateItem = {'PlayCount': data['playcount']}
        else:
            if 'item' not in data: # {"id":8418,"type":"episode"}
                EmbyUpdateItem = {'Progress': 0, 'KodiItemId': KodiItemId, 'KodiType': KodiType}

        if EmbyUpdateItem:
            if 'Progress' in EmbyUpdateItem:
                if 'PlayCount' in EmbyUpdateItem:
                    EmbyServer.API.set_progress(EmbyId, EmbyUpdateItem['Progress'], EmbyUpdateItem['PlayCount'])
                    cache.update_userdata_Kodi(str(EmbyId), ServerId, None, None, None, None, EmbyUpdateItem['PlayCount'])
                else:
                    if not KodiDB:
                        KodiDB = dbio.DBOpenRO("video", "VideoLibrary_OnUpdate")

                    PlayCount = KodiDB.get_playcount(EmbyUpdateItem['KodiItemId'], EmbyUpdateItem['KodiType'])
                    EmbyServer.API.set_progress(EmbyId, EmbyUpdateItem['Progress'], PlayCount)
                    cache.update_userdata_Kodi(str(EmbyId), ServerId, None, None, None, None, PlayCount)
            else:
                EmbyServer.API.set_played(EmbyId, EmbyUpdateItem['PlayCount'])
                cache.update_userdata_Kodi(str(EmbyId), ServerId, None, None, None, None, EmbyUpdateItem['PlayCount'])


def ServerConnect(ServerSettings):
    emby.EmbyServer(ServerSettings).ServerInitConnection()

def EmbyServer_DisconnectAll():
    for EmbyServer in list(utils.EmbyServers.values()):
        try:
            EmbyServer.stop()
        except Exception as Error:
            xbmc.log(f"EMBY.hooks.monitor: Cannot stop server: {type(Error).__name__}", xbmc.LOGERROR)

def settingschanged():
    while True:
        while not SettingsChangedEvent.wait(timeout=0.1):
            if utils.SystemShutdown:
                break

        if utils.SystemShutdown:
            return

        SettingsChangedEvent.clear()
        utils.close_dialog(10146) # addoninformation
        RestartKodi = False
        QuitKodi = False

        curltimeoutsPreviousValue = utils.curltimeouts
        SyncFavoritesPreviousValue = utils.SyncFavorites
        PreviousNodeLimit = utils.maxnodeitems
        PreviousLibraryIndependentProgress = utils.LibraryIndependentProgress
        PreviousPauseRefreshLibrary = utils.PauseRefreshLibrary
        PreviousPauseRefreshChapterImages = utils.PauseRefreshChapterImages
        PreviousPauseTasks = bool(PreviousPauseRefreshLibrary or PreviousPauseRefreshChapterImages)
        utils.InitSettings()

        if PreviousLibraryIndependentProgress != utils.LibraryIndependentProgress:
            utils.close_dialog(10140) # addonsettings
            MessageId = 33918 if utils.LibraryIndependentProgress else 33919
            if utils.Dialog.yesno(heading=utils.addon_name, message=utils.Translate(MessageId),
                                  nolabel=utils.Translate(222), yeslabel=utils.Translate(33920)):
                QuitKodi = True
            else:
                utils.set_settings_bool('LibraryIndependentProgress', PreviousLibraryIndependentProgress)

        # Timeout changed, rebuild advanced settings -> restart Kodi
        if curltimeoutsPreviousValue != utils.curltimeouts:
            if xmls.advanced_settings():
                RestartKodi = True

        if utils.ActiveArtwork4K != utils.Artwork4K:
            if pluginmenu.change_artwork_resolution(RestartKodi or QuitKodi):
                RestartKodi = True

        # Toggle Favorites
        if SyncFavoritesPreviousValue != utils.SyncFavorites:
            favorites.set_Favorites(utils.SyncFavorites)

        if PreviousNodeLimit != utils.maxnodeitems:
            for Server in list(utils.EmbyServers.values()):
                Server.Views.update_nodes()

        CurrentPauseTasks = bool(utils.PauseRefreshLibrary or utils.PauseRefreshChapterImages)
        PauseTaskDisabled = (
            (PreviousPauseRefreshLibrary and not utils.PauseRefreshLibrary)
            or (PreviousPauseRefreshChapterImages and not utils.PauseRefreshChapterImages)
        )
        if PreviousPauseTasks != CurrentPauseTasks or PauseTaskDisabled:
            for Server in list(utils.EmbyServers.values()):
                if PreviousPauseTasks != CurrentPauseTasks and Server.Online and Server.http.WebSocket.Running:
                    Server.http.WebSocket.sync_scheduled_tasks(CurrentPauseTasks)
                if PauseTaskDisabled and hasattr(Server, "Websocket"):
                    Server.Websocket.clear_disabled_scheduled_tasks()

        if QuitKodi:
            xbmc.executebuiltin('Quit')
            return

        # Apply other settings saved in the same dialog before restarting.
        if RestartKodi:
            utils.clear_SyncPause()
            webservice.close()
            EmbyServer_DisconnectAll()
            utils.restart_kodi()
            return

def ServersConnect():

    if utils.startupDelay:
        if utils.sleep(utils.startupDelay):
            utils.clear_SyncPause()
            return

    _, Filenames = xbmcvfs.listdir(utils.FolderAddonUserdata)
    ServersSettings = []

    for Filename in Filenames:
        if Filename.startswith('server'):
            ServersSettings.append(f"{utils.FolderAddonUserdata}{Filename}")

    if not utils.WizardCompleted:  # First run
        utils.set_settings_bool('WizardCompleted', True)
        ServerConnect(None)
    else:
        for ServerSettings in ServersSettings:
            if utils.SystemShutdown:
                return
            ServerConnect(ServerSettings)


def get_digits(Text):
    Temp = ''.join(i for i in Text if i.isdigit())

    if Temp:
        return int(Temp)

    return 0

def _has_default_library_nodes(SourceFolder, DestFolder):
    SrcDirs, SrcFiles = xbmcvfs.listdir(SourceFolder)
    DstDirs, DstFiles = xbmcvfs.listdir(DestFolder)
    return set(SrcDirs).issubset(DstDirs) and set(SrcFiles).issubset(DstFiles)

def setup():
    # copy default nodes (skip full tree scan on warm startups once default top-level entries match Kodi's system tree)
    if (utils.MinimumSetup != utils.MinimumVersion
            or not _has_default_library_nodes("special://xbmc/system/library/video/", "special://profile/library/video/")
            or not _has_default_library_nodes("special://xbmc/system/library/music/", "special://profile/library/music/")):
        utils.mkDir("special://profile/library/")
        utils.mkDir("special://profile/library/video/")
        utils.mkDir("special://profile/library/music/")
        utils.copytree("special://xbmc/system/library/video/", "special://profile/library/video/", (), True, False)
        utils.copytree("special://xbmc/system/library/music/", "special://profile/library/music/", (), True, False)

    if utils.MinimumSetup == "OPENLIBRARY":
        utils.set_settings('MinimumSetup', utils.MinimumVersion)
        return "OPENLIBRARY"

    if utils.MinimumSetup == utils.MinimumVersion:
        return True

    xbmc.executebuiltin('ReplaceWindow(10000)')

    # Clean installation
    if not utils.MinimumSetup:
        utils.update_mode_settings()
        utils.set_settings('MinimumSetup', utils.MinimumVersion)
        xmls.sources() # verify sources.xml

        if xmls.advanced_settings(): # verify advancedsettings.xml
            utils.Dialog.ok(heading=utils.addon_name, message=utils.Translate(33921))
            return False

        return True

    if utils.sleep(10): # Give Kodi time to load skin
        return "stop"

    pluginmenu.factoryreset(utils.Translate(33222))
    return "stop"

def wait_PlayerEventsQueue():
    # Dequeuing "stop" precedes session_stop(). Wait until PlayerCommands
    # has queued the HTTP report before the HTTP worker receives QUIT.
    Commands = ()
    if player.EmbyPlaying and player.PlayingItem["EmbyServer"]:
        Commands = (("stop", '{"end":"quit"}'),)
    elif player.PlayerEventsQueue.isEmpty() and not player.PlayerLock.locked():
        return
    Done = threading.Event()
    player.PlayerEventsQueue.put(Commands + (("barrier", Done),))
    if not Done.wait(3):
        xbmc.log("EMBY.hooks.monitor: Timed out waiting for playback stop", xbmc.LOGWARNING)


def StartUp():
    global FullShutdown
    xbmc.log("EMBY.hooks.monitor: Starting Emby Next Gen", xbmc.LOGINFO)
    utils.start_thread(SystemEvents, ())
    utils.start_thread(SystemScans, ())
    # Only interactive setup needs Home. A returning user may already be browsing
    # the library by the time Python finishes importing the service.
    if utils.MinimumSetup != utils.MinimumVersion or not utils.WizardCompleted:
        for _ in range(1200):
            if xbmc.getCondVisibility('Window.IsActive(10000)'):
                break
            if utils.sleep(0.1):
                ShutDown()
                return
    Ret = setup()

    if Ret == "stop":
        webservice.close()
        xbmc.log("EMBY.hooks.monitor: Startup stopped for database compatibility", xbmc.LOGINFO)
    elif not Ret:  # db reset required
        webservice.close()
        utils.restart_kodi()
    else:  # Regular start
        FullShutdown = True
        pluginmenu.clear_pending_image_cache()
        utils.start_thread(utils.RunSyncJobsAsync, ())
        utils.start_thread(VideoLibrary_OnUpdate, ())
        utils.start_thread(favorites.monitor_Favorites, ())
        utils.start_thread(favorites.emby_change_Favorite, ())
        utils.start_thread(settingschanged, ())
        utils.start_thread(artworkcache.delete_artworkcache_watchdog, ())
        XbmcMonitor = monitor()  # Init Monitor
        utils.start_thread(poll_Events, (XbmcMonitor,))

        if Ret == "OPENLIBRARY":
            ServersConnect()
            utils.ActivateWindow("home", "", True)

            for EmbyServer in list(utils.EmbyServers.values()):

                with utils.SafeLock(utils.EmbyServerOnlineCondition):
                    while not EmbyServer.Online:
                        Wait = 30

                        while Wait > 0:
                            if utils.EmbyServerOnlineCondition.wait(timeout=0.1):
                                break

                            Wait -= 1

                        if utils.SystemShutdown:
                            break
                    else:
                        EmbyServer.library.select_libraries("AddLibrarySelection")

        else:
            utils.start_thread(ServersConnect, ())

        utils.NextGenOnline.set()
        utils.start_thread(init_widget_refresh, ())

        while not XbmcMonitor.waitForAbort(0.1):
            pass

    ShutDown()

def init_widget_refresh():
    VideoBefore = utils.WidgetRefreshCount['video']
    MusicBefore = utils.WidgetRefreshCount['music']
    if utils.sleep(1):
        return

    # Wait briefly for active startup sync to finish before triggering Kodi's UpdateLibrary scan.
    Servers = []
    for Attempt in range(100):
        Servers = list(utils.EmbyServers.values())
        Busy = any(
            utils.SyncPause.get(Server.library.ServerStartingId)
            or utils.SyncPause.get(Server.library.ServerDatabaseInitId)
            or utils.SyncPause.get(Server.library.ServerStartSyncId)
            or Server.library.LockKodiStartSync.locked()
            for Server in Servers
        )
        Connecting = Attempt < 20 and any(not Server.Online for Server in Servers)
        if not Busy and not Connecting:
            break
        if utils.sleep(0.1):
            return

    if utils.WidgetRefreshCount['video'] == VideoBefore:
        utils.refresh_widgets(True)
    HasMusic = not Servers or any(
        "music" in (Row[3] or "").split(",")
        for Server in Servers
        for Row in Server.library.LibrarySynced
    )
    if HasMusic and utils.WidgetRefreshCount['music'] == MusicBefore:
        utils.refresh_widgets(False)

def ShutDown():
    global FullShutdown
    xbmcgui.Window(10000).clearProperty(webservice.ApiVersionProperty)

    if FullShutdown:
        # Shutdown
        FullShutdown = False
        utils.SystemShutdown = True
        utils.FavoriteQueue.put("QUIT")
        player.ItemsUpdateQueue.put("QUIT")
        wait_PlayerEventsQueue()
        EmbyServer_DisconnectAll()

        webservice.close()
        xbmc.log("EMBY.hooks.monitor: Emby Next Gen stopped", xbmc.LOGINFO)

    player.PlayerEventsQueue.put("QUIT")
    utils.SystemShutdown = True
    utils.unset_SyncLock()
    utils.NextGenOnline.set()
    SettingsChangedEvent.set()
    SystemEventsQueue.put("QUIT")
    SystemScansQueue.put("QUIT")
