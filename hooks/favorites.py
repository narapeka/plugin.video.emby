import sqlite3
import threading
from urllib.parse import parse_qs, urlsplit
import xbmc
import xbmcvfs
from helper import utils
from core import movies, videos, musicvideo, boxsets, musicartist, musicalbum, audio, playlist, series, season, episode, common
from database import dbio

KodiFavFile = "special://profile/favourites.xml"
FavoriteUpdates = set()
FavoriteUpdateLock = threading.Lock()


def monitor_Favorites():
    FavoritesCached = {favorite_key(Fav): Fav for Fav in get_Favorites()["Favorites"]}
    FavoriteTimestamp = None
    FavFileExits = False

    while True:
        if utils.sleep(0.5):
            return

        if not FavFileExits and xbmcvfs.exists(KodiFavFile):
            FavFileExits = True

        if FavFileExits:
            Stats = xbmcvfs.Stat(KodiFavFile)
            TimestampReadOut = (Stats.st_mtime(), Stats.st_size())
        else:
            continue

        # Gen and the user can update different libraries during the same polling interval.
        if FavoriteTimestamp != TimestampReadOut or FavoriteUpdates:
            FavoriteTimestamp = TimestampReadOut
            with utils.SafeLock(FavoriteUpdateLock):
                FavoritesCurrent = get_Favorites()
                Current = {favorite_key(Fav): Fav for Fav in FavoritesCurrent["Favorites"]}
                FavoritesRemoved = [Fav for Key, Fav in FavoritesCached.items() if Key not in Current and Key not in FavoriteUpdates]
                FavoritesAdded = [Fav for Key, Fav in Current.items() if Key not in FavoritesCached and Key not in FavoriteUpdates]
                FavoriteUpdates.clear()
                FavoritesCached = Current

            if utils.SyncFavorites and (FavoritesRemoved or FavoritesAdded):
                MovieOwners = movie_owners(FavoritesRemoved + FavoritesAdded)
                UpdatedMovies = set()
                for Index, FavoritesChanged in enumerate((FavoritesRemoved, FavoritesAdded)):
                    isAdded = bool(Index)

                    for FavoriteChanged in FavoritesChanged:
                        EmbyType = ""
                        ContentType = ""
                        EmbyId = ""
                        ServerId = ""
                        ImageUrlFromDB = ""
                        KodiItemId = -1
                        KodiItemIdFromDB = ""
                        Path, isPath = get_path(FavoriteChanged)

                        if not Path:
                            continue

                        # get metadata
                        if Path in MovieOwners:
                            KodiItemId = MovieOwners[Path]
                            if (KodiItemId, isAdded) in UpdatedMovies:
                                continue
                            UpdatedMovies.add((KodiItemId, isAdded))
                        elif Path.startswith("videodb://tvshows/titles/"):
                            Temp = Path.split("/")

                            if Temp[5] and Temp[5] != "-1":
                                videodb = dbio.DBOpenRO("video", "Favorites")
                                KodiItemId = videodb.get_seasonid_by_showid_number(Temp[4], Temp[5]) # Temp[4] = KodiTVShowId, Temp[5] = SeasonNumber
                                dbio.DBCloseRO("video", "Favorites")
                                EmbyType = "Season"
                                ContentType = "video"
                            else:
                                KodiItemId = Temp[4]
                                EmbyType = "Series"
                                ContentType = "video"
                        elif Path.startswith("videodb://movies/sets/"):
                            Temp = Path.split("/")
                            KodiItemId = Temp[4]
                            EmbyType = "BoxSet"
                            ContentType = "video"
                        elif Path.startswith("videodb://movies/genres/") or Path.startswith("videodb://tvshows/genres/"):
                            continue
                        elif Path.startswith("videodb://movies/actors/") or Path.startswith("videodb://tvshows/actors/") or Path.startswith("videodb://musicvideos/actors/"):
                            continue
                        elif Path.startswith("videodb://movies/tags/") or Path.startswith("videodb://tvshows/tags/") or Path.startswith("videodb://musicvideos/tags/"):
                            continue
                        elif Path.startswith("videodb://movies/studios/") or Path.startswith("videodb://tvshows/studios/") or Path.startswith("videodb://musicvideos/studios/"):
                            continue
                        elif Path.startswith("special://profile/playlists/video/"):
                            Temp = Path.split("/")
                            KodiItemId = Temp[5][:-4]
                            EmbyType = "Playlist"
                            ContentType = "video"
                        elif Path.startswith("special://profile/playlists/music/"):
                            Temp = Path.split("/")
                            KodiItemId = Temp[5][:-4]
                            EmbyType = "Playlist"
                            ContentType = "music"
                        elif Path.startswith(("plugin://plugin.video.emby-next-gen/?mode=playlist&mediatype=video", "plugin://plugin.service.emby-next-gen/?mode=playlist&mediatype=video")):
                            Params = parse_qs(urlsplit(Path).query)
                            KodiItemId = Params.get("id", [""])[0]
                            EmbyType = "Playlist"
                            ContentType = "video"
                            EmbyId = Params.get("playlistid", [""])[0]
                            if EmbyId:
                                ServerId = Params.get("server", [""])[0]
                                if not EmbyId.isdecimal() or ServerId not in utils.EmbyServers:
                                    continue
                        elif Path.startswith(("plugin://plugin.audio.emby-next-gen/?mode=playlist&mediatype=audio", "plugin://plugin.service.emby-next-gen/?mode=playlist&mediatype=audio")):
                            KodiItemId = parse_qs(urlsplit(Path).query).get("id", [""])[0]
                            EmbyType = "Playlist"
                            ContentType = "music"
                        elif Path.startswith("musicdb://genres/"):
                            continue
                        elif Path.startswith("videodb://musicvideos/genres/"):
                            continue
                        elif Path.startswith("videodb://musicvideos/artists/"):
                            Temp = Path.split("/")
                            KodiItemId = Temp[4]
                            EmbyType = "MusicArtist"
                            ContentType = "video"
                        elif Path.startswith("musicdb://artists/"):
                            Temp = Path.split("/")
                            KodiItemId = Temp[3]
                            EmbyType = "MusicArtist"
                            ContentType = "music"
                        elif Path.startswith("musicdb://albums/"):
                            Temp = Path.split("/")
                            KodiItemId = Temp[3]
                            EmbyType = "MusicAlbum"
                            ContentType = "music"
                        elif Path.startswith("library://music/emby_playlistsaudio_Playlists/"):
                            EmbyType = "Playlist"
                            ContentType = "music"
                            Temp = Path.replace("library://music/emby_playlistsaudio_Playlists/", "").replace(".xml", "").replace("/", "").split("_")
                            ServerId = Temp[0]
                            EmbyId = Temp[1]
                        elif Path.startswith("library://video/emby_playlistsvideo_Playlists/"):
                            EmbyType = "Playlist"
                            ContentType = "video"
                            Temp = Path.replace("library://video/emby_playlistsvideo_Playlists/", "").replace(".xml", "").replace("/", "").split("_")
                            ServerId = Temp[0]
                            EmbyId = Temp[1]

                        ValidImage = ""

                        # get ServerId by thumbnail's metadata
                        if not ServerId and FavoriteChanged.get("thumbnail", "").startswith("http://127.0.0.1:57342/"):
                            ValidImage = FavoriteChanged["thumbnail"]
                            FolderIds = ValidImage.split("/")

                            if len(FolderIds) >= 4:
                                ServerId = FolderIds[4]
                        elif not ServerId and FavoriteChanged.get("thumbnail", "").startswith(("image://emby@dav%3A%2F%2F127.0.0.1%3A57342", "image://epg@dav%3A%2F%2F127.0.0.1%3A57342")):
                            ValidImage = utils.image_url_decode(FavoriteChanged["thumbnail"])
                            FolderIds = ValidImage.split("/")

                            if len(FolderIds) >= 4:
                                ServerId = FolderIds[4]

                        # get additional metadata
                        if Path in MovieOwners:
                            Servers = (ServerId,) if ServerId in utils.EmbyServers else utils.EmbyServers
                            for ServerId in Servers:
                                embydb = dbio.DBOpenRO(ServerId, "favorite_movie")
                                EmbyId, EmbyType = embydb.get_favorite_movie(KodiItemId)
                                dbio.DBCloseRO(ServerId, "favorite_movie")
                                if EmbyId:
                                    break
                        elif not EmbyId or not EmbyType:
                            if KodiItemId == -1:
                                if ValidImage:
                                    MetaIds = ValidImage.split("-")

                                    if len(MetaIds) >= 2:
                                        EmbyId = MetaIds[1] # get EmbyId by thumbnail's metadata

                                        embydb = dbio.DBOpenRO(ServerId, "Favorites change artwork (content)")
                                        EmbyType = embydb.get_contenttype_by_id(EmbyId)
                                        dbio.DBCloseRO(ServerId, "Favorites change artwork (content)")
                            else:
                                if ServerId in utils.EmbyServers:
                                    embydb = dbio.DBOpenRO(ServerId, "Favorites subcontent metadata 1")
                                    EmbyId, KodiItemIdFromDB, ImageUrlFromDB, LibraryIds = embydb.get_EmbyId_KodiId_ImageUrl_by_KodiId_EmbyType(KodiItemId, EmbyType, ContentType)
                                    dbio.DBCloseRO(ServerId, "Favorites subcontent metadata 1")
                                else:
                                    for ServerId in utils.EmbyServers:
                                        embydb = dbio.DBOpenRO(ServerId, "Favorites subcontent metadata 2")
                                        EmbyId, KodiItemIdFromDB, ImageUrlFromDB, LibraryIds = embydb.get_EmbyId_KodiId_ImageUrl_by_KodiId_EmbyType(KodiItemId, EmbyType, ContentType)
                                        dbio.DBCloseRO(ServerId, "Favorites subcontent metadata 2")

                                        if EmbyId:
                                            break
                        else:
                            embydb = dbio.DBOpenRO(ServerId, "Favorites subcontent metadata 3")
                            KodiItemIdFromDB, ImageUrlFromDB = embydb.get_KodiId_ImageUrl_by_EmbyId_EmbyType(EmbyId, EmbyType)
                            dbio.DBCloseRO(ServerId, "Favorites subcontent metadata 3")

                        if not EmbyId:
                            continue

                        if EmbyType not in utils.FavoriteTypes:
                            continue

                        if isAdded:
                            if not isPath and EmbyType == "MusicArtist":
                                ImageUrlUpdated = ImageUrlFromDB or FavoriteChanged["thumbnail"]
                                LibraryIds = common.get_Ids_MultiContent(LibraryIds)
                                KodiItemIds = common.get_Ids_MultiContent(KodiItemIdFromDB)

                                if KodiItemIds[0]:
                                    for Index, KodiItemIdAudio in enumerate(KodiItemIds[0]):
                                        if str(KodiItemId) != KodiItemIdAudio and LibraryIds[0][Index] in utils.EmbyServers[ServerId].library.LibrarySyncedContent and "Playlist" not in utils.EmbyServers[ServerId].library.LibrarySyncedContent[LibraryIds[0][Index]]: # Skip playlist subcontent, and KodiId is self
                                            utils.FavoriteQueue.put((((ImageUrlUpdated or ""), True, f"musicdb://artists/{KodiItemIdAudio}/", FavoriteChanged["title"], "window", 10502),))

                                if KodiItemIds[1]:
                                    for Index, KodiItemIdVideo in enumerate(KodiItemIds[1]):
                                        if str(KodiItemId) != KodiItemIdVideo and LibraryIds[1][Index] in utils.EmbyServers[ServerId].library.LibrarySyncedContent and "Playlist" not in utils.EmbyServers[ServerId].library.LibrarySyncedContent[LibraryIds[1][Index]]: # Skip playlist subcontent
                                            utils.FavoriteQueue.put((((ImageUrlUpdated or ""), True, f"videodb://musicvideos/artists/{KodiItemIdVideo}/", FavoriteChanged["title"], "window", 10025),))

                        else: # favorite removed
                            if not isPath:
                                # remove additional existing favorite records for linked sub-content
                                if EmbyType == "MusicArtist":
                                    KodiItemIds = KodiItemIdFromDB.split(";")

                                    if KodiItemIds[0]:
                                        KodiItemIdsAudio = KodiItemIds[0].split(",")

                                        for KodiItemIdAudio in KodiItemIdsAudio:
                                            delete_favorite(None, FavoritesCurrent, f"musicdb://artists/{KodiItemIdAudio}/")

                                    if KodiItemIds[1]:
                                        KodiItemIdsVideo = KodiItemIds[1].split(",")

                                        for KodiItemIdVideo in KodiItemIdsVideo:
                                            delete_favorite(None, FavoritesCurrent, f"videodb://musicvideos/artists/{KodiItemIdVideo}/")

                        # Update Emby favorites
                        if EmbyId:
                            utils.ItemSkipUpdate.append(str(EmbyId))
                            utils.EmbyServers[ServerId].API.favorite(EmbyId, isAdded)

def favorite_key(Favorite):
    # Kodi returns a window name even when the request used the numeric window ID.
    return Favorite["type"], get_path(Favorite)[0] or Favorite.get("window", "")

def movie_owners(Favorites):
    # A legacy Kodi versions folder and Gen's PlayMedia URL may identify the same movie.
    # Only send changes for the exact owners. Emby decides which copies share user data.
    Owners = {}
    Media = set()
    for Favorite in Favorites:
        Path, IsMedia = get_path(Favorite)
        if Path.startswith("videodb://movies/"):
            Parts = Path.partition("?")[0].rstrip("/").split("/")
            if Parts[-1] == "-2" and Parts[-2].isdecimal():
                Owners[Path] = int(Parts[-2])
        elif IsMedia and Favorite["type"] == "media":
            Media.add(Path)

    if Media:
        VideoDB = dbio.DBOpenRO("video", "favorite_movies")
        try:
            Owners.update(VideoDB.get_favorite_movie_ids(Media))
        finally:
            dbio.DBCloseRO("video", "favorite_movies")
    return Owners

def get_Favorites():
    Result = utils.SendJson("Favourites.GetFavourites", '{"properties":["windowparameter", "path", "thumbnail", "window"]}', False).get("result", {})

    if Result:
        Favorites = Result.get("favourites", [])

        if Favorites: # Favorites can be "None"
            FavoriteData = {"Favorites": Favorites, "Path": len(Favorites) * [""], "Filtered": len(Favorites) * [""], "Identity": len(Favorites) * [None], "Title": len(Favorites) * [""], "ImageUrl": len(Favorites) * [""]}

            for Index, Favorite in enumerate(Favorites):
                if 'path' in Favorite:
                    FavoriteData["Path"][Index] = Favorite['path']
                    FavoriteData["Filtered"][Index] = filter_path(Favorite['path'])
                    FavoriteData["Identity"][Index] = emby_proxy_identity(Favorite['path'])
                elif 'windowparameter' in Favorite:
                    FavoriteData["Path"][Index] = Favorite['windowparameter']
                    FavoriteData["Filtered"][Index] = filter_path(Favorite['windowparameter'])

                FavoriteData["Title"][Index] = Favorite.get('title', "")
                FavoriteData["ImageUrl"][Index] = Favorite.get('thumbnail', "")

            return FavoriteData

    return {"Favorites": [], "Path": [], "Filtered": [], "Identity": [], "Title": [], "ImageUrl": []}

def filter_path(Path):
    ProxyPrefixes = ("http://127.0.0.1:57342/", "dav://127.0.0.1:57342/")
    if Path.startswith("stack://") and Path[len("stack://"):].startswith(ProxyPrefixes):
        Parts = Path[len("stack://"):].split(" , ")
        return "stack://" + " , ".join(filter_path(Part) for Part in Parts)
    if Path.startswith(ProxyPrefixes):
        Path = Path.partition("|")[0]
    return Path.partition("?")[0]

def emby_proxy_identity(Path):
    if not Path or Path.startswith("stack://"):
        return None

    BasePath = filter_path(Path)
    if BasePath.startswith("http://127.0.0.1:57342/"):
        Rest = BasePath[len("http://127.0.0.1:57342/"):]
    elif BasePath.startswith("dav://127.0.0.1:57342/"):
        Rest = BasePath[len("dav://127.0.0.1:57342/"):]
    else:
        return None

    Parts = Rest.split("/")
    if Parts and Parts[0] == "http":
        Parts = Parts[1:]

    # Match synced audio/musicvideo proxy URLs across legacy and single-ID MetaFolders.
    if len(Parts) >= 6 and Parts[0] in ("audio", "musicvideos") and Parts[1] and Parts[2] and Parts[4]:
        return (Parts[0], Parts[1], Parts[2], Parts[4])

    return None

def get_path(Favorite):
    if Favorite:
        if "windowparameter" in Favorite:
            return Favorite["windowparameter"], False

        if "path" in Favorite:
            return Favorite["path"], True

    return "", False

def delete_favorite(Favorite, Favorites, PathCheck):
    _, _, FoundIndex, isValid = get_existing_favorite(Favorite, Favorites, PathCheck)

    if isValid and FoundIndex != -1:
        send_favorite(Favorites["Favorites"][FoundIndex])
        del Favorites["Favorites"][FoundIndex]
        del Favorites["Path"][FoundIndex]
        del Favorites["Filtered"][FoundIndex]
        if "Identity" in Favorites:
            del Favorites["Identity"][FoundIndex]
        del Favorites["Title"][FoundIndex]
        del Favorites["ImageUrl"][FoundIndex]

def get_existing_favorite(Favorite, Favorites, PathCheck):
    FoundInPath = False
    FoundInPathFiltered = False
    PathIndex = -1

    if PathCheck:
        Path = PathCheck
    else:
        Path, _ = get_path(Favorite)

    if Path:
        PathFiltered = filter_path(Path)

        if Path in Favorites["Path"]:
            FoundInPath = True
            PathIndex = Favorites["Path"].index(Path)
        elif "?mode=playlist&" not in Path and PathFiltered in Favorites["Filtered"]:
            FoundInPathFiltered = True
            PathIndex = Favorites["Filtered"].index(PathFiltered)
        else:
            Identity = emby_proxy_identity(Path)
            if Identity is not None:
                Identities = Favorites.get("Identity")
                if Identities is None:
                    Identities = [emby_proxy_identity(ExistingPath) for ExistingPath in Favorites["Path"]]
                if Identity in Identities:
                    FoundInPathFiltered = True
                    PathIndex = Identities.index(Identity)

    return FoundInPath, FoundInPathFiltered, PathIndex, bool(Path)

def send_favorite(Favorite, DuringReset=False):
    with utils.SafeLock(FavoriteUpdateLock):
        if utils.SystemShutdown and not DuringReset:
            return

        # AddFavourite toggles. A remove/add pair for a title or image edit cancels out.
        FavoriteUpdates.symmetric_difference_update((favorite_key(Favorite),))
        FavoriteTitle = Favorite["title"].replace('"', '\\"')

        if 'path' in Favorite:
            utils.SendJson("Favourites.AddFavourite", f'{{"type":"{Favorite["type"]}", "title":"{FavoriteTitle}", "thumbnail":"{Favorite["thumbnail"]}", "path":"{Favorite["path"]}"}}', False)
        else:
            utils.SendJson("Favourites.AddFavourite", f'{{"type":"{Favorite["type"]}", "title":"{FavoriteTitle}", "thumbnail":"{Favorite["thumbnail"]}", "windowparameter":"{Favorite["windowparameter"]}", "window":"{Favorite["window"]}"}}', False)

def emby_change_Favorite(): # Threaded / queued

    while True:
        utils.sleep(0.5)
        Favorites = utils.FavoriteQueue.getall()

        if "QUIT" in Favorites:
            return

        if not utils.SyncFavorites:
            continue

        FavoritesCurrent = get_Favorites()

        # Filter doubles
        seen = set()
        filtered = [None] * len(Favorites)
        idx = 0

        for fav in reversed(Favorites):
            FavKey = ("movie", fav[6]) if len(fav) == 7 else emby_proxy_identity(fav[2]) or fav[2]
            if FavKey not in seen:
                seen.add(FavKey)
                filtered[idx] = fav
                idx += 1

        Favorites = filtered[:idx]

        MovieFavorites = {}
        Owners = {}
        if any(len(Favorite) == 7 for Favorite in Favorites):
            Owners = movie_owners(FavoritesCurrent["Favorites"])
            for Existing in FavoritesCurrent["Favorites"]:
                Owner = Owners.get(get_path(Existing)[0])
                if Owner is not None:
                    MovieFavorites.setdefault(Owner, []).append(Existing)

        # Updated favorites
        for Favorite in Favorites: # Favorite = (ImageUrl, IsFavorite, FullPath, Title, "media", WindowId)
            if len(Favorite) == 7: # Movie, with Kodi owner ID
                ExistingMovies = MovieFavorites.get(Favorite[6], [])
                if ExistingMovies and not Favorite[1]:
                    for Existing in ExistingMovies:
                        send_favorite(Existing)
                    continue
                if ExistingMovies and Owners.get(Favorite[2]) != Favorite[6]:
                    # The user changed the default file, or kept a Kodi versions folder.
                    continue

            FoundInPath, FoundInPathFiltered, FoundIndex, isValid = get_existing_favorite(None, FavoritesCurrent, Favorite[2])
            if len(Favorite) == 7 and FoundInPathFiltered:
                # A stripped query is not an identity. Other versions and legacy
                # folders for this owner have already been handled above.
                FoundInPathFiltered = False

            if not isValid:
                continue

            if Favorite[1]:
                if not FoundInPath and not FoundInPathFiltered: # is favorite and doesn't exist
                    if Favorite[4] == "media":
                        FavoriteNew = {"type": Favorite[4], "title": Favorite[3] , "thumbnail": Favorite[0], "path": Favorite[2]}
                    else:
                        FavoriteNew = {"type": Favorite[4], "title": Favorite[3] , "thumbnail": Favorite[0], "windowparameter": Favorite[2], "window": Favorite[5]}

                    send_favorite(FavoriteNew)
                else: # if favorite exists but title, artwork or migrated proxy path has changed
                    ExistingFav = FavoritesCurrent["Favorites"][FoundIndex]
                    PathMigrated = Favorite[4] == "media" and emby_proxy_identity(Favorite[2]) is not None and ExistingFav.get("path") != Favorite[2]
                    if ExistingFav["title"] != Favorite[3] or ExistingFav["thumbnail"] != Favorite[0] or PathMigrated:
                        send_favorite(ExistingFav) # remove existing favorite record

                        if Favorite[4] == "media":
                            FavoriteNew = {"type": ExistingFav['type'], "title": Favorite[3] , "thumbnail": Favorite[0], "path": Favorite[2] if PathMigrated else ExistingFav['path']}
                        else:
                            FavoriteNew = {"type": ExistingFav['type'], "title": Favorite[3] , "thumbnail": Favorite[0], "windowparameter": ExistingFav['windowparameter'], "window": ExistingFav['window']}

                        send_favorite(FavoriteNew)
                        FavoritesCurrent["Favorites"][FoundIndex] = FavoriteNew
                        NewPath = FavoriteNew.get("path", FavoriteNew.get("windowparameter", ""))
                        FavoritesCurrent["Path"][FoundIndex] = NewPath
                        FavoritesCurrent["Filtered"][FoundIndex] = filter_path(NewPath)
                        if "Identity" in FavoritesCurrent:
                            FavoritesCurrent["Identity"][FoundIndex] = emby_proxy_identity(NewPath)
                        FavoritesCurrent["Title"][FoundIndex] = Favorite[3]
                        FavoritesCurrent["ImageUrl"][FoundIndex] = Favorite[0]

                    ProxyIdentity = emby_proxy_identity(Favorite[2])
                    if ProxyIdentity is not None:
                        Identities = FavoritesCurrent.get("Identity")
                        if Identities is None:
                            Identities = [emby_proxy_identity(ExistingPath) for ExistingPath in FavoritesCurrent["Path"]]
                        for DupIndex in range(len(Identities) - 1, -1, -1):
                            if DupIndex != FoundIndex and Identities[DupIndex] == ProxyIdentity:
                                send_favorite(FavoritesCurrent["Favorites"][DupIndex])
                                del FavoritesCurrent["Favorites"][DupIndex]
                                del FavoritesCurrent["Path"][DupIndex]
                                del FavoritesCurrent["Filtered"][DupIndex]
                                if "Identity" in FavoritesCurrent:
                                    del FavoritesCurrent["Identity"][DupIndex]
                                del FavoritesCurrent["Title"][DupIndex]
                                del FavoritesCurrent["ImageUrl"][DupIndex]
                                if DupIndex < FoundIndex:
                                    FoundIndex -= 1
            else:
                while FoundInPath or FoundInPathFiltered: # is not favorite and exist
                    delete_favorite(None, FavoritesCurrent, Favorite[2])
                    if emby_proxy_identity(Favorite[2]) is None:
                        break
                    FoundInPath, FoundInPathFiltered, FoundIndex, _ = get_existing_favorite(None, FavoritesCurrent, Favorite[2])

def clear_reset_favorites(ServerIds):
    Favorites = get_Favorites()
    Mapped = {}
    NativePaths = (
        ("videodb://tvshows/titles/", "Series", "video"),
        ("videodb://movies/sets/", "BoxSet", "video"),
        ("videodb://musicvideos/artists/", "MusicArtist", "video"),
        ("musicdb://artists/", "MusicArtist", "music"),
        ("musicdb://albums/", "MusicAlbum", "music"),
    )

    for Favorite, Path, Image in zip(Favorites["Favorites"], Favorites["Path"], Favorites["ImageUrl"]):
        Path = filter_path(Path)
        if (Path.startswith((utils.ProxyBaseUrl, "stack://" + utils.ProxyBaseUrl, "plugin://plugin.service.emby-next-gen/", "library://video/emby_", "library://music/emby_"))
                or Image.startswith((utils.ProxyBaseUrl, "image://emby@dav%3A%2F%2F127.0.0.1%3A57342", "image://epg@dav%3A%2F%2F127.0.0.1%3A57342"))
                or (Path.startswith((utils.PlaylistPathMusic, utils.PlaylistPathVideo)) and utils.is_emby_playlist(Path.rsplit("/", 1)[-1]))):
            send_favorite({**Favorite, "thumbnail": Image}, DuringReset=True)
            continue

        for Prefix, EmbyType, ContentType in NativePaths:
            if Path.startswith(Prefix):
                KodiId = Path[len(Prefix):].split("/", 1)[0]
                if KodiId.isdecimal():
                    Mapped[Path] = (KodiId, EmbyType, ContentType, {**Favorite, "thumbnail": Image})
                break

    # Native Kodi URLs for Gen albums, artists, series and sets can lack an Emby thumbnail.
    for ServerId in ServerIds:
        if not Mapped:
            break

        try:
            EmbyDB = dbio.DBOpenRO(ServerId, "reset_favorites")
            try:
                for Path, (KodiId, EmbyType, ContentType, Favorite) in list(Mapped.items()):
                    if EmbyDB.get_EmbyId_KodiId_ImageUrl_by_KodiId_EmbyType(KodiId, EmbyType, ContentType)[0]:
                        send_favorite(Favorite, DuringReset=True)
                        del Mapped[Path]
            finally:
                dbio.DBCloseRO(ServerId, "reset_favorites")
        except sqlite3.DatabaseError as Error:
            xbmc.log(f"EMBY.hooks.favorites: Cannot identify native favorites from {ServerId}: {Error}", xbmc.LOGWARNING)


def set_Favorites(Enabled):
    if not Enabled:
        FavoritesCurrent = get_Favorites()

        for Index, ImageUrl in enumerate(FavoritesCurrent["ImageUrl"]):
            if ImageUrl.startswith("http://127.0.0.1:57342/") or ImageUrl.startswith("dav://127.0.0.1:57342/") or ImageUrl.startswith("image://emby@dav%3A%2F%2F127.0.0.1%3A57342") or ImageUrl.startswith("image://epg@dav%3A%2F%2F127.0.0.1%3A57342"):
                send_favorite(FavoritesCurrent["Favorites"][Index])
    else:
        for EmbyServer in list(utils.EmbyServers.values()):
            update_Audio(EmbyServer.library)
            update_MusicAlbum(EmbyServer.library)
            update_Video(EmbyServer.library)
            update_MusicVideo(EmbyServer.library)
            update_Movie(EmbyServer.library)
            update_Episode(EmbyServer.library)
            update_Series(EmbyServer.library)
            update_Season(EmbyServer.library)
            update_Playlist(EmbyServer.library)
            update_BoxSet(EmbyServer.library)
            update_MusicArtist(EmbyServer.library)

def update_Audio(Library):
    embydb = dbio.DBOpenRO(Library.ServerData['ServerId'], "update_Audio")
    AudioInfos = embydb.get_FavoriteInfos("Audio") # EmbyFavourite, KodiId, EmbyId
    dbio.DBCloseRO(Library.ServerData['ServerId'], "update_Audio")
    SQLs = {"music": dbio.DBOpenRO("music", "update_Audio")}
    utils.create_ProgressBar("update_Audio", utils.Translate(33199), utils.Translate(33844))
    AudioObject = audio.Audio(Library, SQLs)
    RecordsPercent = len(AudioInfos) / 100

    for Index, AudioInfo in enumerate(AudioInfos, 1):
        if AudioInfo[0]:
            AudioObject.set_favorite(AudioInfo[0], {"KodiItemId": AudioInfo[1], "Id": AudioInfo[2], "LibraryIds": AudioInfo[3]})

        utils.update_ProgressBar("update_Audio", Index / RecordsPercent, utils.Translate(33844), str(AudioInfo[1]))

    del AudioObject
    dbio.DBCloseRO("music", "update_Audio")
    utils.close_ProgressBar("update_Audio")

def update_MusicAlbum(Library):
    embydb = dbio.DBOpenRO(Library.ServerData['ServerId'], "update_MusicAlbum")
    MusicAlbumInfos = embydb.get_FavoriteInfos("MusicAlbum") # EmbyFavourite, KodiId, EmbyId
    dbio.DBCloseRO(Library.ServerData['ServerId'], "update_MusicAlbum")
    SQLs = {"music": dbio.DBOpenRO("music", "update_MusicAlbum")}
    utils.create_ProgressBar("update_MusicAlbum", utils.Translate(33199), utils.Translate(33845))
    MusicAlbumObject = musicalbum.MusicAlbum(Library, SQLs)
    RecordsPercent = len(MusicAlbumInfos) / 100

    for Index, MusicAlbumInfo in enumerate(MusicAlbumInfos, 1):
        if MusicAlbumInfo[0]:
            MusicAlbumObject.set_favorite(MusicAlbumInfo[0], {"KodiItemId": MusicAlbumInfo[1], "Id": MusicAlbumInfo[2], "LibraryIds": MusicAlbumInfo[3]})

        utils.update_ProgressBar("update_MusicAlbum", Index / RecordsPercent, utils.Translate(33845), str(MusicAlbumInfo[1]))

    del MusicAlbumObject
    dbio.DBCloseRO("music", "update_MusicAlbum")
    utils.close_ProgressBar("update_MusicAlbum")

def update_Video(Library):
    embydb = dbio.DBOpenRO(Library.ServerData['ServerId'], "update_Video")
    VideoInfos = embydb.get_FavoriteInfos("Video") # EmbyFavourite, KodiId, KodiFileId, EmbyId
    dbio.DBCloseRO(Library.ServerData['ServerId'], "update_Video")
    SQLs = {"video": dbio.DBOpenRO("video", "update_Video")}
    utils.create_ProgressBar("update_Video", utils.Translate(33199), utils.Translate(33846))
    VideoObject = videos.Videos(Library, SQLs)
    RecordsPercent = len(VideoInfos) / 100

    for Index, VideoInfo in enumerate(VideoInfos, 1):
        if VideoInfo[0]:
            VideoObject.set_favorite(VideoInfo[0], {"KodiItemId": VideoInfo[1], "Id": VideoInfo[3], "KodiFileId": VideoInfo[2]})

        utils.update_ProgressBar("update_Video", Index / RecordsPercent, utils.Translate(33846), str(VideoInfo[1]))

    del VideoObject
    dbio.DBCloseRO("video", "update_Video")
    utils.close_ProgressBar("update_Video")

def update_MusicVideo(Library):
    embydb = dbio.DBOpenRO(Library.ServerData['ServerId'], "update_MusicVideo")
    MusicVideoInfos = embydb.get_FavoriteInfos("MusicVideo") # EmbyFavourite, KodiId, KodiFileId, EmbyId
    dbio.DBCloseRO(Library.ServerData['ServerId'], "update_MusicVideo")
    SQLs = {"video": dbio.DBOpenRO("video", "update_MusicVideo")}

    utils.create_ProgressBar("update_MusicVideo", utils.Translate(33199), utils.Translate(33847))
    MusicVideoObject = musicvideo.MusicVideo(Library, SQLs)
    RecordsPercent = len(MusicVideoInfos) / 100

    for Index, MusicVideoInfo in enumerate(MusicVideoInfos, 1):
        if MusicVideoInfo[0]:
            MusicVideoObject.set_favorite(MusicVideoInfo[0], {"KodiItemId": MusicVideoInfo[1], "Id": MusicVideoInfo[3], "KodiFileId": MusicVideoInfo[2], "LibraryIds": MusicVideoInfo[4]})

        utils.update_ProgressBar("update_MusicVideo", Index / RecordsPercent, utils.Translate(33847), str(MusicVideoInfo[1]))

    del MusicVideoObject
    dbio.DBCloseRO("video", "update_MusicVideo")
    utils.close_ProgressBar("update_MusicVideo")

def update_BoxSet(Library):
    embydb = dbio.DBOpenRO(Library.ServerData['ServerId'], "update_BoxSet")
    BoxSetInfos = embydb.get_FavoriteInfos("BoxSet") # EmbyFavourite, KodiId, EmbyId
    dbio.DBCloseRO(Library.ServerData['ServerId'], "update_BoxSet")
    SQLs = {"video": dbio.DBOpenRO("video", "update_BoxSet")}
    utils.create_ProgressBar("update_BoxSet", utils.Translate(33199), utils.Translate(33848))
    BoxSetObject = boxsets.BoxSets(Library, SQLs)
    RecordsPercent = len(BoxSetInfos) / 100

    for Index, BoxSetInfo in enumerate(BoxSetInfos, 1):
        if BoxSetInfo[0]:
            BoxSetObject.set_favorite(BoxSetInfo[0], {"KodiItemId": BoxSetInfo[1], "Id": BoxSetInfo[2]})

        utils.update_ProgressBar("update_BoxSet", Index / RecordsPercent, utils.Translate(33848), str(BoxSetInfo[1]))

    del BoxSetObject
    dbio.DBCloseRO("video", "update_BoxSet")
    utils.close_ProgressBar("update_BoxSet")

def update_Series(Library):
    embydb = dbio.DBOpenRO(Library.ServerData['ServerId'], "update_Series")
    SeriesInfos = embydb.get_FavoriteInfos("Series") # EmbyFavourite, KodiId, EmbyId
    dbio.DBCloseRO(Library.ServerData['ServerId'], "update_Series")
    SQLs = {"video": dbio.DBOpenRO("video", "update_Series")}
    utils.create_ProgressBar("update_Series", utils.Translate(33199), utils.Translate(33849))
    SeriesObject = series.Series(Library, SQLs)
    RecordsPercent = len(SeriesInfos) / 100

    for Index, SeriesInfo in enumerate(SeriesInfos, 1):
        if SeriesInfo[0]:
            SeriesObject.set_favorite(SeriesInfo[0], {"KodiItemId": SeriesInfo[1], "Id": SeriesInfo[2]})

        utils.update_ProgressBar("update_Series", Index / RecordsPercent, utils.Translate(33849), str(SeriesInfo[1]))

    del SeriesObject
    dbio.DBCloseRO("video", "update_Series")
    utils.close_ProgressBar("update_Series")

def update_Season(Library):
    embydb = dbio.DBOpenRO(Library.ServerData['ServerId'], "update_Season")
    SeasonInfos = embydb.get_FavoriteInfos("Season") # EmbyFavourite, KodiId, KodiParentId, EmbyId
    dbio.DBCloseRO(Library.ServerData['ServerId'], "update_Season")
    SQLs = {"video": dbio.DBOpenRO("video", "update_Season")}
    utils.create_ProgressBar("update_Season", utils.Translate(33199), utils.Translate(33850))
    SeasonObject = season.Season(Library, SQLs)
    RecordsPercent = len(SeasonInfos) / 100

    for Index, SeasonInfo in enumerate(SeasonInfos, 1):
        if SeasonInfo[0]:
            SeasonObject.set_favorite(SeasonInfo[0], {"KodiItemId": SeasonInfo[1], "Id": SeasonInfo[3], "KodiParentId": SeasonInfo[2]})

        utils.update_ProgressBar("update_Season", Index / RecordsPercent, utils.Translate(33850), str(SeasonInfo[1]))

    del SeasonObject
    dbio.DBCloseRO("video", "update_Season")
    utils.close_ProgressBar("update_Season")

def update_Playlist(Library):
    embydb = dbio.DBOpenRO(Library.ServerData['ServerId'], "update_Playlist")
    Playlists = embydb.get_Records_by_EmbyType("Playlist")
    dbio.DBCloseRO(Library.ServerData['ServerId'], "update_Playlist")
    utils.create_ProgressBar("update_Playlist", utils.Translate(33199), utils.Translate(33851))
    PlaylistObject = playlist.Playlist(Library, {})
    RecordsPercent = len(Playlists) / 100

    for Index, (ItemId, KodiId, IsFavorite, Artwork, LinkedIds, Name) in enumerate(Playlists, 1):
        if IsFavorite:
            PlaylistObject.set_favorite(True, {"Id": ItemId, "KodiItemId": KodiId, "EmbyLinkedId": LinkedIds,
                                               "Name": Name, "KodiArtwork": {"favourite": Artwork or ""}})

        utils.update_ProgressBar("update_Playlist", Index / RecordsPercent, utils.Translate(33851), str(KodiId))

    del PlaylistObject
    utils.close_ProgressBar("update_Playlist")

def update_Episode(Library):
    embydb = dbio.DBOpenRO(Library.ServerData['ServerId'], "update_Episode")
    EpisodeInfos = embydb.get_FavoriteInfos("Episode") # EmbyFavourite, KodiId, KodiFileId, EmbyId
    dbio.DBCloseRO(Library.ServerData['ServerId'], "update_Episode")
    SQLs = {"video": dbio.DBOpenRO("video", "update_Episode")}
    utils.create_ProgressBar("update_Episode", utils.Translate(33199), utils.Translate(33852))
    EpisodeObject = episode.Episode(Library, SQLs)
    RecordsPercent = len(EpisodeInfos) / 100

    for Index, EpisodeInfo in enumerate(EpisodeInfos, 1):
        if EpisodeInfo[0]:
            EpisodeObject.set_favorite(EpisodeInfo[0], {"KodiItemId": EpisodeInfo[1], "Id": EpisodeInfo[3], "KodiFileId": EpisodeInfo[2]})

        utils.update_ProgressBar("update_Episode", Index / RecordsPercent, utils.Translate(33852), str(EpisodeInfo[1]))

    del EpisodeObject
    dbio.DBCloseRO("video", "update_Episode")
    utils.close_ProgressBar("update_Episode")

def update_Movie(Library):
    embydb = dbio.DBOpenRO(Library.ServerData['ServerId'], "update_Movie")
    MoviesInfos = embydb.get_FavoriteInfos("Movie") # EmbyFavourite, KodiId, KodiFileId, EmbyId
    dbio.DBCloseRO(Library.ServerData['ServerId'], "update_Movie")
    SQLs = {"video": dbio.DBOpenRO("video", "update_Movie")}
    utils.create_ProgressBar("update_Movie", utils.Translate(33199), utils.Translate(33853))
    MovieObject = movies.Movies(Library, SQLs)
    RecordsPercent = len(MoviesInfos) / 100

    for Index, MovieInfo in enumerate(MoviesInfos, 1):
        if MovieInfo[0]:
            MovieObject.set_favorite(MovieInfo[0], {"KodiItemId": MovieInfo[1], "Id": MovieInfo[3], "KodiFileId": MovieInfo[2]})

        utils.update_ProgressBar("update_Movie", Index / RecordsPercent, utils.Translate(33853), str(MovieInfo[1]))

    del MovieObject
    dbio.DBCloseRO("video", "update_Movie")
    utils.close_ProgressBar("update_Movie")


def update_MusicArtist(Library):
    embydb = dbio.DBOpenRO(Library.ServerData['ServerId'], "update_MusicArtist")
    MusicArtistInfos = embydb.get_FavoriteInfos("MusicArtist") # EmbyFavourite, KodiId, EmbyId
    dbio.DBCloseRO(Library.ServerData['ServerId'], "update_MusicArtist")
    SQLs = {"music": dbio.DBOpenRO("music", "update_MusicArtist"), "video": dbio.DBOpenRO("video", "update_MusicArtist")}
    utils.create_ProgressBar("update_MusicArtist", utils.Translate(33199), utils.Translate(33859))
    MusicArtistObject = musicartist.MusicArtist(Library, SQLs)
    RecordsPercent = len(MusicArtistInfos) / 100

    for Index, MusicArtistInfo in enumerate(MusicArtistInfos, 1):
        if MusicArtistInfo[0]:
            MusicArtistObject.set_favorite(MusicArtistInfo[0], {"KodiItemId": MusicArtistInfo[1], "Id": MusicArtistInfo[2], "LibraryIds": MusicArtistInfo[3]})

        utils.update_ProgressBar("update_MusicArtist", Index / RecordsPercent, utils.Translate(33859), str(MusicArtistInfo[1]))

    dbio.DBCloseRO("music", "update_MusicArtist")
    dbio.DBCloseRO("video", "update_MusicArtist")
    del MusicArtistObject
    utils.close_ProgressBar("update_MusicArtist")
