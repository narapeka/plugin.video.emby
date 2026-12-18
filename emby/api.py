import sqlite3
import threading
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack
from time import monotonic
from helper import utils, queue, cache, copy, paging
from database import dbio
from . import httpcache, metadata

EmbyFields = {
    "musicartist": ["Genres", "SortName", "ProductionYear", "DateCreated", "ProviderIds", "Overview", "Path", "PresentationUniqueKey", "UserDataPlayCount", "UserDataLastPlayedDate"],
    "musicalbum": ["Genres", "SortName", "ProductionYear", "DateCreated", "ProviderIds", "Overview", "Path", "Studios", "PremiereDate", "UserDataPlayCount", "UserDataLastPlayedDate", "CommunityRating"],
    "audio": ["Genres", "SortName", "ProductionYear", "DateCreated", "MediaStreams", "ProviderIds", "Overview", "Path", "PremiereDate", "UserDataPlayCount", "UserDataLastPlayedDate", "CommunityRating", "ParentId", "MediaSources"],
    "movie": ["Path", "Genres", "SortName", "Studios", "Writer", "Taglines", "Video3DFormat", "OfficialRating", "PremiereDate", "ProductionYear", "DateCreated", "People", "Overview", "CommunityRating", "ShortOverview", "ProductionLocations", "ProviderIds", "ParentId", "MediaSources", "PresentationUniqueKey", "OriginalTitle", "AlternateMediaSources", "PartCount", "Chapters", "Tags", "UserDataPlayCount", "UserDataLastPlayedDate"],
    "boxset": ["Overview", "SortName", "DateCreated", "UserDataPlayCount", "UserDataLastPlayedDate"],
    "series": ["Path", "Genres", "SortName", "Studios", "Writer", "Taglines", "OfficialRating", "PremiereDate", "ProductionYear", "DateCreated", "People", "Overview", "CommunityRating", "ShortOverview", "ProductionLocations", "ProviderIds", "ParentId", "Status", "PresentationUniqueKey", "OriginalTitle", "Tags", "UserDataPlayCount", "UserDataLastPlayedDate"],
    "season": ["PresentationUniqueKey", "SortName", "Tags", "DateCreated", "UserDataPlayCount", "UserDataLastPlayedDate", "Overview"],
    "episode": ["SpecialEpisodeNumbers", "ParentId", "Path", "Genres", "SortName", "Studios", "Writer", "Taglines", "Video3DFormat", "OfficialRating", "PremiereDate", "ProductionYear", "DateCreated", "People", "Overview", "CommunityRating", "ShortOverview", "Tags", "ProviderIds", "MediaSources", "PresentationUniqueKey", "OriginalTitle", "AlternateMediaSources", "PartCount", "Chapters", "UserDataPlayCount", "UserDataLastPlayedDate"],
    "musicvideo": ["Path", "Genres", "SortName", "Studios", "Writer", "Taglines", "Video3DFormat", "OfficialRating", "PremiereDate", "ProductionYear", "DateCreated", "People", "Overview", "CommunityRating", "ShortOverview", "Tags", "ProviderIds", "ParentId", "MediaSources", "PresentationUniqueKey", "OriginalTitle", "AlternateMediaSources", "PartCount", "Chapters", "UserDataPlayCount", "UserDataLastPlayedDate"],
    "video": ["Path", "Genres", "SortName", "Studios", "Writer", "Taglines", "Video3DFormat", "OfficialRating", "PremiereDate", "ProductionYear", "DateCreated", "People", "Overview", "CommunityRating", "ShortOverview", "ProductionLocations", "ProviderIds", "ParentId", "MediaSources", "PresentationUniqueKey", "OriginalTitle", "AlternateMediaSources", "Chapters", "Tags", "UserDataPlayCount", "UserDataLastPlayedDate"],
    "folder": ["Path",],
    "playlist": ["SortName", "Overview", "Path"],
    "genre": [],
    "musicgenre": [],
    "person": [],
    "tag": [],
    "collectionfolder": [],
    "studio": [],
    "all": ["Path", "Genres", "SortName", "Studios", "Writer", "Taglines", "Video3DFormat", "OfficialRating", "PremiereDate", "ProductionYear", "DateCreated", "People", "Overview", "CommunityRating", "ShortOverview", "ProductionLocations", "ProviderIds", "ParentId", "MediaSources", "PresentationUniqueKey", "OriginalTitle", "AlternateMediaSources", "Chapters", "Tags", "UserDataPlayCount", "UserDataLastPlayedDate"]
}


class ItemQueryError(RuntimeError):
    """A sync query failed; its pending work must be retained."""


class _ChangeItems:
    """Keep only startup sync inputs, not complete response objects."""
    def __init__(self, MediaType, Abort):
        self.MediaTypes = frozenset(Type.lower() for Type in MediaType.split(","))
        self.Abort = Abort
        self.Items = []

    def put(self, Data):
        if utils.SystemShutdown or self.Abort.is_set():
            raise InterruptedError("Change discovery cancelled")

        if Data == "QUIT":
            return

        for Item in Data:
            if Item['Type'].lower() in self.MediaTypes:
                Change = {'Id': Item['Id'], 'Type': Item['Type']}

                if Item['Type'] in utils.FavoriteTypes:
                    Change['UserData'] = Item.get('UserData') or {}

                    if Item.get('RunTimeTicks'):
                        Change['RunTimeTicks'] = Item['RunTimeTicks']

                self.Items.append(Change)

class API:
    # PositionTracker normally reports every 20 seconds. A missing stop must
    # not leave the item protected indefinitely.
    PlaybackTimeout = 60
    StopEchoTimeout = 5

    def __init__(self, ServerData, ViewItems, LibrarySyncedNames, LibrarySyncedContent, LibrarySyncedKodiDBs, EmbySession, http):
        self.ServerData = ServerData
        self.ViewItems = ViewItems
        self.LibrarySyncedNames = LibrarySyncedNames
        self.LibrarySyncedContent = LibrarySyncedContent
        self.LibrarySyncedKodiDBs = LibrarySyncedKodiDBs
        self.EmbySession = EmbySession
        self.http = http
        self.ProcessProgress = {}
        self.ProcessProgressCondition = threading.Condition(threading.Lock())
        self.PlaybackLock = threading.Lock()
        self.ActivePlayback = None
        self.PlaybackUntil = 0
        self.RecentStops = {}

    def update_Progress(self, WorkerName, Value):
        with utils.SafeLock(self.ProcessProgressCondition):
            self.ProcessProgress[WorkerName] = Value
            self.ProcessProgressCondition.notify_all()

    def advance_Progress(self, WorkerName, Value):
        with utils.SafeLock(self.ProcessProgressCondition):
            Current = self.ProcessProgress.get(WorkerName)
            if Current is not None and Current != -1 and Value > Current:
                self.ProcessProgress[WorkerName] = Value
                self.ProcessProgressCondition.notify_all()


    def get_Items_Ids(self, Ids, MediaTypes, Dynamic, Basic, ProcessProgressId, LibraryId, Extra, BusyFunction, UserData, Strict=False):
        if utils.SystemShutdown:
            if Strict:
                raise ItemQueryError("Item query cancelled")
            return
        RequestedIds = Ids.copy()
        Found = {}
        # Merge cached and fetched items in request order, including repeated IDs.
        if Dynamic:
            for Id in dict.fromkeys(Ids):
                ItemCache = cache.get_ItemByEmbyId(Id, self.ServerData['ServerId'])
                if ItemCache:
                    Found[Id] = ItemCache
            Ids = list(dict.fromkeys(Id for Id in Ids if Id not in Found))

        ItemsQueue = queue.Queue()

        for MediaType in MediaTypes:
            if not Ids: # Ids are removed in async_get_Items_Ids thread
                break

            PendingIds = Counter(Ids) if Strict else None
            utils.start_thread(self.produce_Items_Ids, (ItemsQueue, Ids.copy(), Dynamic, Basic, ProcessProgressId, LibraryId, MediaType, Extra, BusyFunction, UserData, Strict))

            while True:
                Items = ItemsQueue.getall(lambda: utils.SystemShutdown)

                if utils.SystemShutdown:
                    if Strict:
                        raise ItemQueryError("Item query cancelled")
                    return

                if not Items:
                    break

                Finished = False
                for Item in Items:
                    if isinstance(Item, ItemQueryError):
                        raise Item
                    if Item == "QUIT":
                        Finished = True
                        break
                    if Strict and PendingIds[Item['Id']]:
                        PendingIds[Item['Id']] -= 1
                    if Dynamic:
                        Found[Item['Id']] = Item
                    else:
                        yield Item
                if Finished:
                    break
            if Strict:
                Remaining = []
                for Id in Ids:
                    if PendingIds[Id]:
                        Remaining.append(Id)
                        PendingIds[Id] -= 1
                Ids[:] = Remaining
            elif Dynamic:
                Ids = [Id for Id in Ids if Id not in Found]

        if Dynamic:
            for Id in RequestedIds:
                if Id in Found:
                    yield Found[Id]

    def produce_Items_Ids(self, ItemsQueue, *Args):
        try:
            self.async_get_Items_Ids(ItemsQueue, *Args)
        except Exception as Error:
            # Deliver failure to the consumer instead of leaving it waiting on a dead producer.
            ItemsQueue.put(ItemQueryError(str(Error)))

    def request_items(self, Request, Params, BusyFunction, Strict=False, ConnectionId=""):
        Status, _, Payload = self.http.request("GET", Request, Params, {}, False, "", BusyFunction, ConnectionId)
        if Strict:
            if Status == 204:
                return {"Items": []}
            if Status != 200 or not isinstance(Payload, dict) or not isinstance(Payload.get("Items"), list):
                raise ItemQueryError(f"Item query failed: {Status}")
            if any(not isinstance(Item, dict) or not isinstance(Item.get('Id'), str) or not Item['Id'] or not isinstance(Item.get('Type'), str) or not Item['Type'] for Item in Payload['Items']):
                raise ItemQueryError("Invalid item query response")
        return Payload

    def async_get_Items_Ids(self, ItemsQueue, Ids, Dynamic, Basic, ProcessProgressId, LibraryId, MediaType, Extra, BusyFunction, UserData, Strict=False):
        CounterFound = 0
        ItemsSorted = {}
        IdsBackup = Ids.copy()
        RequestedIds = set(Ids)
        LibrarySyncedIds = ()

        if MediaType == "All":
            Params = {'EnableTotalRecordCount': False, 'Recursive': True, 'Fields': self.get_Fields(MediaType, Basic, Dynamic, UserData)} # Workaround: Emby server doesn not respect IncludeItemTypes=Video when it's a "special"
        else:
            Params = {'EnableTotalRecordCount': False, 'Recursive': True, 'Fields': self.get_Fields(MediaType, Basic, Dynamic, UserData), 'IncludeItemTypes': MediaType}

        SubContent = bool(MediaType in ("BoxSet", "MusicArtist", "MusicAlbum", "Genre", "MusicGenre", "Tag", "Person", "Studio", "Playlist"))

        if UserData:
            Request = f"Users/{self.ServerData['UserId']}/Items"
        else:
            Request = "Items"

        if Extra:
            Params.update(Extra)

        if 'SortBy' not in Params:
            Params['SortBy'] = "None"

        for _ in range(2):
            Payload = {}
            Params['Ids'] = ",".join(Ids)

            # Query content
            if not Dynamic:
                if LibraryId == "OneShot": # Items may exist
                    Payload = self.request_items(Request, Params, BusyFunction, Strict)

                    if 'Items' in Payload and Payload['Items']:
                        ItemsQueue.put(Payload['Items'])
                        CounterFound += len(Payload['Items'])

                    Ids = []
                elif LibraryId == "SingleId": # Items must exists
                    Payload = self.request_items(Request, Params, BusyFunction, Strict)

                    if 'Items' in Payload and Payload['Items']:
                        ReceivedIds = Counter(Item['Id'] for Item in Payload['Items'])
                        Remaining = []
                        for ItemId in Ids:
                            if ReceivedIds[ItemId]:
                                ReceivedIds[ItemId] -= 1
                            else:
                                Remaining.append(ItemId)
                        Ids[:] = Remaining
                        ItemsQueue.put(Payload['Items'])
                        CounterFound += len(Payload['Items'])
                elif LibraryId and LibraryId.lower() != "unknown": # Kodi start updates, Items must exists
                    Payload = self.request_items(Request, Params, BusyFunction, Strict)

                    if 'Items' in Payload:
                        ReceivedIds = {}

                        try:
                            for Item in Payload['Items']:
                                Item['LibraryId'] = LibraryId
                                ItemId = Item['Id']

                                # Request IDs are strings; other JSON types never match them.
                                if isinstance(ItemId, str):
                                    ReceivedIds[ItemId] = ReceivedIds.get(ItemId, 0) + 1

                                CounterFound += 1
                            if Payload['Items']:
                                ItemsQueue.put(Payload['Items'])
                        finally:
                            if ReceivedIds:
                                RemainingIds = []

                                for ItemId in Ids:
                                    if ReceivedIds.get(ItemId, 0):
                                        ReceivedIds[ItemId] -= 1
                                    else:
                                        RemainingIds.append(ItemId)

                                # Only this API thread owns the copy; retain its order and identity.
                                Ids[:] = RemainingIds
                                del RemainingIds

                            del ReceivedIds
                else: # realtime updates via websocket
                    MatchedIds = Counter()
                    if SubContent: # Workaround: Subcontent does not always respect ParentId queries
                        if self.LibrarySyncedContent and not any(MediaType in Types for Types in self.LibrarySyncedContent.values()):
                            break

                        if not LibrarySyncedIds:
                            embydb = dbio.DBOpenRO(self.ServerData['ServerId'], "Realtimesync_Subcontent")
                            try:
                                LibrarySyncedIds = embydb.get_LibraryIds_by_EmbyIds(Ids)
                            finally:
                                dbio.DBCloseRO(self.ServerData['ServerId'], "Realtimesync_Subcontent")

                        if not LibrarySyncedIds or not any(
                            MediaType in self.LibrarySyncedContent.get(LibrarySyncedId, ())
                            for LibraryRows in LibrarySyncedIds.values()
                            for LibrarySyncedId, in LibraryRows
                        ):
                            break

                        Payload = self.request_items(Request, Params, BusyFunction, Strict)

                        if 'Items' in Payload:
                            Batch = []
                            for Item in Payload['Items']: # Check if content is an synced content update
                                if Item['Type'] == MediaType:
                                    if Item['Id'] in LibrarySyncedIds:
                                        for LibrarySyncedId, in LibrarySyncedIds[Item['Id']]:
                                            if MediaType in self.LibrarySyncedContent.get(LibrarySyncedId, ()):
                                                MatchedIds[Item['Id']] += 1
                                                Batch.append(dict(Item, LibraryId=LibrarySyncedId))
                                                CounterFound += 1
                            if Batch:
                                ItemsQueue.put(Batch)
                    else:
                        UnmatchedIds = Counter(Ids)
                        Remaining = len(Ids)
                        for LibrarySyncedId in self.LibrarySyncedNames:
                            SyncedTypes = self.LibrarySyncedContent.get(LibrarySyncedId)
                            if SyncedTypes is not None and MediaType not in SyncedTypes:
                                continue

                            if str(LibrarySyncedId) == "999999999":
                                continue

                            Params['ParentId'] = LibrarySyncedId
                            Payload = self.request_items(Request, Params, BusyFunction, Strict)

                            if 'Items' in Payload:
                                Batch = []
                                for Item in Payload['Items']:
                                    if Item['Type'] == MediaType:
                                        Item['LibraryId'] = LibrarySyncedId

                                        ItemId = Item['Id']
                                        if UnmatchedIds[ItemId]:
                                            UnmatchedIds[ItemId] -= 1
                                            MatchedIds[ItemId] += 1
                                            Remaining -= 1

                                        Batch.append(Item)
                                        CounterFound += 1
                                if Batch:
                                    ItemsQueue.put(Batch)

                            if not Remaining or utils.SystemShutdown: # Stop only after every requested ID has been resolved.
                                break

                    if MatchedIds:
                        Unmatched = []
                        for ItemId in Ids:
                            if MatchedIds[ItemId]:
                                MatchedIds[ItemId] -= 1
                            else:
                                Unmatched.append(ItemId)
                        Ids[:] = Unmatched
            else: # Resolve requested items for remote playback or generated ListItems
                Payload = self.request_items(Request, Params, BusyFunction, Strict)

                # Emby server bug, MusicArtist, MusicAlbum, Audio queries on mixed content libraries are not accepted, wen userdate are request. Try workaround
                if 'Items' in Payload and not Payload['Items']:
                    if Request != "Items" and MediaType in ("MusicArtist", "MusicAlbum", "Audio"):
                        Request = "Items"

                        if "Fields" in Params:
                            Params["Fields"] = ",".join(Field for Field in Params["Fields"].split(",") if Field not in ("UserDataLastPlayedDate", "UserDataPlayCount", "PlayedDate"))

                        Payload = self.request_items(Request, Params, BusyFunction, Strict)

                if 'Items' in Payload and Payload['Items']:
                    for Item in Payload['Items']:
                        if MediaType in ('All', Item['Type']) and Item['Id'] in RequestedIds:
                            ItemsSorted[Item['Id']] = Item

                    Ids[:] = [Id for Id in Ids if Id not in ItemsSorted]

                    CounterFound += len(Payload['Items'])

            del Payload  # release memory

            if not Ids:
                break

            if utils.SystemShutdown or not self.async_throttle_queries(CounterFound, ProcessProgressId): # all requested items received
                break

            if Ids and MediaType in ("MusicArtist", "Folder", "MusicGenre", "MusicAlbum", "Audio") and (Request.startswith("Users/") or "UserId" in Params) and 'IncludeItemTypes' in Params:
                del Params['IncludeItemTypes']
            else:
                break

        # Sorted items -> Emby sorts by ascending Ids
        if ItemsSorted:
            ItemsQueue.put([ItemsSorted[Id] for Id in IdsBackup if Id in ItemsSorted])
            del ItemsSorted

        ItemsQueue.put("QUIT")

    def async_throttle_queries(self, Index, ProcessProgressId):
        if ProcessProgressId and ProcessProgressId in self.ProcessProgress:

            with utils.SafeLock(self.ProcessProgressCondition):
                while Index > self.ProcessProgress[ProcessProgressId]:
                    if utils.SystemShutdown or self.ProcessProgress[ProcessProgressId] == -1: # Cancel
                        return False

                    self.ProcessProgressCondition.wait(timeout=0.1)

        return True

    def get_Items(self, ParentId, MediaTypes, Basic, Extra, ProcessProgressId, BusyFunction, UserData):
        if Extra and Extra.get("PlaylistItems"):
            # The playlist endpoint returns entries in playlist order, including repeats.
            Params = {'UserId': self.ServerData['UserId'], 'Fields': self.get_Fields("All", Basic, False, UserData),
                      'EnableUserData': UserData, 'Limit': Extra.get("Limit", paging.get_limit("Playlist")), 'StartIndex': 0}
            while not utils.SystemShutdown:
                Items = self.request_items(f"Playlists/{ParentId}/Items", Params, BusyFunction, True)['Items']
                yield from (Item for Item in Items if Item['Type'] in MediaTypes)
                if len(Items) < Params['Limit']:
                    return
                Params['StartIndex'] += len(Items)
            raise ItemQueryError("Playlist query cancelled")

        ItemsQueue = queue.Queue()

        for MediaType in MediaTypes:

            # People are created from selected work credits; only query their metadata deltas.
            if MediaType == "Person" and not Basic:
                continue

            RequestLocal, Params = self.get_Items_Request(ParentId, MediaType, Basic, Extra, UserData)
            CustomLimit = bool(Extra and "Limit" in Extra)

            if ProcessProgressId and ProcessProgressId in self.ProcessProgress:
                with utils.SafeLock(self.ProcessProgressCondition):
                    if self.ProcessProgress.get(ProcessProgressId) != -1:
                        self.ProcessProgress[ProcessProgressId] = 0
                        self.ProcessProgressCondition.notify_all()

            utils.start_thread(self.produce_Items, (RequestLocal, ItemsQueue, Params, ProcessProgressId, CustomLimit, BusyFunction))
            ExpectedTypes = frozenset(Type.lower() for Type in MediaType.split(","))
            ExitLoop = False
            ConsumedCount = 0
            LastReported = 0

            while True:
                Items = ItemsQueue.getall(lambda: utils.SystemShutdown)

                if utils.SystemShutdown:
                    raise ItemQueryError("Item query cancelled")

                if not Items:
                    break

                # Bugs in Emby server might send wrong data (e.g. playlists libraries, MusicGenre metadata wrong)
                for Item in Items:
                    if isinstance(Item, ItemQueryError):
                        raise Item
                    if Item == "QUIT":
                        ExitLoop = True
                        break

                    ConsumedCount += 1
                    if Item['Type'].lower() in ExpectedTypes:
                        if MediaType == "Studio":
                            Item['StudioForSeries'] = True
                        yield Item

                    if ProcessProgressId and ConsumedCount - LastReported >= 50:
                        self.advance_Progress(ProcessProgressId, ConsumedCount)
                        LastReported = ConsumedCount

                del Items  # release memory

                if ExitLoop:
                    break

                if ProcessProgressId and ConsumedCount > LastReported:
                    self.advance_Progress(ProcessProgressId, ConsumedCount)
                    LastReported = ConsumedCount


    def produce_Items(self, Request, ItemsQueue, *Args):
        try:
            self.async_get_Items(Request, ItemsQueue, *Args)
        except Exception as Error:
            ItemsQueue.put(ItemQueryError(str(Error)))

    def get_boxset_ids(self, ParentId):
        return tuple(BoxSet['Id'] for BoxSet in self.get_Items(
            ParentId, ("BoxSet",), True, {'GroupItemsIntoCollections': True}, "", None, True))

    def get_boxset_contents(self, BoxSetId, ConnectionId, Abort):
        class BoxSetItems:
            def __init__(self):
                self.Items = []

            def put(self, Data):
                if utils.SystemShutdown or Abort.is_set():
                    raise InterruptedError("BoxSet prefetch cancelled")
                if Data == "QUIT":
                    return
                for Item in Data:
                    if Item['Type'] in ("Movie", "Video"):
                        self.Items.append(Item)

        Request, Params = self.get_Items_Request(
            BoxSetId, "Movie,Video", True,
            {'GroupItemsIntoCollections': True, "Fields": "PresentationUniqueKey"},
            False)
        Items = BoxSetItems()
        self.async_get_Items(Request, Items, Params, "", False, None, ConnectionId)
        if utils.SystemShutdown or Abort.is_set():
            raise InterruptedError("BoxSet prefetch cancelled")
        return Items.Items

    def prefetch_boxset_contents(self, BoxSetItems):
        """Prefetch collection memberships concurrently while yielding BoxSets in order."""
        HTTP = getattr(self.http, "HTTP", None)
        QueryConnection = getattr(HTTP, "query_connection", None)
        WorkerCount = getattr(paging, "CHANGE_QUERY_WORKERS", 4)
        if not QueryConnection or WorkerCount <= 1:
            yield from BoxSetItems
            return

        Source = iter(BoxSetItems)
        First = next(Source, None)
        if First is None:
            return
        Second = next(Source, None)
        if Second is None:
            yield First
            return

        def _iter_items():
            yield First
            yield Second
            yield from Source

        IndexedItems = iter(enumerate(_iter_items()))
        Abort = threading.Event()
        NextResult = 0

        with ExitStack() as Connections:
            Pool = ThreadPoolExecutor(max_workers=WorkerCount, thread_name_prefix="EmbyBoxSets")
            Pending = {}
            Ready = {}
            ConnectionIds = []
            Available = deque()
            try:
                def _next_query_entry():
                    while True:
                        Entry = next(IndexedItems, None)
                        if Entry is None:
                            return None
                        Index, Item = Entry
                        if not Item.get('Id'):
                            Ready[Index] = Item
                            continue
                        return Index, Item

                for _ in range(WorkerCount):
                    Entry = _next_query_entry()
                    if Entry is None:
                        break
                    Index, Item = Entry
                    ConnectionId = Connections.enter_context(QueryConnection(Abort.is_set))
                    ConnectionIds.append(ConnectionId)
                    Future = Pool.submit(self.get_boxset_contents, Item['Id'], ConnectionId, Abort)
                    Pending[Future] = (Index, Item, ConnectionId)

                while Pending or Ready:
                    if utils.SystemShutdown:
                        raise ItemQueryError("BoxSet query cancelled")

                    while Available and len(Pending) + len(Ready) < max(2 * WorkerCount, 8):
                        Entry = _next_query_entry()
                        if Entry is None:
                            Available.clear()
                            break
                        Index, Item = Entry
                        ConnectionId = Available.popleft()
                        Future = Pool.submit(self.get_boxset_contents, Item['Id'], ConnectionId, Abort)
                        Pending[Future] = (Index, Item, ConnectionId)

                    if NextResult in Ready:
                        Item = Ready.pop(NextResult)
                        NextResult += 1
                        yield Item
                        continue

                    if not Pending:
                        break

                    Done, _ = wait(Pending, timeout=0.1, return_when=FIRST_COMPLETED)
                    for Future in Done:
                        Index, Item, ConnectionId = Pending.pop(Future)
                        Item['_BoxSetContents'] = Future.result()
                        Ready[Index] = Item
                        Available.append(ConnectionId)
            finally:
                Abort.set()
                Common = getattr(HTTP, "Common", None)
                if Common:
                    for ConnectionId in ConnectionIds:
                        Common.socket_close(ConnectionId, False)
                for Future in Pending:
                    Future.cancel()
                Pool.shutdown(wait=True)
                CloseSource = getattr(Source, "close", None)
                if CloseSource:
                    CloseSource()

    def get_Items_Request(self, ParentId, MediaType, Basic, Extra, UserData):
        Request = f"Users/{self.ServerData['UserId']}/Items" if UserData else "Items"
        Params = {'EnableTotalRecordCount': False, 'Recursive': True, 'Limit': paging.get_limit(MediaType),
                  'IncludeItemTypes': MediaType, 'Fields': self.get_Fields(MediaType, Basic, False, UserData)}

        if MediaType == "Studio":
            Request = "Studios"
            Params.update({'IncludeItemTypes': "Series", 'UserId': self.ServerData['UserId'], 'EnableUserData': UserData})

        if ParentId and str(ParentId) != "999999999":
            Params['ParentId'] = ParentId

        Params.update(Extra or {})
        Params.setdefault('SortBy', "None")
        return Request, Params

    def has_synced_video_changes(self, LibraryId, Items):
        EmbyIds = tuple(dict.fromkeys(Item['Id'] for Item in Items if Item.get('UserData')))
        if not EmbyIds:
            return False

        ServerId = self.ServerData['ServerId']
        TaskId = "StartupChangeMappings"
        try:
            EmbyDB = dbio.DBOpenRO(ServerId, TaskId, Timeout=0)
            try:
                return EmbyDB.has_library_items(LibraryId, EmbyIds)
            finally:
                dbio.DBCloseRO(ServerId, TaskId)
        except sqlite3.Error:
            # Without a mapping check, let the usual detail worker handle the changes.
            return False

    def get_ItemChanges(self, Query, ConnectionId, Abort):
        ParentId, MediaType, Extra = Query
        Request, Params = self.get_Items_Request(ParentId, MediaType, True, Extra, True)
        CustomLimit = "Limit" in (Extra or {})
        Params["EnableImages"] = False
        if not CustomLimit:
            ChangeLimit = getattr(paging, "CHANGE_PAGE_SIZE", None)
            if ChangeLimit:
                Params["Limit"] = ChangeLimit
            elif MediaType in ("Movie", "Episode"):
                Params["Limit"] = getattr(paging, "VIDEO_CHANGE_PAGE_SIZE", Params["Limit"])

        Items = _ChangeItems(MediaType, Abort)
        # Run pagination in the pool worker itself; no producer thread per query.
        self.async_get_Items(Request, Items, Params, "", CustomLimit, None, ConnectionId)

        if "MinDateLastSavedForUser" in (Extra or {}):
            VideoTypes = tuple(Type for Type in MediaType.split(",") if Type in ("Movie", "Episode"))
            VideoItems = [Item for Item in Items.Items if Item['Type'] in VideoTypes] if VideoTypes else ()
            if VideoItems and self.has_synced_video_changes(ParentId, VideoItems):
                # User data can be applied alone only to an already synced item.
                PresentVideoTypes = tuple(dict.fromkeys(Item['Type'] for Item in VideoItems))
                MetadataParams = dict(Params, EnableUserData=False, IncludeItemTypes=",".join(PresentVideoTypes))
                MetadataParams["MinDateLastSaved"] = MetadataParams.pop("MinDateLastSavedForUser")
                MetadataParams.pop("Fields", None)
                Metadata = _ChangeItems(MetadataParams["IncludeItemTypes"], Abort)
                try:
                    self.async_get_Items(Request, Metadata, MetadataParams, "", False, None, ConnectionId)
                except ItemQueryError:
                    # A failed optimization must leave the original update candidates intact.
                    pass
                else:
                    MetadataIds = {str(Item['Id']) for Item in Metadata.Items}
                    for Item in VideoItems:
                        if Item.get("UserData") and str(Item['Id']) not in MetadataIds:
                            Item["UserDataOnly"] = True

        if utils.SystemShutdown or Abort.is_set():
            raise InterruptedError("Change discovery cancelled")

        return Items.Items

    def get_Changes(self, Queries, *, Cancel=None):
        """Keep independent connections busy while delivering results in input order."""
        Queries = iter(enumerate(Queries))
        Abort = threading.Event()
        WorkerCount = 1 if Cancel else paging.CHANGE_QUERY_WORKERS
        NextResult = 0

        with ExitStack() as Connections:
            Pool = ThreadPoolExecutor(max_workers=WorkerCount, thread_name_prefix="EmbyChanges")
            Pending = {}
            Ready = {}
            ConnectionIds = []
            Available = deque()
            try:
                for _ in range(WorkerCount):
                    NextQuery = next(Queries, None)
                    if NextQuery is None:
                        break
                    Index, Query = NextQuery
                    ConnectionId = Connections.enter_context(self.http.HTTP.query_connection(Abort.is_set))
                    ConnectionIds.append(ConnectionId)
                    Future = Pool.submit(self.get_ItemChanges, Query, ConnectionId, Abort)
                    Pending[Future] = (Index, Query, ConnectionId)

                while Pending or Ready:
                    if utils.SystemShutdown or (Cancel and Cancel()):
                        raise InterruptedError("Change discovery cancelled")

                    # Keep the number of prefetched responses bounded if an early query stalls.
                    while Available and len(Pending) + len(Ready) < max(2 * WorkerCount, 16):
                        NextQuery = next(Queries, None)
                        if NextQuery is None:
                            Available.clear()
                            break
                        Index, Query = NextQuery
                        ConnectionId = Available.popleft()
                        Future = Pool.submit(self.get_ItemChanges, Query, ConnectionId, Abort)
                        Pending[Future] = (Index, Query, ConnectionId)

                    if NextResult in Ready:
                        Result = Ready.pop(NextResult)
                        NextResult += 1
                        yield Result
                        continue

                    Done, _ = wait(Pending, timeout=0.1, return_when=FIRST_COMPLETED)
                    for Future in Done:
                        Index, Query, ConnectionId = Pending.pop(Future)
                        Ready[Index] = Query, Future.result()
                        Available.append(ConnectionId)
            finally:
                Abort.set()
                for ConnectionId in ConnectionIds:
                    self.http.HTTP.Common.socket_close(ConnectionId, False)
                for Future in Pending:
                    Future.cancel()
                Pool.shutdown(wait=True)

    def async_get_Items(self, Request, ItemsQueue, Params, ProcessProgressId, CustomLimit, BusyFunction, ConnectionId=""):
        Index = 0
        ItemCounter = 0
        Limit = Params['Limit']

        # Workaround for not respected ParentIds Item query
        if Params.get('IncludeItemTypes', "") == "MusicGenre":
            Request = "MusicGenres"
            Params['ParentId'] = str(Params['ParentId'])

            if Params['ParentId'] in self.ViewItems:
                if self.ViewItems[Params['ParentId']][1] == "musicvideos":
                    Params['IncludeItemTypes'] = "MusicVideo"
                elif self.ViewItems[Params['ParentId']][1] in ("music", "audiobooks"):
                    Params['IncludeItemTypes'] = "Audio"
                else: # mixed, playlist
                    Params['IncludeItemTypes'] = "MusicVideo,Audio"

            Params['UserId'] = self.ServerData['UserId']

        while True:
            Params['StartIndex'] = Index
            ContentSupported = ""
            StartsWith = ""

            if "SpecialFilter" in Params:
                if Params["SpecialFilter"][0] == "StartsWith":
                    StartsWith = Params["SpecialFilter"][1].lower()

                del Params["SpecialFilter"]

            if "ContentSupported" in Params:
                ContentSupported = Params["ContentSupported"]
                del Params["ContentSupported"]

            Payload = self.request_items(Request, Params, BusyFunction, True, ConnectionId)

            # Emby server bug, MusicArtist, MusicAlbum, Audio queries on mixed content libraries are not accepted, when userdata are requested. Try workaround
            if 'Items' in Payload and not Payload['Items'] and not "MinDateLastSavedForUser" in Params:
                if Request != "Items" and 'IncludeItemTypes' in Params and Params['IncludeItemTypes'] in ("MusicArtist", "MusicAlbum", "Audio"):
                    Request = "Items"

                    if "Fields" in Params:
                        Params["Fields"] = ",".join(Field for Field in Params["Fields"].split(",") if Field not in ("UserDataLastPlayedDate", "UserDataPlayCount", "PlayedDate"))

                    Payload = self.request_items(Request, Params, BusyFunction, True, ConnectionId)

            # Special filters -> Emby's NameLessThan and NameStartsWith filter are too slow, do it manually
            if StartsWith:
                Items = Payload['Items']
                Payload = {'Items': []}

                for Item in Items:
                    if 'Name' in Item and Item['Name']:
                        CompareChar = Item['Name'][0].lower()

                        if StartsWith != "specialcharacter":
                            if CompareChar.startswith(StartsWith):
                                Payload['Items'].append(Item)
                        else:
                            if CompareChar < "a" or CompareChar > "z":
                                Payload['Items'].append(Item)

            ParentId = int(Params.get("ParentId", 0) or 0)
            ParentIdStr = str(ParentId)
            isMixed = False

            if ParentIdStr in self.ViewItems:
                isMixed = self.ViewItems[ParentIdStr][1] == "mixed"

            # MusicArtist is not unique for MusicVideo and Audio; verify subcontent in mixed libraries
            if 'Items' in Payload and Payload['Items'] and ContentSupported and (ParentId < 1 or isMixed):
                VerifyContent = False
                ParamsCheck = {}

                if Params['IncludeItemTypes'] == "MusicArtist":
                    if ContentSupported == "video":
                        ParamsCheck = {"Recursive": True, "IncludeItemTypes": "MusicVideo", "Limit": 1}
                    else:
                        ParamsCheck = {"Recursive": True, "IncludeItemTypes": "Audio", "Limit": 1}

                    VerifyContent = True
                elif Params['IncludeItemTypes'] == "BoxSet":
                    if ContentSupported == "video":
                        ParamsCheck = {"Recursive": True, "IncludeItemTypes": "MusicVideo,Movie,Episode,Video", "Limit": 1}
                    else:
                        ParamsCheck = {"Recursive": True, "IncludeItemTypes": "Audio", "Limit": 1}

                    VerifyContent = True

                if VerifyContent:
                    Items = copy.Object(Payload['Items'])
                    del Payload
                    Payload = {'Items': []}

                    for Item in Items:
                        ParamsCheck["ParentId"] = Item['Id']
                        PayloadCheck = self.request_items("Items", ParamsCheck, BusyFunction, True, ConnectionId)

                        if 'Items' in PayloadCheck and PayloadCheck['Items']:
                            Payload['Items'].append(Item)

            DirectItems = Request.lower().find("latest") != -1

            if DirectItems:
                if utils.SystemShutdown or not Payload:
                    ItemsQueue.put("QUIT")
                    del Payload  # release memory
                    return

                ItemsQueue.put(Payload)
                ReceivedItems = len(Payload)
                ItemCounter += ReceivedItems
                TotalRecords = 0
            else:
                if utils.SystemShutdown or 'Items' not in Payload or not Payload['Items']:
                    ItemsQueue.put("QUIT")
                    del Payload  # release memory
                    return

                ItemsQueue.put(Payload['Items'])
                ReceivedItems = len(Payload['Items'])
                ItemCounter += ReceivedItems
                TotalRecords = Payload.get('TotalRecordCount') or 0

            del Payload  # release memory

            if ReceivedItems < Limit and (not TotalRecords or ItemCounter >= TotalRecords):
                ItemsQueue.put("QUIT")
                return

            if CustomLimit:
                ItemsQueue.put("QUIT")
                return

            if not self.async_throttle_queries(Index, ProcessProgressId):
                ItemsQueue.put("QUIT")
                return

            Index += ReceivedItems

    def get_Item(self, Id, MediaTypes, Dynamic, Basic, UserData, Strict=False):
        # Load Item from cache
        if Dynamic:
            ItemCache = cache.get_ItemByEmbyId(Id, self.ServerData['ServerId'])

            if ItemCache:
                return ItemCache

        ItemsQueue = queue.Queue()

        for MediaType in MediaTypes:
            self.async_get_Items_Ids(ItemsQueue, [str(Id)], Dynamic, Basic, "", "SingleId", MediaType, {}, None, UserData, Strict)
            Item = ItemsQueue.get()

            if Item != "QUIT":
                del ItemsQueue
                return Item

        return {}


    def get_similar(self, Id, EmbyType, Limit, Cancelled):
        """Return raw identities for the local Similar API; never create dynamic items."""
        with self.http.HTTP.query_connection(Cancelled, "SIMILAR") as ConnectionId:
            Status, _, Payload = self.http.request("GET", f"Items/{Id}/Similar", {
                'UserId': self.ServerData['UserId'], 'IncludeItemTypes': EmbyType, 'Limit': Limit,
                'EnableTotalRecordCount': False, 'EnableImages': False, 'EnableUserData': False
            }, {}, False, "", None, ConnectionId)
        if Status != 200 or not isinstance(Payload, dict) or not isinstance(Payload.get('Items'), list):
            return None
        return Payload['Items']

    def get_users(self):
        _, _, Payload = self.http.request("GET", "Users", {'IsDisabled': False, 'IsHidden': False}, {}, False, "", None, "")
        return Payload

    def get_public_users(self):
        _, _, Payload = self.http.request("GET", "Users/Public", {}, {}, False, "", None, "")
        return Payload


    def get_views(self):
        _, _, Payload = self.http.request("GET", f"Users/{self.ServerData['UserId']}/Views", {}, {}, False, "", None, "")
        return Payload


    def get_device(self):
        Status, _, Payload = self.http.request("GET", "Sessions", {'DeviceId': self.ServerData['DeviceId']}, {}, False, "", None, "")
        # A reachable public endpoint does not guarantee the session API is up yet.
        if 500 <= Status < 600 or Status in (600, 602, 603, 605, 606, 607, 698, 699):
            return None
        if Status != 200 or not isinstance(Payload, list):
            return []
        return Payload


    def get_additional_parts(self, Id):
        _, _, Payload = self.http.request("GET", f"Videos/{Id}/AdditionalParts", {'Fields': "Path,MediaSources"}, {}, False, "", None, "")
        return Payload


    def get_sync_queue(self, date, Abort=None):
        QueryConnection = getattr(getattr(self.http, "HTTP", None), "query_connection", None) if Abort is not None else None
        if QueryConnection is not None:
            with QueryConnection(Abort, "SYNCQUEUE") as ConnectionId:
                Status, _, Payload = self.http.request("GET", f"Emby.Kodi.SyncQueue/{self.ServerData['UserId']}/GetItems", {'LastUpdateDT': date}, {}, False, "", None, ConnectionId)
        else:
            Status, _, Payload = self.http.request("GET", f"Emby.Kodi.SyncQueue/{self.ServerData['UserId']}/GetItems", {'LastUpdateDT': date}, {}, False, "", None, "")
        if Status == 404:  # The Kodi Companion server plugin is optional.
            return {"ItemsRemoved": []}
        if Status != 200 or not isinstance(Payload, dict) or not isinstance(Payload.get("ItemsRemoved"), list):
            raise ItemQueryError(f"Deletion queue query failed: {Status}")
        return Payload

    def set_progress(self, Id, Progress, PlayCount):
        self.http.Queues["ASYNC"].put((("POST", f"Users/{self.ServerData['UserId']}/Items/{Id}/UserData", {"PlaybackPositionTicks": Progress, "PlayCount": PlayCount, "Played": bool(PlayCount)}, False),))


    def set_played(self, Id, PlayCount):
        if PlayCount:
            self.http.Queues["ASYNC"].put((("POST", f"Users/{self.ServerData['UserId']}/PlayedItems/{Id}", {}, False),))
        else:
            self.http.Queues["ASYNC"].put((("DELETE", f"Users/{self.ServerData['UserId']}/PlayedItems/{Id}", {}, False),))

    def refresh_item(self, Id):
        self.http.Queues["ASYNC"].put((("POST", f"Items/{Id}/Refresh", {'Recursive': True, 'ImageRefreshMode': "FullRefresh", 'MetadataRefreshMode': "FullRefresh", 'ReplaceAllImages': False, 'ReplaceAllMetadata': True}, False),))

    def favorite(self, Id, Add):
        if Add:
            self.http.Queues["ASYNC"].put((("POST", f"Users/{self.ServerData['UserId']}/FavoriteItems/{Id}", {}, False),))
        else:
            self.http.Queues["ASYNC"].put((("DELETE", f"Users/{self.ServerData['UserId']}/FavoriteItems/{Id}", {}, False),))

    def post_capabilities(self):
        Payload = {'Id': self.EmbySession[0]['Id'], 'SupportsRemoteControl': True, "QueueableMediaTypes": ["Audio", "Video"], 'PlayableMediaTypes': ["Audio", "Video"], 'SupportsMediaControl': True, 'SupportsSync': True, 'SupportedCommands': ["MoveUp", "MoveDown", "MoveLeft", "MoveRight", "Select", "Back", "ToggleContextMenu", "ToggleFullscreen", "ToggleOsdMenu", "GoHome", "PageUp", "NextLetter", "GoToSearch", "GoToSettings", "PageDown", "PreviousLetter", "TakeScreenshot", "VolumeUp", "VolumeDown", "ToggleMute", "SendString", "DisplayMessage", "SetAudioStreamIndex", "SetSubtitleStreamIndex", "SetRepeatMode", "SetShuffle", "SetPlaybackRate", "Mute", "Unmute", "SetVolume", "MovePlaylistItem", "RemoveFromPlaylist", "SetCurrentPlaylistItem", "ToggleStats", "Pause", "Unpause", "Play", "Playstate", "PlayNext", "PlayMediaSource", "DisplayContent"], 'IconUrl': "https://raw.githubusercontent.com/MediaBrowser/plugin.video.emby/master/kodi_icon.png"}
        Queues = getattr(self.http, "Queues", None)
        HttpObj = getattr(self.http, "HTTP", None)
        if Queues and getattr(HttpObj, "Running", False):
            Queues["ASYNC"].put((("POST", "Sessions/Capabilities/Full", Payload, False),))
        else:
            self.http.request("POST", "Sessions/Capabilities/Full", Payload, {}, False, "", None, "")

    def session_add_user(self, session_id, user_id, option):
        if option:
            self.http.Queues["ASYNC"].put((("POST", f"Sessions/{session_id}/Users/{user_id}", {}, False),))
        else:
            self.http.Queues["ASYNC"].put((("DELETE", f"Sessions/{session_id}/Users/{user_id}", {}, False),))

    def filter_playback_update(self, Item):
        # UserDataChanged has no originating session and no one-to-one relation
        # to our reports. Each API instance belongs to one server.
        Key = (self.ServerData['UserId'], str(Item['ItemId']))
        Position = Item.get('PlaybackPositionTicks')
        with utils.SafeLock(self.PlaybackLock):
            Now = monotonic()
            if self.ActivePlayback and self.ActivePlayback[0] == Key and Now < self.PlaybackUntil:
                # Kodi owns this file while it is playing. Favorites are independent.
                return {'ItemId': Item['ItemId'], 'IsFavorite': Item.get('IsFavorite')}

            Stop = self.RecentStops.get(Key)
            if Stop and Position is not None:
                if Now < Stop[0] and Position == Stop[1]:
                    # Avoid rewinding Kodi's own bookmark. Keep unrelated changes.
                    return dict(Item, PlaybackPositionTicks=None, PlayedPercentage=None)
                del self.RecentStops[Key]
        return Item

    def session_playing(self, EmbySessionInfo, PlaylistKodi, PlaylistEmby, PlaylistPosition, *, ReportProgress=False):
        EmbySessionInfoLocal, PlaylistEmby = update_sessioninfo(EmbySessionInfo, "", PlaylistKodi, PlaylistEmby, PlaylistPosition)
        Commands = (("POST", "Sessions/Playing", EmbySessionInfoLocal, True),)
        if ReportProgress:
            # Supply the runtime before Emby classifies playback on stop.
            # Queue both together at stop priority so Stopped cannot overtake them.
            Progress = EmbySessionInfoLocal.copy()
            Progress['EventName'] = "TimeUpdate"
            Commands += (("POST", "Sessions/Playing/Progress", Progress, True),)
        Key = (self.ServerData['UserId'], str(EmbySessionInfo['ItemId']))
        with utils.SafeLock(self.PlaybackLock):
            self.ActivePlayback = (Key, EmbySessionInfo['PlaySessionId'])
            self.PlaybackUntil = monotonic() + self.PlaybackTimeout
            self.RecentStops.pop(Key, None)
        self.http.Queues["ASYNC"].put(Commands)
        return PlaylistEmby

    def session_progress(self, EmbySessionInfo, EventName, PlaylistKodi, PlaylistEmby, PlaylistPosition):
        EmbySessionInfoLocal, PlaylistEmby = update_sessioninfo(EmbySessionInfo, EventName, PlaylistKodi, PlaylistEmby, PlaylistPosition)
        with utils.SafeLock(self.PlaybackLock):
            if self.ActivePlayback and self.ActivePlayback[1] == EmbySessionInfo['PlaySessionId']:
                self.PlaybackUntil = monotonic() + self.PlaybackTimeout
        self.http.Queues["ASYNC"].put((("POST", "Sessions/Playing/Progress", EmbySessionInfoLocal, False),))
        return PlaylistEmby

    def session_stop(self, EmbySessionInfo):
        httpcache.delete(EmbySessionInfo["PlaySessionId"])
        with utils.SafeLock(self.PlaybackLock):
            if self.ActivePlayback and self.ActivePlayback[1] == EmbySessionInfo['PlaySessionId']:
                Key = self.ActivePlayback[0]
                self.ActivePlayback = None
                Now = monotonic()
                self.RecentStops = {K: Stop for K, Stop in self.RecentStops.items() if Stop[0] > Now}
                Position = EmbySessionInfo.get('PositionTicks') or 0
                if 0 < Position < (EmbySessionInfo.get('RunTimeTicks') or 0):
                    self.RecentStops[Key] = (Now + self.StopEchoTimeout, Position)
        self.http.Queues["ASYNC"].put((("POST", "Sessions/Playing/Stopped", EmbySessionInfo, True),))

    def session_logout(self):
        self.http.request("POST", "Sessions/Logout", {}, {}, False, "", None, "")


    def get_publicinfo(self):
        _, _, Payload = self.http.request("GET", "system/info/public", {}, {}, False, "", None, "")
        return Payload


    def get_authbyname(self, Username, Password):
        _, _, Payload = self.http.request("POST", "Users/AuthenticateByName", {'username': Username, 'pw': Password or ""}, {}, False, "", None, "")
        return Payload

    def get_Subtitle_Binary(self, Id, MediaSourceId, SubtitleIndex, SubtitleFormat):
        _, _, Payload = self.http.request("GET", f"videos/{Id}/{MediaSourceId}/Subtitles/{SubtitleIndex}/stream.{SubtitleFormat}", {}, {}, True, "", None, "")
        return Payload

    def get_embyconnect_authenticate(self, Username, Password):
        _, _, Payload = self.http.request("POST", "service/user/authenticate", {'nameOrEmail': Username, 'rawpw': Password}, {'X-Application': f"{utils.addon_name}/{utils.addon_version}"}, False, "https://connect.emby.media:443", None, "")
        return Payload

    def get_embyconnect_servers(self):
        _, _, Payload = self.http.request("GET", f"service/servers?userId={self.ServerData['EmbyConnectUserId']}", {}, {'X-Connect-UserToken': self.ServerData['EmbyConnectAccessToken'], 'X-Application': f"{utils.addon_name}/{utils.addon_version}"}, False, "https://connect.emby.media:443", None, "")
        return Payload

    def get_Fields(self, MediaType, Basic, Dynamic, UserData):
        if not Basic:
            Fields = EmbyFields[MediaType.lower()].copy()

            if not Dynamic:
                MediaKey = MediaType.lower()
                if MediaKey not in ("series", "musicalbum") and "Studios" in Fields:
                    Fields.remove("Studios")
                if MediaKey == "episode":
                    Fields = [Field for Field in Fields if Field not in ("SortName", "Taglines", "OfficialRating", "ShortOverview", "Tags")]
                elif MediaKey == "season":
                    Fields = [Field for Field in Fields if Field not in ("SortName", "Tags", "DateCreated")]

            # Playback metadata used by remote playback and generated ListItems
            if Dynamic:
                if MediaType in ("Series", "Season"):
                    Fields += ["RecursiveItemCount", "ChildCount"]

            if not UserData:
                if "UserDataPlayCount" in Fields:
                    del Fields[Fields.index("UserDataPlayCount")]

                if "UserDataLastPlayedDate" in Fields:
                    del Fields[Fields.index("UserDataLastPlayedDate")]

            Fields = ",".join(list(dict.fromkeys(Fields))) # remove duplicates and join into string
        else:
            Fields = None

        return Fields

def update_sessioninfo(EmbySessionInfo, EventName, PlaylistKodi, PlaylistEmby, PlaylistPosition):
    # Build PlayingQueue
    PlaylistKodiLen = len(PlaylistKodi)
    PlaylistEmbyLen = len(PlaylistEmby)

    if EventName and PlaylistKodiLen > PlaylistEmbyLen:
        EventName = "PlaylistItemAdd"

    if PlaylistKodiLen != PlaylistEmbyLen:
        PlaylistEmby = PlaylistKodiLen * [{}] # allocate memory
        EmbyDBs = {}

        for PlaylistIndex, PlaylistKodiItem in enumerate(PlaylistKodi):
            # known content
            if "KodiId" in PlaylistKodiItem:
                EmbyId, ServerId = utils.get_EmbyId_ServerId_by_Fake_KodiId(PlaylistKodiItem["KodiId"])

                if not EmbyId:
                    for ServerId in utils.EmbyServers:
                        if ServerId not in EmbyDBs:
                            EmbyDBs[ServerId] = dbio.DBOpenRO(ServerId, "Playlist_Add")

                        EmbyId = EmbyDBs[ServerId].get_EmbyId_by_KodiId_KodiType(PlaylistKodiItem["KodiId"], PlaylistKodiItem["KodiType"])

                        if EmbyId:
                            break
                    else: # EmbyId not found
                        continue

                PlaylistEmby[PlaylistIndex] = {"Id": int(EmbyId), "PlaylistItemId": str(PlaylistIndex)}

            else:
                URL = utils.image_url_decode(PlaylistKodiItem["KodiFile"], False)
                URL = URL.replace("http://127.0.0.1:57342", "").replace("dav://127.0.0.1:57342", "")
                MetaData = metadata.load_MetaData(URL, True, False)
                PlaylistEmby[PlaylistIndex] = {"Id": int(MetaData["EmbyId"]), "PlaylistItemId": str(PlaylistIndex)}

        for EmbyDB in EmbyDBs:
            dbio.DBCloseRO(EmbyDB, "Playlist_Add")

    # Update info
    EmbySessionInfoLocal = copy.Object(EmbySessionInfo)

    try:
        EmbySessionInfoLocal.update({"PlaylistLength": len(PlaylistEmby), "NowPlayingQueue": PlaylistEmby, "PlaylistIndex": PlaylistPosition, "PlaylistItemId": PlaylistEmby[PlaylistPosition]['Id']})
    except:
        EmbySessionInfoLocal.update({"PlaylistLength": len(PlaylistEmby), "NowPlayingQueue": PlaylistEmby})

    if EventName:
        EmbySessionInfoLocal["EventName"] = EventName

    if 'MediaSourceId' in EmbySessionInfoLocal and not EmbySessionInfoLocal['MediaSourceId']:
        del EmbySessionInfoLocal['MediaSourceId']

    if 'PlaylistPosition' in EmbySessionInfoLocal and EmbySessionInfoLocal['PlaylistPosition'] == -1:
        del EmbySessionInfoLocal['PlaylistPosition']

    return EmbySessionInfoLocal, PlaylistEmby
