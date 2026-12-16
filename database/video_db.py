import xbmc
from helper import utils
from . import common_db

if utils.DatabaseFiles["video-version"] >= 135:
    VideoversionTypes = {"regular": 1, "special": 2}
else:
    VideoversionTypes = {"regular": 0, "special": 1}

SeasonPlot = utils.DatabaseFiles["video-version"] >= 145


class VideoDatabase:
    _UNCHANGED = object()
    BULK_DROP_NATIVE_INDEXES = (
        "ix_files",
        "ix_uniqueid1",
        "ix_uniqueid2",
        "ix_rating",
        "ix_episode_season_episode",
        "ix_episode_bookmark",
        "ix_episode_show1",
        "ix_episode_show2",
        "ix_actor_link_3",
        "ix_director_link_3",
        "ix_writer_link_3",
    )

    def __init__(self, cursor):
        self.cursor = cursor
        self.common_db = common_db.CommonDatabase(cursor)

    def _next_id(self, Table, Column):
        NextIds = self.__dict__.setdefault("_NextIds", {})
        Key = (Table, Column)
        NextId = NextIds.get(Key)
        if NextId is None:
            self.cursor.execute(f"SELECT coalesce(max({Column}), 0) FROM {Table}")
            NextId = self.cursor.fetchone()[0]
        NextId += 1
        NextIds[Key] = NextId
        return NextId

    def _invalidate_cache(self, CacheName):
        Cache = self.__dict__.get(CacheName)
        if Cache:
            Cache.clear()
        if CacheName == "_PathIds":
            self._FreshPathTable = False

    def get_existing_similar_ids(self, KodiType, KodiIds):
        Table, Column = {"movie": ("movie", "idMovie"), "tvshow": ("tvshow", "idShow")}[KodiType]
        if not KodiIds:
            return set()
        self.cursor.execute(f"SELECT {Column} FROM {Table} WHERE {Column} IN ({','.join('?' for _ in KodiIds)})", tuple(KodiIds))
        return {Row[0] for Row in self.cursor.fetchall()}

    def drop_bulk_native_indexes(self):
        if not self.__dict__.get("_FreshPathTable"):
            return
        try:
            Dropped = self.__dict__.setdefault("_DroppedNativeIndexes", {})
            Placeholders = ",".join("?" for _ in self.BULK_DROP_NATIVE_INDEXES)
            self.cursor.execute(
                f"SELECT name, sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL AND name IN ({Placeholders})",
                self.BULK_DROP_NATIVE_INDEXES,
            )
            for Name, Sql in self.cursor.fetchall():
                if Sql.lstrip().upper().startswith("CREATE UNIQUE"):
                    continue
                self.cursor.execute(f"DROP INDEX IF EXISTS {Name}")
                Dropped[Name] = Sql
        except Exception as Error:
            xbmc.log(f"EMBY.database.video_db: Database drop native index error: {Error}", xbmc.LOGERROR)

    def restore_native_indexes(self, Names=None):
        Dropped = self.__dict__.get("_DroppedNativeIndexes")
        if not Dropped:
            return
        Targets = tuple(Names) if Names else tuple(Dropped)
        for Name in Targets:
            Sql = Dropped.get(Name)
            if Sql:
                self.cursor.execute(Sql)
                Dropped.pop(Name, None)

    def add_Index(self):
        try: # xbox issue
            SchemaVersion = self.cursor.execute("PRAGMA schema_version").fetchone()[0]
            self.restore_native_indexes()
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_files_strFilename on files (strFilename)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_files_dateAdded on files (dateAdded)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_files_lastPlayed on files (lastPlayed)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_files_playCount on files (playCount)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_bookmark_type on bookmark (type)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_bookmark_timeInSeconds on bookmark (timeInSeconds)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_rating_rating on rating (rating)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_episode_c12 on episode (c12)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_episode_idShow_idFile_c12 on episode (idShow, idFile, c12)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_genre_link_genre_id_media_id_media_type ON genre_link(genre_id, media_id, media_type)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_movie_idSet on movie (idSet)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_videoversion_media_type on videoversion (media_type)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_videoversiontype_name_itemType ON videoversiontype(name, itemType)")
            if self.cursor.execute("PRAGMA schema_version").fetchone()[0] != SchemaVersion:
                AnalyzeBulkIndexes = getattr(self, "_AnalyzeBulkIndexes", None)
                if AnalyzeBulkIndexes is None:
                    self.cursor.execute("ANALYZE")
                else:
                    AnalyzeBulkIndexes(self.cursor)
                self.cursor.connection.commit()
                self.cursor.execute("BEGIN IMMEDIATE TRANSACTION")
        except Exception as Error:
            xbmc.log(f"EMBY.database.video_db: Database add index error: {Error}", xbmc.LOGERROR)

    def delete_Index(self):
        try: # xbox issue
            self.cursor.execute("DROP INDEX IF EXISTS idx_files_strFilename")
            self.cursor.execute("DROP INDEX IF EXISTS idx_files_dateAdded")
            self.cursor.execute("DROP INDEX IF EXISTS idx_files_lastPlayed")
            self.cursor.execute("DROP INDEX IF EXISTS idx_files_playCount")
            self.cursor.execute("DROP INDEX IF EXISTS idx_bookmark_type")
            self.cursor.execute("DROP INDEX IF EXISTS idx_bookmark_timeInSeconds")
            self.cursor.execute("DROP INDEX IF EXISTS idx_rating_rating")
            self.cursor.execute("DROP INDEX IF EXISTS idx_episode_c12")
            self.cursor.execute("DROP INDEX IF EXISTS idx_episode_idShow_idFile_c12")
            self.cursor.execute("DROP INDEX IF EXISTS idx_genre_link_genre_id_media_id_media_type")
            self.cursor.execute("DROP INDEX IF EXISTS idx_movie_idSet")
            self.cursor.execute("DROP INDEX IF EXISTS idx_videoversion_media_type")
        except Exception as Error:
            xbmc.log(f"EMBY.database.video_db: Database delete index error: {Error}", xbmc.LOGERROR)

    # playcount
    def get_playcount(self, KodiItemId, ContentType):
        if ContentType == "movie":
            self.cursor.execute("SELECT idFile FROM movie WHERE idMovie = ?", (KodiItemId,))
        elif ContentType == "musicvideo":
            self.cursor.execute("SELECT idFile FROM musicvideo WHERE idMVideo = ?", (KodiItemId,))
        elif ContentType == "episode":
            self.cursor.execute("SELECT idFile FROM episode WHERE idEpisode = ?", (KodiItemId,))
        else:
            return 0

        KodiFileId = self.cursor.fetchone()

        if KodiFileId:
            self.cursor.execute("SELECT playCount FROM files WHERE idFile = ?", (KodiFileId[0],))
            KodiPlayCount = self.cursor.fetchone()

            if KodiPlayCount and KodiPlayCount[0]:
                return KodiPlayCount[0]

        return 0

    def get_favorite_movie_ids(self, Paths):
        # Use the native path/file indexes. A movie can have several files and its default can change.
        Rows = []
        FullNames = []
        Owners = {}
        for Path in Paths:
            if Path.startswith(("stack://", "plugin://")):
                FullNames.append(Path)
                continue
            Base, Separator, Options = Path.partition("|")
            # A direct HTTP filename includes its opaque query, which can contain slashes.
            Address = Base.partition("?")[0].partition("#")[0] if Base.startswith(("http://", "https://")) else Base
            Split = max(Address.rfind("/"), Address.rfind("\\")) + 1
            Rows.append((Base[:Split] + Separator + Options, Base[Split:], Path))

        for Start in range(0, len(Rows), 250):
            Batch = Rows[Start:Start + 250]
            Values = ",".join(["(?,?,?)"] * len(Batch))
            self.cursor.execute(f"""WITH targets(folder, filename, url) AS (VALUES {Values})
                SELECT targets.url, MIN(v.idMedia) FROM targets
                JOIN path p ON p.strPath = targets.folder
                JOIN files f ON f.idPath = p.idPath AND f.strFilename = targets.filename
                JOIN videoversion v ON v.idFile = f.idFile
                WHERE v.media_type = 'movie' AND v.itemType = ?
                GROUP BY targets.url HAVING MIN(v.idMedia) = MAX(v.idMedia)""",
                [Value for Row in Batch for Value in Row] + [VideoversionTypes["regular"]])
            Owners.update(self.cursor)
        for Start in range(0, len(FullNames), 250):
            Batch = FullNames[Start:Start + 250]
            Placeholders = ",".join("?" * len(Batch))
            self.cursor.execute(f"""SELECT f.strFilename, MIN(v.idMedia) FROM files f
                JOIN videoversion v USING(idFile) WHERE f.strFilename IN ({Placeholders})
                AND v.media_type = 'movie' AND v.itemType = ?
                GROUP BY f.strFilename HAVING MIN(v.idMedia) = MAX(v.idMedia)""", (*Batch, VideoversionTypes["regular"]))
            Owners.update(self.cursor)
        return Owners

    # Favorite for content
    def get_favoriteData(self, KodiFileId, KodiItemId, ContentType):
        Image = ""

        if ContentType == "set":
            self.cursor.execute("SELECT strSet FROM sets WHERE idSet = ?", (KodiItemId,))
            DataSet = self.cursor.fetchone()

            if DataSet:
                for ImageId in ("poster", "thumb"):
                    self.cursor.execute("SELECT url FROM art WHERE media_id = ? AND media_type = ? AND type = ?", (KodiItemId, "set", ImageId))
                    ArtworkData = self.cursor.fetchone()

                    if ArtworkData:
                        Image = ArtworkData[0]
                        break

                return "", Image, DataSet[0]

            return "", "", ""

        if ContentType == "movie":
            self.cursor.execute("SELECT idMedia FROM videoversion WHERE idFile = ? AND media_type = ?", (KodiFileId, "movie"))
            DataVideoversion = self.cursor.fetchone()

            if DataVideoversion:
                self.cursor.execute("SELECT idFile FROM movie WHERE idMovie = ?", (DataVideoversion[0],))
                DataMovie = self.cursor.fetchone()

                if DataMovie:
                    KodiFileId = DataMovie[0]
                else:
                    return "", "", ""
        elif ContentType not in ("episode", "musicvideo"):
            return "", "", ""

        self.cursor.execute("SELECT idPath, strFilename FROM files WHERE idFile = ?", (KodiFileId,))
        DataFile = self.cursor.fetchone()

        if DataFile:
            self.cursor.execute("SELECT strPath FROM path WHERE idPath = ?", (DataFile[0],))
            DataPath = self.cursor.fetchone()

            if DataPath:
                if ContentType == "movie":
                    self.cursor.execute("SELECT c00, idMovie FROM movie WHERE idFile = ?", (KodiFileId,))
                elif ContentType == "musicvideo":
                    self.cursor.execute("SELECT c00, idMVideo FROM musicvideo WHERE idFile = ?", (KodiFileId,))
                elif ContentType == "episode":
                    self.cursor.execute("SELECT c00, idEpisode FROM episode WHERE idFile = ?", (KodiFileId,))
                else:
                    return "", "", ""

                ItemData = self.cursor.fetchone()

                if ItemData:
                    for ImageId in ("poster", "thumb"):
                        self.cursor.execute("SELECT url FROM art WHERE media_id = ? AND media_type = ? AND type = ?", (ItemData[1], ContentType, ImageId))
                        ArtworkData = self.cursor.fetchone()

                        if ArtworkData:
                            Image = ArtworkData[0]
                            break

                    return common_db.join_media_path(DataPath[0], DataFile[1]), Image, ItemData[0]

        return "", "", ""

    # Favorite for subcontent
    def get_FavoriteSubcontent(self, KodiItemId, ContentType):
        Image = ""

        if ContentType == "tvshow":
            self.cursor.execute("SELECT c00 FROM tvshow WHERE idShow = ?", (KodiItemId,))
        else:
            self.cursor.execute("SELECT name, season, idShow FROM seasons WHERE idSeason = ?", (KodiItemId,))

        ItemData = self.cursor.fetchone()

        if ItemData:
            Name = ItemData[0]

            if ContentType == "season":
                self.cursor.execute("SELECT c00 FROM tvshow WHERE idShow = ?", (ItemData[2],))
                TVShowData = self.cursor.fetchone()

                if TVShowData:
                    Name = f"{TVShowData[0]} - {Name}"

            for ImageId in ("poster", "thumb"):
                self.cursor.execute("SELECT url FROM art WHERE media_id = ? AND media_type = ? AND type = ?", (KodiItemId, ContentType, ImageId))
                ArtworkData = self.cursor.fetchone()

                if ArtworkData:
                    Image = ArtworkData[0]
                    break

            if ContentType == "tvshow":
                return Image, Name, -1

            return Image, Name, ItemData[1]

        return "", "", -1

    # movies
    def get_setId(self, KodiId):
        self.cursor.execute("SELECT idSet FROM movie WHERE idMovie = ?", (KodiId,))
        SetInfo = self.cursor.fetchone()

        if SetInfo:
            return SetInfo[0]

        return 0


    def add_movie(self, KodiItemId, KodiFileId, Name, Overview, ShortOverview, Tagline, RatingId, Writers, Poster, Unique, SortName, RunTimeTicks, OfficialRating, Genre, Directors, OriginalTitle, Studio, Trailer, KodiFanart, ProductionLocation, KodiFullPath, KodiPathId, PremiereDate, Filename, DateCreated, idSet, KodiStackedFilename, VersionName):
        self.cursor.execute("INSERT INTO movie (idMovie, idFile, c00, c01, c02, c03, c05, c06, c08, c09, c10, c11, c12, c14, c15, c16, c18, c19, c20, c21, c22, c23, premiered, idSet) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (KodiItemId, KodiFileId, Name, Overview, ShortOverview, Tagline, RatingId, Writers, Poster, Unique, SortName, RunTimeTicks, OfficialRating, Genre, Directors, OriginalTitle, Studio, Trailer, KodiFanart, ProductionLocation, KodiFullPath, KodiPathId, PremiereDate, idSet))
        self.add_file(KodiPathId, Filename, DateCreated, KodiFileId, KodiStackedFilename)
        VideoVersionTypeId = self.get_add_videoversiontype(VersionName, "regular")
        self.cursor.execute("INSERT OR IGNORE INTO videoversion(idFile, idMedia, media_type, itemType, idType) VALUES (?, ?, ?, ?, ?)", (KodiFileId, KodiItemId, "movie", VideoversionTypes["regular"], VideoVersionTypeId))

    def add_movie_version(self, KodiItemId, KodiFileId, KodiPathId, Filename, DateCreated, KodiStackedFilename, VersionName, KodiType, ContentType):
        self.add_file(KodiPathId, Filename, DateCreated, KodiFileId, KodiStackedFilename)
        VideoVersionTypeId = self.get_add_videoversiontype(VersionName, ContentType)
        self.cursor.execute("INSERT OR IGNORE INTO videoversion(idFile, idMedia, media_type, itemType, idType) VALUES (?, ?, ?, ?, ?)", (KodiFileId, KodiItemId, KodiType, VideoversionTypes[ContentType], VideoVersionTypeId))

    def update_movie(self, KodiItemId, KodiFileId, Name, Overview, ShortOverview, Tagline, RatingId, Writers, Poster, Unique, SortName, RunTimeTicks, OfficialRating, Genre, Directors, OriginalTitle, Studio, Trailer, KodiFanart, ProductionLocation, PremiereDate, idSet, Filename, KodiStackedFilename, DateCreated, VersionName, KodiPathId, Path, KodiFullPath, PreserveVersions=False):
        self.cursor.execute("UPDATE movie SET c00 = ?, c01 = ?, c02 = ?, c03 = ?, c05 = ?, c06 = ?, c08 = ?, c09 = ?, c10 = ?, c11 = ?, c12 = ?, c14 = ?, c15 = ?, c16 = ?, c18 = ?, c19 = ?, c20 = ?, c21 = ?, c22 = CASE WHEN ? THEN c22 ELSE ? END, c23 = CASE WHEN ? THEN c23 ELSE ? END, premiered = ?, idSet = CASE WHEN ? THEN idSet ELSE COALESCE(?, (SELECT sets.idSet FROM sets WHERE sets.idSet = movie.idSet)) END WHERE idMovie = ?", (Name, Overview, ShortOverview, Tagline, RatingId, Writers, Poster, Unique, SortName, RunTimeTicks, OfficialRating, Genre, Directors, OriginalTitle, Studio, Trailer, KodiFanart, ProductionLocation, PreserveVersions, KodiFullPath, PreserveVersions, KodiPathId, PremiereDate, PreserveVersions, idSet, KodiItemId))
        self.update_file(KodiFileId, DateCreated, Filename, KodiStackedFilename)
        self.cursor.execute("DELETE FROM movielinktvshow WHERE idMovie = ?", (KodiItemId,))
        self.cursor.execute("UPDATE path SET strPath = ? WHERE idPath = ?", (Path, KodiPathId))
        self._invalidate_cache("_PathIds")

        # update videoversions
        VideoVersionTypeId = self.get_add_videoversiontype(VersionName, "regular")
        self.cursor.execute("UPDATE videoversion SET idType = ? WHERE idFile = ? AND idMedia = ? AND media_type = ? AND itemType = ?", (VideoVersionTypeId, KodiFileId, KodiItemId, "movie", VideoversionTypes["regular"]))

    def get_episode_file(self, KodiItemId):
        self.cursor.execute("SELECT files.idFile, files.idPath FROM episode JOIN files USING(idFile) WHERE idEpisode = ?",
                            (KodiItemId,))
        return self.cursor.fetchone()

    def get_movieversion_fileids(self, KodiItemId):
        self.cursor.execute("SELECT idFile FROM videoversion WHERE idMedia = ? AND media_type = ? AND itemType = ?", (KodiItemId, "movie", VideoversionTypes["regular"]))
        return {Data[0] for Data in self.cursor.fetchall()}

    def get_bluray_files(self, KodiItemId, KodiType):
        if KodiType == 'movie':
            self.cursor.execute("""SELECT files.idFile, files.idPath, path.strPath, files.strFilename
                FROM videoversion JOIN files ON files.idFile = videoversion.idFile
                JOIN path ON path.idPath = files.idPath
                WHERE videoversion.idMedia = ? AND videoversion.media_type = 'movie'
                    AND videoversion.itemType = ? AND path.strPath LIKE 'bluray://%'""",
                                (KodiItemId, VideoversionTypes['regular']))
        else:
            self.cursor.execute("""SELECT files.idFile, files.idPath, path.strPath, files.strFilename
                FROM episode JOIN files ON files.idFile = episode.idFile
                JOIN path ON path.idPath = files.idPath
                WHERE episode.idEpisode = ? AND path.strPath LIKE 'bluray://%'""", (KodiItemId,))
        return self.cursor.fetchall()

    def get_alternate_movie_path(self, KodiItemId, KodiFileId):
        self.cursor.execute("""SELECT path.strPath, files.strFilename FROM videoversion
            JOIN movie ON movie.idMovie = videoversion.idMedia
            JOIN files ON files.idFile = videoversion.idFile
            JOIN path ON path.idPath = files.idPath
            WHERE movie.idMovie = ? AND files.idFile = ? AND movie.idFile <> files.idFile
                AND videoversion.media_type = 'movie' AND videoversion.itemType = ?""",
                            (KodiItemId, KodiFileId, VideoversionTypes["regular"]))
        Row = self.cursor.fetchone()
        return common_db.join_media_path(*Row) if Row else ""

    def update_movie_version(self, KodiItemId, KodiFileId, KodiPathId, Path, Filename, DateCreated, KodiStackedFilename, VersionName):
        self.update_file(KodiFileId, DateCreated, Filename, KodiStackedFilename)
        self.cursor.execute("UPDATE path SET strPath = ? WHERE idPath = ?", (Path, KodiPathId))
        self._invalidate_cache("_PathIds")
        VideoVersionTypeId = self.get_add_videoversiontype(VersionName, "regular")
        self.cursor.execute("UPDATE videoversion SET idType = ? WHERE idFile = ? AND idMedia = ? AND media_type = ? AND itemType = ?", (VideoVersionTypeId, KodiFileId, KodiItemId, "movie", VideoversionTypes["regular"]))

    def update_default_movieversion(self, KodiItemId, KodiFileId, KodiPathId, Path):
        self.cursor.execute("UPDATE movie SET idFile = ?, c23 = ?, c22 = ? WHERE idMovie = ?", (KodiFileId, KodiPathId, Path, KodiItemId))


    def create_movie_entry(self):
        return self._next_id("movie", "idMovie")

    def delete_movie(self, KodiItemId, KodiFileId):
        self.restore_native_indexes(("ix_uniqueid1", "ix_rating"))
        self.cursor.execute("DELETE FROM movie WHERE idMovie = ?", (KodiItemId,))
        self.cursor.execute("DELETE FROM files WHERE idFile = ?", (KodiFileId,))
        self.cursor.execute("DELETE FROM movielinktvshow WHERE idMovie = ?", (KodiItemId,))
        self.cursor.execute("SELECT idFile FROM videoversion WHERE idMedia = ? AND media_type = ?", (KodiItemId, "movie"))
        FileIds = self.cursor.fetchall()

        if FileIds:
            self.cursor.executemany("DELETE FROM files WHERE idFile = ?", FileIds)
            self.cursor.execute("DELETE FROM videoversion WHERE idMedia = ? AND media_type = ?", (KodiItemId, "movie"))


    def get_movie_metadata_for_listitem(self, KodiItemId, PathAndFilename):
        self.cursor.execute("SELECT c00, c01, c02, c03, c06, c10, c11, c12, c14, c15, c16, c18, c19, c21, premiered, userrating, strPath, playCount, lastPlayed, dateAdded, rating, totalTimeInSeconds, resumeTimeInSeconds, votes, rating_type, uniqueid_value, uniqueid_type, strFileName, strSet, strSetOverview, idSet, videoVersionTypeName FROM movie_view WHERE idMovie = ? AND isDefaultVersion = 1", (KodiItemId,))
        MovieData = self.cursor.fetchone()

        if not MovieData:
            return {}

        if not PathAndFilename:
            PathAndFilename = common_db.join_media_path(MovieData[16], MovieData[27])

        Artwork = self.common_db.get_artwork(KodiItemId, "movie", "")
        Artwork.update(self.common_db.get_artwork(MovieData[30], "set", "set."))
        People = self.get_people_artwork(KodiItemId, "movie")

        # get ratings
        self.cursor.execute("SELECT rating_type, rating, votes FROM rating WHERE media_id = ? AND media_type = ?", (KodiItemId, "movie"))
        Ratings = self.cursor.fetchall()

        # get showlinks
        self.cursor.execute("SELECT idShow FROM movielinktvshow WHERE idMovie = ?", (KodiItemId,))
        ShowIds = self.cursor.fetchall()
        ShowLinks = ()

        if ShowIds:
            ShowIdList = []

            for Row in ShowIds:
                ShowIdList.append(Row[0])

            Query = "SELECT c00 FROM tvshow WHERE idShow IN (" + ",".join("?" * len(ShowIdList)) + ")"
            self.cursor.execute(Query, tuple(ShowIdList))
            ShowData = self.cursor.fetchall()

            for Row in ShowData:
                ShowLinks += (Row[0],)

        # Get tags
        Tags = self.get_Tags(KodiItemId, "movie")

        # UniqueIds
        UniqueIds = self.get_UniqueIds(KodiItemId, "movie")
        return {'KodiMetadataMediatype': "movie", "KodiMetadataDBID": KodiItemId, 'KodiMetadataTitle': MovieData[0], 'KodiMetadataOverview': MovieData[1], 'KodiMetadataShortOverview': MovieData[2], 'KodiMetadataTagline': MovieData[3], 'KodiMetadataWriter': MovieData[4], 'KodiMetadataSortName': MovieData[5], 'KodiMetadataDuration': MovieData[6], 'KodiMetadataMPAA': MovieData[7], 'KodiMetadataGenre': MovieData[8], 'KodiMetadataDirector': MovieData[9], 'OriginalTitle': MovieData[10], 'KodiMetadataStudioName': MovieData[11], 'KodiMetadataProductionLocation': MovieData[13], 'KodiMetadataUserRating': MovieData[15], 'KodiMetadataPremiereDate': MovieData[14], 'KodiMetadataPlaycount': MovieData[17], 'KodiMetadataLastplayed': MovieData[18], 'KodiMetadataDateCreated': MovieData[19], 'KodiMetadataCommunityRating': MovieData[20], 'KodiMetadataTrailer': MovieData[12], 'KodiMetadataPath': MovieData[16], 'KodiMetadataPathandfilename': PathAndFilename, 'KodiMetadataProperties': {'IsFolder': 'false', 'IsPlayable': 'true'}, 'KodiMetadataPeople': People, 'KodiMetadataArtwork': Artwork, 'KodiMetadataRunTimeTicks': MovieData[21], 'KodiMetadataPlaybackPositionTicks': MovieData[22], 'KodiMetadataVotes': MovieData[23], 'KodiMetadataRatingType': MovieData[24], 'KodiMetadataUniqueIdValue': MovieData[25], 'KodiMetadataUniqueIdType': MovieData[26], 'KodiMetadataRatings': Ratings, 'KodiMetadataSet': MovieData[28], 'KodiMetadataSetOverview': MovieData[29], 'KodiMetadataSetId': MovieData[30], 'KodiMetadataVideoAssetTitle': MovieData[31], 'KodiMetadataShowLinks': ShowLinks, 'KodiMetadataTags': Tags, 'KodiMetadataUniqueIds': UniqueIds}

    # musicvideo


    def add_musicvideos(self, KodiItemId, KodiFileId, Name, Poster, RunTimeTicks, Directors, Studio, Overview, Album, Artist, Genre, IndexNumber, KodiFullPath, KodiPathId, PremiereDate, DateCreated, Filename, KodiStackedFilename, isPlaylist):
        # c15 (not used by Kodi) contains if it's a playlist
        if isPlaylist:
            C15 = "playlist"
        else:
            C15 = None

        self.cursor.execute("INSERT INTO musicvideo (idMVideo, idFile, c00, c01, c04, c05, c06, c08, c09, c10, c11, c12, c13, c14, premiered, c15) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (KodiItemId, KodiFileId, Name, Poster, RunTimeTicks, Directors, Studio, Overview, Album, Artist, Genre, IndexNumber, KodiFullPath, KodiPathId, PremiereDate, C15))
        self.add_file(KodiPathId, Filename, DateCreated, KodiFileId, KodiStackedFilename)

    def update_musicvideos(self, KodiItemId, KodiFileId, Name, Poster, RunTimeTicks, Directors, Studio, Overview, Album, Artist, Genre, IndexNumber, PremiereDate, Filename, KodiStackedFilename, DateCreated, KodiPathId, Path, isPlaylist, KodiFullPath):
        self.cursor.execute("SELECT c15 FROM musicvideo_view WHERE idMVideo = ?", (KodiItemId,))
        Temp = self.cursor.fetchone()
        isPlaylistItem = Temp[0] == "playlist"

        # c15 (not used by Kodi) contains if it's a playlist
        if isPlaylist and not isPlaylistItem or not isPlaylist and isPlaylistItem: # Skip tracknumber updates
            self.cursor.execute("UPDATE musicvideo SET c00 = ?, c01 = ?, c04 = ?, c05 = ?, c06 = ?, c08 = ?, c09 = ?, c10 = ?, c11 = ?, c13 = ?, c14 = ?, premiered = ? WHERE idMVideo = ?", (Name, Poster, RunTimeTicks, Directors, Studio, Overview, Album, Artist, Genre, KodiFullPath, KodiPathId, PremiereDate, KodiItemId))
        else:
            self.cursor.execute("UPDATE musicvideo SET c00 = ?, c01 = ?, c04 = ?, c05 = ?, c06 = ?, c08 = ?, c09 = ?, c10 = ?, c11 = ?, c12 = ?, c13 = ?, c14 = ?, premiered = ? WHERE idMVideo = ?", (Name, Poster, RunTimeTicks, Directors, Studio, Overview, Album, Artist, Genre, IndexNumber, KodiFullPath, KodiPathId, PremiereDate, KodiItemId))

        self.update_file(KodiFileId, DateCreated, Filename, KodiStackedFilename)
        self.cursor.execute("UPDATE path SET strPath = ? WHERE idPath = ?", (Path, KodiPathId))
        self._invalidate_cache("_PathIds")

    def create_entry_musicvideos(self):
        return self._next_id("musicvideo", "idMVideo")

    def delete_musicvideos(self, KodiItemId, KodiFileId):
        self.restore_native_indexes(("ix_uniqueid1",))
        self.cursor.execute("DELETE FROM bookmark WHERE idFile = ?", (KodiFileId,))
        self.cursor.execute("DELETE FROM files WHERE idFile = ?", (KodiFileId,))
        self.cursor.execute("DELETE FROM musicvideo WHERE idMVideo = ?", (KodiItemId,))

    def get_musicvideos_metadata_for_listitem(self, KodiItemId, PathAndFilename):
        self.cursor.execute("SELECT c00, c04, c05, c06, c08, c09, c11, c12, premiered, playCount, lastPlayed, strPath, strFileName, totalTimeInSeconds, resumeTimeInSeconds, dateAdded FROM musicvideo_view WHERE idMVideo = ?", (KodiItemId,))
        MusicVideoData = self.cursor.fetchone()

        if not MusicVideoData:
            return {}

        if not PathAndFilename:
            PathAndFilename = common_db.join_media_path(MusicVideoData[11], MusicVideoData[12])

        Artwork = self.common_db.get_artwork(KodiItemId, "musicvideo", "")
        People = self.get_people_artwork(KodiItemId, "musicvideo")
        Tags = self.get_Tags(KodiItemId, "musicvideo")
        return {'KodiMetadataMediatype': "musicvideo", "KodiMetadataDBID": KodiItemId, 'KodiMetadataTitle': MusicVideoData[0], 'KodiMetadataDuration': MusicVideoData[1], 'KodiMetadataDirector': MusicVideoData[2], 'KodiMetadataStudioName': MusicVideoData[3], 'KodiMetadataOverview': MusicVideoData[4], 'KodiMetadataAlbum': MusicVideoData[5], 'KodiMetadataGenre': MusicVideoData[6], 'KodiMetadataTrack': MusicVideoData[7], 'KodiMetadataPremiereDate': MusicVideoData[8], 'KodiMetadataPlaycount': MusicVideoData[9], 'KodiMetadataLastplayed': MusicVideoData[10], 'KodiMetadataPath': MusicVideoData[11], 'KodiMetadataPathandfilename': PathAndFilename, 'KodiMetadataProperties': {'IsFolder': 'false', 'IsPlayable': 'true'}, 'KodiMetadataPeople': People, 'KodiMetadataArtwork': Artwork, 'KodiMetadataRunTimeTicks': MusicVideoData[13], 'KodiMetadataPlaybackPositionTicks': MusicVideoData[14], 'KodiMetadataDateCreated': MusicVideoData[15], 'KodiMetadataTags': Tags}

    def get_musicvideos_recentlyadded_albums(self, Tag):
        self.cursor.execute('select actor_link.actor_id, musicvideo.c09, musicvideo.c10, musicvideo.idMVideo from musicvideo JOIN files ON files.idFile=musicvideo.idFile JOIN actor_link ON actor_link.media_id=musicvideo.idMVideo AND actor_link.media_type="musicvideo" JOIN tag_link ON tag_link.media_id=musicvideo.idMVideo AND tag_link.media_type="musicvideo" JOIN tag ON tag.tag_id=tag_link.tag_id AND tag.name=? GROUP BY musicvideo.c10,musicvideo.c09 ORDER BY files.dateadded DESC LIMIT ?', (Tag, utils.maxnodeitems))
        return self.cursor.fetchall()


    # tvshow

    def update_tvshow(self, TVShowName, c01, c02, c04, c05, c06, c08, c09, c11, c12, c13, c14, TVShowSortName, duration, KodiShowId, Trailer, KodiPathId, Path):
        self.cursor.execute("UPDATE tvshow SET c00 = ?, c01 = ?, c02 = ?, c04 = ?, c05 = ?, c06 = ?, c08 = ?, c09 = ?, c11 = ?, c12 = ?, c13 = ?, c14 = ?, c15 = ?, duration = ?, c16 = ? WHERE idShow = ?", (TVShowName, c01, c02, c04, c05, c06, c08, c09, c11, c12, c13, c14, TVShowSortName, duration, Trailer, KodiShowId))
        self.cursor.execute("UPDATE path SET strPath = ? WHERE idPath = ?", (Path, KodiPathId))
        self._invalidate_cache("_PathIds")

    def add_tvshow(self, KodiShowId, c00, c01, c02, c04, c05, c06, c08, c09, c11, c12, c13, c14, c15, duration, Trailer):
        self.cursor.execute("INSERT INTO tvshow(idShow, c00, c01, c02, c04, c05, c06, c08, c09, c11, c12, c13, c14, c15, duration, c16) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (KodiShowId, c00, c01, c02, c04, c05, c06, c08, c09, c11, c12, c13, c14, c15, duration, Trailer))

    def create_entry_tvshow(self):
        return self._next_id("tvshow", "idShow")

    def delete_tvshow(self, KodiShowId, KodiPathId):
        SubcontentKodiIds = ()
        self.delete_links_countries(KodiShowId, "tvshow")
        self.common_db.delete_artwork(KodiShowId, "tvshow")
        self.delete_links_tags(KodiShowId, "tvshow", None, True)
        self.cursor.execute("SELECT idSeason FROM seasons WHERE idShow = ?", (KodiShowId,))
        SeasonsData = self.cursor.fetchall()

        for SeasonData in SeasonsData:
            SubcontentKodiIds += ((SeasonData[0], "Season"),)
            SubcontentKodiIds += self.delete_season(SeasonData[0])

        self.restore_native_indexes(("ix_uniqueid1", "ix_uniqueid2", "ix_rating"))
        self.cursor.execute("DELETE FROM tvshowlinkpath WHERE idShow = ?", (KodiShowId,))
        self.cursor.execute("DELETE FROM movielinktvshow WHERE idShow = ?", (KodiShowId,))
        self.cursor.execute("DELETE FROM uniqueid WHERE media_id = ? AND media_type = ?", (KodiShowId, "tvshow"))
        self.cursor.execute("DELETE FROM rating WHERE media_id = ? AND media_type = ?", (KodiShowId, "tvshow"))
        self.cursor.execute("DELETE FROM tvshow WHERE idShow = ?", (KodiShowId,))
        self.cursor.execute("DELETE FROM path WHERE idPath = ?", (KodiPathId,))
        self._invalidate_cache("_PathIds")
        return SubcontentKodiIds

    def add_link_tvshow(self, KodiShowId, idPath):
        self.cursor.execute("INSERT OR REPLACE INTO tvshowlinkpath(idShow, idPath) VALUES (?, ?)", (KodiShowId, idPath))


    def get_inprogress_mixedIds(self):
        self.cursor.execute("SELECT idFile FROM bookmark WHERE type = ?", (1,))
        KodiFileIds = self.cursor.fetchall()
        InProgressInfos = ()

        for KodiFileId in KodiFileIds:
            self.cursor.execute("SELECT lastPlayed, idMovie FROM movie_view WHERE idFile = ?", (KodiFileId[0],))
            MovieData = self.cursor.fetchone()

            if MovieData:
                if not MovieData[0]:
                    InProgressInfos += (f"0000;{MovieData[1]};Movie",)
                else:
                    InProgressInfos += (f"{MovieData[0]};{MovieData[1]};Movie",)
            else:
                self.cursor.execute("SELECT lastPlayed, idEpisode FROM episode_view WHERE idFile = ?", (KodiFileId[0],))
                EpisodeData = self.cursor.fetchone()

                if EpisodeData:
                    if not EpisodeData[0]:
                        InProgressInfos += (f"0000;{EpisodeData[1]};Episode",)
                    else:
                        InProgressInfos += (f"{EpisodeData[0]};{EpisodeData[1]};Episode",)
                else:
                    self.cursor.execute("SELECT lastPlayed, idMVideo FROM musicvideo_view WHERE idFile = ?", (KodiFileId[0],))
                    MusicVideoData = self.cursor.fetchone()

                    if MusicVideoData:
                        if not MusicVideoData[0]:
                            InProgressInfos += (f"0000;{MusicVideoData[1]};MusicVideo",)
                        else:
                            InProgressInfos += (f"{MusicVideoData[0]};{MusicVideoData[1]};MusicVideo",)

        InProgressInfos = sorted(InProgressInfos, reverse=True)
        return InProgressInfos

    def get_next_episodesIds(self, TagName):
        if TagName != "unknown":
            self.cursor.execute("SELECT tag_id FROM tag WHERE name = ?", (TagName,))
            TagId = self.cursor.fetchone()

            if TagId:
                TagId = TagId[0]
            else:
                return ()

            self.cursor.execute("SELECT DISTINCT media_id FROM tag_link WHERE tag_id = ? AND media_type = ?", (TagId, "tvshow"))
        else:
            self.cursor.execute("SELECT DISTINCT media_id FROM tag_link WHERE media_type = ?", ("tvshow",))

        KodiShowIds = self.cursor.fetchall()
        NextEpisodeInfos = ()

        for KodiShowId in KodiShowIds:
            self.cursor.execute("SELECT idEpisode, idFile, c12, playCount, lastPlayed FROM episode_view WHERE idShow = ? ORDER BY CAST(c12 AS INT) ASC, CAST(c13 AS INT) ASC", (KodiShowId[0],))
            Episodes = self.cursor.fetchall()
            LastPlayedDate = "0000"
            PlayedFound = False
            NextEpisodeId = "-1"

            for Episode in Episodes:
                if Episode[4] and Episode[4] > LastPlayedDate: # find highest PlayedDate
                    LastPlayedDate = str(Episode[4])

                if Episode[2] == "0": # Skip special seasons
                    continue

                if Episode[3]: # Playcount
                    PlayedFound = True
                else:
                    if PlayedFound: # get episode Id from the next (not played) episode
                        NextEpisodeId = Episode[0]
                        PlayedFound = False

            if NextEpisodeId != "-1":
                NextEpisodeInfos += (f"{LastPlayedDate};{NextEpisodeId};Episode",)

        NextEpisodeInfos = sorted(NextEpisodeInfos, reverse=True) # reverse sort by date
        return NextEpisodeInfos

    def get_last_played_next_episodesIds(self, TagName):
        if TagName != "unknown":
            self.cursor.execute("SELECT tag_id FROM tag WHERE name = ?", (TagName,))
            TagId = self.cursor.fetchone()

            if TagId:
                TagId = TagId[0]
            else:
                return ()

            self.cursor.execute("SELECT DISTINCT media_id FROM tag_link WHERE tag_id = ? AND media_type = ?", (TagId, "tvshow"))
        else:
            self.cursor.execute("SELECT DISTINCT media_id FROM tag_link WHERE media_type = ?", ("tvshow",))

        KodiShowIds = self.cursor.fetchall()
        NextEpisodeInfos = ()

        for KodiShowId in KodiShowIds:
            self.cursor.execute("SELECT idEpisode, c12, c13, lastPlayed, resumeTimeInSeconds, c15, c16 FROM episode_view WHERE idShow = ? AND lastPlayed IS NOT NULL and COALESCE(c15,c12) is not '0' AND (playCount > 0 or resumeTimeInSeconds IS NOT NULL) ORDER BY lastPlayed DESC, CAST(COALESCE(c15,c12) AS INT) DESC, CAST(COALESCE(c16,c13) AS INT) DESC, CAST(c12 as INT) ASC, idEpisode ASC LIMIT 1", (KodiShowId[0],))
            Episode = self.cursor.fetchone()

            if Episode:
                LastPlayedDate = str(Episode[3])

                if Episode[4]:
                    NextEpisodeId = Episode[0]
                    NextEpisodeInfos += (f"{LastPlayedDate};{NextEpisodeId};Episode",)
                else:
                    if Episode[5]: # It was a special inserted into the season
                        # Search for more specials at the same point
                        self.cursor.execute("SELECT idEpisode FROM episode_view WHERE idShow = ? AND CAST(c15 AS INT) = ? AND CAST(c16 AS INT) = ? and idEpisode > ? ORDER BY idEpisode ASC LIMIT 1", (KodiShowId[0], Episode[5], Episode[6], Episode[0]))
                        nextEpisode = self.cursor.fetchone()

                        if not nextEpisode:
                            # No more specials, get the regular episode
                            self.cursor.execute("SELECT idEpisode FROM episode_view WHERE idShow = ? AND ((CAST(c12 AS INT) = ? AND CAST(c13 AS INT) >= ?) OR (CAST(c12 AS INT) > ?)) ORDER BY CAST(c12 AS INT) ASC, CAST(c13 AS INT) ASC LIMIT 1", (KodiShowId[0], Episode[5], Episode[6], Episode[5]))
                            nextEpisode = self.cursor.fetchone()
                    else: # It was a regular episode, get the next special or regular episode after it
                        self.cursor.execute("SELECT idEpisode FROM episode_view WHERE idShow = ? AND ((CAST(COALESCE(c15,c12) AS INT) = ? AND CAST(COALESCE(c16,c13) AS INT) > ?) OR (CAST(COALESCE(c15,c12) AS INT) > ?)) ORDER BY CAST(COALESCE(c15,c12) AS INT) ASC, CAST(COALESCE(c16,c13) AS INT) ASC, CAST(c12 as INT) ASC, idEpisode ASC LIMIT 1", (KodiShowId[0], Episode[1], Episode[2], Episode[1]))
                        nextEpisode = self.cursor.fetchone()

                    if nextEpisode:
                        NextEpisodeId = nextEpisode[0]
                        NextEpisodeInfos += (f"{LastPlayedDate};{NextEpisodeId};Episode",)

        NextEpisodeInfos = sorted(NextEpisodeInfos, reverse=True) # reverse sort by date
        return NextEpisodeInfos


    # seasons


    def add_season(self, KodiSeasonId, KodiShowId, SeasonNumber, SeasonName, Overview):
        if SeasonPlot:
            self.cursor.execute("INSERT OR REPLACE INTO seasons(idSeason, idShow, season, name, plot) VALUES (?, ?, ?, ?, ?)", (KodiSeasonId, KodiShowId, SeasonNumber, SeasonName, Overview)) # IGNORE required for stacked content
        else:
            self.cursor.execute("INSERT OR REPLACE INTO seasons(idSeason, idShow, season, name) VALUES (?, ?, ?, ?)", (KodiSeasonId, KodiShowId, SeasonNumber, SeasonName)) # IGNORE required for stacked content

    def update_season(self, KodiShowId, SeasonNumber, SeasonName, KodiSeasonId, Overview):
        if SeasonPlot:
            self.cursor.execute("UPDATE seasons SET idShow = ?, season = ?, name = ?, plot = ? WHERE idSeason = ?", (KodiShowId, SeasonNumber, SeasonName, Overview, KodiSeasonId))
        else:
            self.cursor.execute("UPDATE seasons SET idShow = ?, season = ?, name = ? WHERE idSeason = ?", (KodiShowId, SeasonNumber, SeasonName, KodiSeasonId))

    def create_entry_season(self):
        return self._next_id("seasons", "idSeason")

    def delete_season(self, KodiSeasonId):
        # Delete Season and subcontent
        SubcontentKodiIds = ()
        SQLData = ()
        SQLData1 = ()
        self.common_db.delete_artwork(KodiSeasonId, "season")
        self.cursor.execute("SELECT idEpisode, idFile FROM episode WHERE idSeason = ?", (KodiSeasonId,))
        EpisodesData = self.cursor.fetchall()

        for EpisodeData in EpisodesData:
            SubcontentKodiIds += ((EpisodeData[0], "Episode"),)
            self.delete_episode(EpisodeData[0], EpisodeData[1])
            SQLData += ((EpisodeData[0],),)
            SQLData1 += ((EpisodeData[1],),)

        if SQLData:
            self.cursor.executemany("DELETE FROM episode WHERE idEpisode = ?", SQLData)

        if SQLData1:
            self.cursor.executemany("DELETE FROM files WHERE idFile = ?", SQLData1)

        del SQLData
        del SQLData1
        self.cursor.execute("DELETE FROM seasons WHERE idSeason = ?", (KodiSeasonId,))
        return SubcontentKodiIds

    def get_season_metadata_for_listitem(self, KodiSeasonId):
        self.cursor.execute("SELECT season, name, userrating, showTitle, plot, premiered, genre, studio, mpaa, aired, idShow, episodes, playCount FROM season_view WHERE idSeason = ?", (KodiSeasonId,))
        SeasonData = self.cursor.fetchone()

        if not SeasonData:
            return {}

        if SeasonData[11]:
            if SeasonData[12]:
                UnWatchedEpisodes = int(SeasonData[11]) - int(SeasonData[12])
            else:
                UnWatchedEpisodes = int(SeasonData[11])
        else:
            UnWatchedEpisodes = 0

        Artwork = self.common_db.get_artwork(KodiSeasonId, "season", "")
        Artwork.update(self.common_db.get_artwork(SeasonData[10], "tvshow", "tvshow."))
        People = self.get_people_artwork(KodiSeasonId, "season")
        return {'KodiMetadataMediatype': "season", "KodiMetadataDBID": KodiSeasonId, 'KodiMetadataParentIndexNumber': SeasonData[0], 'KodiMetadataTitle': SeasonData[1], 'KodiMetadataUserRating': SeasonData[2], 'KodiMetadataSeriesName': SeasonData[3], 'KodiMetadataOverview': SeasonData[4], 'KodiMetadataPremiereDate': SeasonData[5], 'KodiMetadataGenre': SeasonData[6], 'KodiMetadataStudioName': SeasonData[7], 'KodiMetadataMPAA': SeasonData[8], 'KodiMetadataFirstaired': SeasonData[9], 'KodiMetadataPath': f"videodb://tvshows/titles/{SeasonData[10]}/{SeasonData[0]}/", 'KodiMetadataProperties': {'TVShowDBID': SeasonData[10], 'NumEpisodes': SeasonData[11], 'WatchedEpisodes': SeasonData[12], 'UnWatchedEpisodes': UnWatchedEpisodes, 'IsFolder': 'true', 'IsPlayable': 'true'}, 'KodiMetadataPeople': People, 'KodiMetadataArtwork': Artwork}


    def get_episode_parent_ids(self, KodiEpisodeId):
        self.cursor.execute("SELECT idShow, idSeason FROM episode WHERE idEpisode = ?", (KodiEpisodeId,))
        return self.cursor.fetchone()

    def get_seasonid_by_showid_number(self, KodiTVShowId, KodiSeasonNumber):
        self.cursor.execute("SELECT idSeason FROM seasons WHERE idShow = ? AND season = ?", (KodiTVShowId, KodiSeasonNumber))
        KodiSeasonId = self.cursor.fetchone()

        if KodiSeasonId:
            return KodiSeasonId[0]

        return -1

    def get_season_number(self, KodiSeasonId):
        self.cursor.execute("SELECT season FROM seasons WHERE idSeason = ?", (KodiSeasonId,))
        SeasonNumber = self.cursor.fetchone()

        if SeasonNumber:
            return SeasonNumber[0]

        return None

    # episode


    def add_episode(self, KodiItemId, KodiFileId, Name, Overview, RatingId, Writers, PremiereDate, Poster, RunTimeTicks, Directors, ParentIndexNumber, IndexNumber, OriginalTitle, SortParentIndexNumber, SortIndexNumber, KodiFullPath, KodiPathId, Unique, KodiShowId, KodiSeasonId, Filename, DateCreated, KodiStackedFilename):
        self.cursor.execute("INSERT INTO episode(idEpisode, idFile, c00, c01, c03, c04, c05, c06, c09, c10, c12, c13, c14, c15, c16, c18, c19, c20, idShow, idSeason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (KodiItemId, KodiFileId, Name, Overview, RatingId, Writers, PremiereDate, Poster, RunTimeTicks, Directors, ParentIndexNumber, IndexNumber, OriginalTitle, SortParentIndexNumber, SortIndexNumber, KodiFullPath, KodiPathId, Unique, KodiShowId, KodiSeasonId))
        self.add_file(KodiPathId, Filename, DateCreated, KodiFileId, KodiStackedFilename)

    def update_episode(self, KodiItemId, KodiFileId, Name, Overview, RatingId, Writers, PremiereDate, Poster, RunTimeTicks, Directors, ParentIndexNumber, IndexNumber, OriginalTitle, SortParentIndexNumber, SortIndexNumber, Path, Filename, KodiPathId, Unique, KodiShowId, KodiSeasonId, KodiStackedFilename, DateCreated, KodiFullPath):
        self.cursor.execute("UPDATE episode SET idFile = ?, c00 = ?, c01 = ?, c03 = ?, c04 = ?, c05 = ?, c06 = ?, c09 = ?, c10 = ?, c12 = ?, c13 = ?, c14 = ?, c15 = ?, c16 = ?, c18 = ?, c19 = ?, c20 = ?, idShow = ?, idSeason = ? WHERE idEpisode = ?", (KodiFileId, Name, Overview, RatingId, Writers, PremiereDate, Poster, RunTimeTicks, Directors, ParentIndexNumber, IndexNumber, OriginalTitle, SortParentIndexNumber, SortIndexNumber, KodiFullPath, KodiPathId, Unique, KodiShowId, KodiSeasonId, KodiItemId))
        self.update_file(KodiFileId, DateCreated, Filename, KodiStackedFilename)
        self.cursor.execute("UPDATE path SET strPath = ? WHERE idPath = ?", (Path, KodiPathId))
        self._invalidate_cache("_PathIds")

    def create_entry_episode(self):
        return self._next_id("episode", "idEpisode")

    def delete_episode(self, KodiItemId, KodiFileId):
        self.restore_native_indexes(("ix_uniqueid1", "ix_uniqueid2", "ix_rating"))
        self.cursor.execute("DELETE FROM uniqueid WHERE media_id = ? AND media_type = ?", (KodiItemId, "episode"))
        self.cursor.execute("DELETE FROM art WHERE media_id = ? AND media_type = ?", (KodiItemId, "episode"))
        self.cursor.execute("DELETE FROM streamdetails WHERE idFile = ?", (KodiFileId,))
        self.cursor.execute("DELETE FROM bookmark WHERE idFile = ?", (KodiFileId,))
        self.cursor.execute("DELETE FROM episode WHERE idEpisode = ?", (KodiItemId,))
        self.cursor.execute("DELETE FROM files WHERE idFile = ?", (KodiFileId,))

    def get_episode_metadata_for_listitem(self, KodiItemId, PathAndFilename):
        self.cursor.execute("SELECT c00, c01, c04, c05, c09, c10, c12, c13, c14, c15, c16, c20, userrating, playCount, lastPlayed, genre, studio, strPath, strTitle, strFileName, totalTimeInSeconds, resumeTimeInSeconds, rating, votes, rating_type, uniqueid_value, uniqueid_type, mpaa, dateAdded, idShow, idSeason FROM episode_view WHERE idEpisode = ?", (KodiItemId,))

        EpisodeData = self.cursor.fetchone()

        if not EpisodeData:
            return {}

        if not PathAndFilename:
            PathAndFilename = common_db.join_media_path(EpisodeData[17], EpisodeData[19])

        People = self.get_people_artwork(KodiItemId, "episode")
        People += self.get_people_artwork(EpisodeData[29], "tvshow")
        Artwork = self.common_db.get_artwork(KodiItemId, "episode", "")
        Artwork.update(self.common_db.get_artwork(EpisodeData[29], "tvshow", "tvshow."))
        Artwork.update(self.common_db.get_artwork(EpisodeData[30], "season", "season."))

        # get Ratings
        self.cursor.execute("SELECT rating_type, rating, votes FROM rating WHERE media_id = ? AND media_type = ?", (KodiItemId, "episode"))
        Ratings = self.cursor.fetchall()

        # UniqueIds
        UniqueIds = self.get_UniqueIds(KodiItemId, "episode")
        return {'KodiMetadataMediatype': "episode", "KodiMetadataDBID": KodiItemId, 'KodiMetadataTitle': EpisodeData[0], 'KodiMetadataOverview': EpisodeData[1], 'KodiMetadataWriter': EpisodeData[2], 'KodiMetadataPremiereDate': EpisodeData[3], 'KodiMetadataDuration': EpisodeData[4], 'KodiMetadataDirector': EpisodeData[5], 'KodiMetadataParentIndexNumber': EpisodeData[6], 'KodiMetadataIndexNumber': EpisodeData[7], 'KodiMetadataOriginalTitle': EpisodeData[8], 'KodiMetadataSortParentIndexNumber': EpisodeData[9], 'KodiMetadataSortIndexNumber': EpisodeData[10], 'KodiMetadataUniqueIdLink': EpisodeData[11], 'KodiMetadataUserRating': EpisodeData[12], 'KodiMetadataPlaycount': EpisodeData[13], 'KodiMetadataLastplayed': EpisodeData[14], 'KodiMetadataSeriesName': EpisodeData[18], 'KodiMetadataGenre': EpisodeData[15], 'KodiMetadataStudioName': EpisodeData[16], 'KodiMetadataPath': EpisodeData[17], 'KodiMetadataPathandfilename': PathAndFilename, 'KodiMetadataProperties': {'TVShowDBID': EpisodeData[29], 'IsFolder': 'false', 'IsPlayable': 'true'}, 'KodiMetadataPeople': People, 'KodiMetadataArtwork': Artwork, 'KodiMetadataRunTimeTicks': EpisodeData[20], 'KodiMetadataPlaybackPositionTicks': EpisodeData[21], 'KodiMetadataRating': EpisodeData[22], 'KodiMetadataVotes': EpisodeData[23], 'KodiMetadataRatingType': EpisodeData[24], 'KodiMetadataUniqueIdValue': EpisodeData[25], 'KodiMetadataUniqueIdType': EpisodeData[26], 'KodiMetadataRatings': Ratings, 'KodiMetadataMPAA': EpisodeData[27], 'KodiMetadataDateCreated': EpisodeData[28], 'KodiMetadataUniqueIds': UniqueIds}

    # boxsets
    def add_boxset(self, strSet, strOverview):
        set_id = self._next_id("sets", "idSet")

        if utils.DatabaseFiles["video-version"] >= 144:
            self.cursor.execute("INSERT INTO sets(idSet, strSet, strOverview, strOriginalSet) VALUES (?, ?, ?, ?)", (set_id, strSet, strOverview, strSet))
        else:
            self.cursor.execute("INSERT INTO sets(idSet, strSet, strOverview) VALUES (?, ?, ?)", (set_id, strSet, strOverview))

        return set_id

    def update_boxset(self, strSet, strOverview, idSet):
        if utils.DatabaseFiles["video-version"] >= 144:
            self.cursor.execute("UPDATE sets SET strSet = ?, strOverview = ?, strOriginalSet = ? WHERE idSet = ?", (strSet, strOverview, strSet, idSet))
        else:
            self.cursor.execute("UPDATE sets SET strSet = ?, strOverview = ? WHERE idSet = ?", (strSet, strOverview, idSet))

    def set_boxset(self, idSet, idMovie):
        self.cursor.execute("UPDATE movie SET idSet = ? WHERE idMovie = ?", (idSet, idMovie))

    def remove_from_boxset(self, idSet, idMovie):
        self.cursor.execute("UPDATE movie SET idSet = NULL WHERE idSet = ? AND idMovie = ?", (idSet, idMovie))

    def delete_boxset(self, idSet):
        self.cursor.execute("UPDATE movie SET idSet = NULL WHERE idSet = ?", (idSet,))
        self.cursor.execute("DELETE FROM sets WHERE idSet = ?", (idSet,))

    # file
    def get_file_path(self, KodiFileId):
        self.cursor.execute("SELECT path.strPath, files.strFilename FROM files JOIN path USING(idPath) WHERE files.idFile = ?",
                            (KodiFileId,))
        File = self.cursor.fetchone()
        return common_db.join_media_path(*File) if File else ""

    def add_file(self, idPath, Filename, dateAdded, KodiFileId, KodiStackedFilename):
        if KodiStackedFilename:
            Filename = KodiStackedFilename

        self.cursor.execute("INSERT INTO files(idPath, strFilename, dateAdded, idFile) VALUES (?, ?, ?, ?)", (idPath, Filename, dateAdded, KodiFileId))

    def update_file(self, KodiFileId, dateAdded, Filename, KodiStackedFilename):
        if KodiStackedFilename:
            Filename = KodiStackedFilename

        if Filename:
            self.cursor.execute("UPDATE files SET strFilename = ?, dateAdded = ? WHERE idFile = ?", (Filename, dateAdded, KodiFileId))
        else:
            self.cursor.execute("UPDATE files SET dateAdded = ? WHERE idFile = ?", (dateAdded, KodiFileId))

    def update_file_path(self, KodiFileId, KodiPathId):
        self.cursor.execute("UPDATE files SET idPath = ? WHERE idFile = ?", (KodiPathId, KodiFileId))

    def create_entry_file(self):
        return self._next_id("files", "idFile")

    # video versions
    def get_add_videoversiontype(self, VersionName, ContentType):
        ItemType = VideoversionTypes[ContentType]
        Cache = self.__dict__.setdefault("_VersionTypeIds", {})
        Key = (VersionName, ItemType)
        Cached = Cache.get(Key)
        if Cached is not None:
            return Cached

        self.cursor.execute("SELECT id FROM videoversiontype WHERE name = ? AND itemType = ?", (VersionName, ItemType))
        Data = self.cursor.fetchone()

        if Data:
            VideoVersionTypeId = Data[0]
        else:
            VideoVersionTypeId = self._next_id("videoversiontype", "id")
            self.cursor.execute("INSERT OR REPLACE INTO videoversiontype(id, name, owner, itemType) VALUES (?, ?, ?, ?)", (VideoVersionTypeId, VersionName, 0, ItemType))

        if len(Cache) >= 32768:
            Cache.clear()
        Cache[Key] = VideoVersionTypeId
        return VideoVersionTypeId

    def delete_videoversion_by_KodiId_notKodiFileId_KodiType(self, KodiItemId, KodiFileId, KodiType):
        self.cursor.execute("SELECT idFile FROM videoversion WHERE idMedia = ? AND idFile != ? AND media_type = ?", (KodiItemId, KodiFileId, KodiType))
        KodiFileIdsRef = self.cursor.fetchall()
        self.cursor.execute("DELETE FROM videoversion WHERE idMedia = ? AND idFile != ? AND media_type = ?", (KodiItemId, KodiFileId, KodiType))
        SQLData = []

        for KodiFileIdRef in KodiFileIdsRef:
            SQLData.append((KodiFileIdRef[0],))

        if SQLData:
            self.cursor.executemany("DELETE FROM files WHERE idFile = ?", SQLData)

        del SQLData

    def get_KodiFileId_by_videoversion(self, KodiItemId, KodiType):
        self.cursor.execute("SELECT idFile FROM videoversion WHERE idMedia = ? AND media_type = ?", (KodiItemId, KodiType))
        return self.cursor.fetchall()

    def can_update_startup_userdata(self, EmbyType, KodiItemId, KodiFileId,
                                    HasResume, HasRuntime, DeletionSyncComplete=True):
        # Missing associations or a changed Blu-ray playlist need a detail update.
        # Otherwise the queue can apply a known duration without reloading the movie.
        if EmbyType == "Movie":
            MediaFiles = """SELECT version.idFile FROM movie
                JOIN videoversion AS version ON version.idMedia = movie.idMovie
                WHERE movie.idMovie = ? AND version.media_type = 'movie'"""
        else:
            MediaFiles = "SELECT idFile FROM episode WHERE idEpisode = ?"

        self.cursor.execute(f"""
            SELECT media.idFile, path.strPath, bookmark.totalTimeInSeconds
            FROM ({MediaFiles}) AS media
            LEFT JOIN files ON files.idFile = media.idFile
            LEFT JOIN path ON path.idPath = files.idPath
            LEFT JOIN bookmark ON bookmark.idFile = files.idFile AND bookmark.type = 1
        """, (KodiItemId,))
        Files = self.cursor.fetchall()
        if not DeletionSyncComplete and EmbyType == "Movie" and len({FileId for FileId, _, _ in Files}) > 1:
            return False

        NeedsVersionDetails = HasResume and not HasRuntime and len(Files) > 1
        return (any(FileId == KodiFileId for FileId, _, _ in Files)
                and all(Path and (len(Files) == 1 or not Path.startswith('bluray://'))
                        and (not NeedsVersionDetails or (Duration or 0) > 0)
                        for _, Path, Duration in Files))

    def get_movie_bookmark_data(self, KodiItemId, Progress, SourceFileId=None, SourceRuntime=None):
        # A grouped movie's metadata duration can belong to a different version.
        self.cursor.execute(
            """
            SELECT version.idFile, CASE WHEN :progress > 0 THEN COALESCE(
                (SELECT MAX(stream.iVideoDuration) FROM streamdetails AS stream
                 WHERE stream.idFile = version.idFile AND stream.iStreamType = 0
                   AND stream.iVideoDuration > :progress),
                (SELECT CAST(movie.c11 AS REAL) FROM movie
                 WHERE movie.idMovie = version.idMedia AND movie.idFile = version.idFile
                   AND CAST(movie.c11 AS REAL) > :progress AND version.itemType = :regular
                   AND NOT EXISTS (
                       SELECT 1 FROM videoversion AS sibling
                       WHERE sibling.idMedia = version.idMedia AND sibling.media_type = 'movie'
                         AND sibling.itemType = :regular AND sibling.idFile <> version.idFile
                   )),
                CASE WHEN version.idFile = :source_file AND :source_runtime > :progress THEN
                    COALESCE((SELECT MAX(bookmark.totalTimeInSeconds) FROM bookmark
                              WHERE bookmark.idFile = version.idFile AND bookmark.type = 1
                                AND bookmark.totalTimeInSeconds > 0), :source_runtime)
                END, 0) ELSE 0 END
            FROM videoversion AS version JOIN files ON files.idFile = version.idFile
            WHERE version.idMedia = :movie AND version.media_type = 'movie'
        """, {"movie": KodiItemId, "progress": Progress or 0, "regular": VideoversionTypes["regular"],
              "source_file": SourceFileId, "source_runtime": SourceRuntime})
        return self.cursor.fetchall()


    # people
    def add_person(self, PersonName, ArtUrl):
        PersonId = self._next_id("actor", "actor_id")
        PersonNameMod = PersonName

        while True:
            try:
                self.cursor.execute("INSERT INTO actor(actor_id, name, art_urls) VALUES (?, ?, ?)", (PersonId, PersonNameMod, ArtUrl))
                break
            except Exception:
                PersonNameMod += " "

            if len(PersonNameMod) >= 255: # max 256 char
                return -1

        return PersonId

    def add_people(self, PeopleRows):
        if not PeopleRows:
            return []

        BaseRows = [(self._next_id("actor", "actor_id"), PersonName, ArtUrl) for PersonName, ArtUrl in PeopleRows]
        self.cursor.executemany("INSERT OR IGNORE INTO actor(actor_id, name, art_urls) VALUES (?, ?, ?)", BaseRows)
        if self.cursor.rowcount == len(BaseRows):
            return [PersonId for PersonId, _, _ in BaseRows]

        FirstId = BaseRows[0][0]
        LastId = BaseRows[-1][0]
        self.cursor.execute("SELECT actor_id FROM actor WHERE actor_id >= ? AND actor_id <= ?", (FirstId, LastId))
        Inserted = {Row[0] for Row in self.cursor.fetchall()}

        ResultIds = []
        for PersonId, PersonName, ArtUrl in BaseRows:
            if PersonId in Inserted:
                ResultIds.append(PersonId)
                continue

            PersonNameMod = PersonName + " "
            AssignedId = -1
            while len(PersonNameMod) < 255:
                try:
                    self.cursor.execute("INSERT INTO actor(actor_id, name, art_urls) VALUES (?, ?, ?)", (PersonId, PersonNameMod, ArtUrl))
                    AssignedId = PersonId
                    break
                except Exception:
                    PersonNameMod += " "
            ResultIds.append(AssignedId)

        return ResultIds

    def update_person(self, PersonId, PersonName, ArtUrl):
        PersonNameMod = PersonName

        while True:
            try:
                self.cursor.execute("UPDATE actor SET name = ?, art_urls = ? WHERE actor_id = ?", (PersonNameMod, ArtUrl, PersonId))
                break
            except Exception:
                PersonNameMod += " "

            if len(PersonNameMod) >= 255:
                return

    def delete_links_actors(self, Media_id, media_type):
        self.cursor.execute("DELETE FROM actor_link WHERE media_id = ? AND media_type = ?", (Media_id, media_type))

    def delete_links_director(self, Media_id, media_type):
        self.cursor.execute("DELETE FROM director_link WHERE media_id = ? AND media_type = ?", (Media_id, media_type))

    def delete_links_writer(self, Media_id, media_type):
        self.cursor.execute("DELETE FROM writer_link WHERE media_id = ? AND media_type = ?", (Media_id, media_type))

    def get_People(self, ActorId):
        MusicVideos = False
        Movies = False
        TVShows = False
        self.cursor.execute("SELECT name, art_urls FROM actor WHERE actor_id = ?", (ActorId,))
        Data = self.cursor.fetchone()

        if Data:
            self.cursor.execute("SELECT EXISTS(SELECT 1 FROM actor_link WHERE actor_id = ? AND media_type = ?)", (ActorId, "musicvideo"))

            if self.cursor.fetchone()[0]:
                MusicVideos = True
            else:
                self.cursor.execute("SELECT EXISTS(SELECT 1 FROM director_link WHERE actor_id = ? AND media_type = ?)", (ActorId, "musicvideo"))

                if self.cursor.fetchone()[0]:
                    MusicVideos = True
                else:
                    self.cursor.execute("SELECT EXISTS(SELECT 1 FROM writer_link WHERE actor_id = ? AND media_type = ?)", (ActorId, "musicvideo"))

                    if self.cursor.fetchone()[0]:
                        MusicVideos = True

            self.cursor.execute("SELECT EXISTS(SELECT 1 FROM actor_link WHERE actor_id = ? AND media_type = ?)", (ActorId, "movie"))

            if self.cursor.fetchone()[0]:
                Movies = True
            else:
                self.cursor.execute("SELECT EXISTS(SELECT 1 FROM director_link WHERE actor_id = ? AND media_type = ?)", (ActorId, "movie"))

                if self.cursor.fetchone()[0]:
                    Movies = True
                else:
                    self.cursor.execute("SELECT EXISTS(SELECT 1 FROM writer_link WHERE actor_id = ? AND media_type = ?)", (ActorId, "movie"))

                    if self.cursor.fetchone()[0]:
                        Movies = True

            self.cursor.execute("SELECT EXISTS(SELECT 1 FROM actor_link WHERE actor_id = ? AND media_type = ?)", (ActorId, "tvshow"))

            if self.cursor.fetchone()[0]:
                TVShows = True
            else:
                self.cursor.execute("SELECT EXISTS(SELECT 1 FROM director_link WHERE actor_id = ? AND media_type = ?)", (ActorId, "tvshow"))

                if self.cursor.fetchone()[0]:
                    TVShows = True
                else:
                    self.cursor.execute("SELECT EXISTS(SELECT 1 FROM writer_link WHERE actor_id = ? AND media_type = ?)", (ActorId, "tvshow"))

                    if self.cursor.fetchone()[0]:
                        TVShows = True

            return Data[0], Data[1], MusicVideos, Movies, TVShows

        return "", "", False, False, False

    def del_musicartist(self, ArtistId):
        self.delete_people_by_Id(ArtistId)

    def delete_people_by_Id(self, ActorId):
        self.cursor.execute("DELETE FROM art WHERE media_id = ? AND media_type = ?", (ActorId, "actor"))
        self.cursor.execute("DELETE FROM actor_link WHERE actor_id = ?", (ActorId,))
        self.cursor.execute("DELETE FROM director_link WHERE actor_id = ?", (ActorId,))
        self.cursor.execute("DELETE FROM writer_link WHERE actor_id = ?", (ActorId,))
        self.cursor.execute("DELETE FROM actor WHERE actor_id = ?", (ActorId,))

    def add_director_links(self, Rows):
        self.cursor.executemany("INSERT OR REPLACE INTO director_link(actor_id, media_id, media_type) VALUES (?, ?, ?)", Rows)

    def add_writer_links(self, Rows):
        self.cursor.executemany("INSERT OR REPLACE INTO writer_link(actor_id, media_id, media_type) VALUES (?, ?, ?)", Rows)

    def add_actor_link(self, ActorId, MediaId, MediaType, Role, Order):
        self.cursor.execute("INSERT OR REPLACE INTO actor_link(actor_id, media_id, media_type, role, cast_order) VALUES (?, ?, ?, ?, ?)", (ActorId, MediaId, MediaType, Role, Order))

    def add_actor_links(self, Rows):
        self.cursor.executemany("INSERT OR REPLACE INTO actor_link(actor_id, media_id, media_type, role, cast_order) VALUES (?, ?, ?, ?, ?)", Rows)

    def get_people_artwork(self, KodiItemId, ContentType):
        People = ()
        PeopleCounter = 0
        self.cursor.execute("SELECT actor_id, role FROM actor_link WHERE media_id = ? AND media_type = ? ORDER BY cast_order", (KodiItemId, ContentType))
        ActorLinks = self.cursor.fetchall()

        for ActorLink in ActorLinks:
            self.cursor.execute("SELECT name, art_urls FROM actor WHERE actor_id = ?", (ActorLink[0],))
            Actor = self.cursor.fetchone()
            People += ((Actor[0], ActorLink[1], PeopleCounter, Actor[1]),)
            PeopleCounter += 1

        self.cursor.execute("SELECT actor_id FROM director_link WHERE media_id = ? and media_type = ?", (KodiItemId, ContentType))
        DirectorLinks = self.cursor.fetchall()

        for DirectorLink in DirectorLinks:
            self.cursor.execute("SELECT name, art_urls FROM actor WHERE actor_id = ?", (DirectorLink[0],))
            Actor = self.cursor.fetchone()
            People += ((Actor[0], "Director", PeopleCounter, Actor[1]),)
            PeopleCounter += 1

        return People

    # streams
    def add_missing_streams(self, KodiFileId, MediaSource):
        self.cursor.execute("SELECT DISTINCT iStreamType FROM streamdetails WHERE idFile = ?", (KodiFileId,))
        ExistingTypes = {StreamType for StreamType, in self.cursor.fetchall()}
        Streams = MediaSource['KodiStreams']
        self.add_streams(KodiFileId, Streams['Video'] if 0 not in ExistingTypes else (),
                         Streams['Audio'] if 1 not in ExistingTypes else (),
                         Streams['Subtitle'] if 2 not in ExistingTypes else (),
                         MediaSource['KodiRunTimeTicks'], DeleteExisting=False)

    def delete_streams(self, KodiFileId):
        self.cursor.execute("DELETE FROM streamdetails WHERE idFile = ?", (KodiFileId,))

    @staticmethod
    def _stream_columns():
        Columns = "idFile, iStreamType, strVideoCodec, fVideoAspect, iVideoWidth, iVideoHeight, iVideoDuration, strStereoMode, strVideoLanguage, strHdrType, strAudioCodec, iAudioChannels, strAudioLanguage, strSubtitleLanguage"
        if utils.DatabaseFiles["video-version"] >= 144:
            Columns += ", strHdrDetail"
        if utils.DatabaseFiles["video-version"] >= 148:
            Columns += ", iSource, iVersion"
        if utils.DatabaseFiles["video-version"] >= 149:
            Columns += ", iFlags"
        return Columns

    def get_authoritative_streams(self, KodiFileId):
        if utils.DatabaseFiles["video-version"] < 148:
            return ()
        self.cursor.execute(f"SELECT {self._stream_columns()} FROM streamdetails "
                            "WHERE idFile = ? AND iSource IN (20, 30) ORDER BY rowid", (KodiFileId,))
        return self.cursor.fetchall()

    def restore_authoritative_streams(self, KodiFileId, Streams):
        if not Streams:
            return
        StreamTypes = sorted({Stream[1] for Stream in Streams})
        Placeholders = ", ".join("?" for _ in StreamTypes)
        self.cursor.execute(f"DELETE FROM streamdetails WHERE idFile = ? AND iStreamType IN ({Placeholders})",
                            (KodiFileId, *StreamTypes))
        Placeholders = ", ".join("?" for _ in Streams[0])
        self.cursor.executemany(f"INSERT INTO streamdetails({self._stream_columns()}) VALUES ({Placeholders})",
                                ((KodiFileId, *Stream[1:]) for Stream in Streams))

    def add_streams(self, KodiFileId, videostream, audiostream, subtitlestream, runtime, Compare=False, DeleteExisting=True, *, PreserveKodiStreams=True):
        #FLAG_NONE = 0x0000
        #FLAG_DEFAULT = 0x0001
        #FLAG_DUB = 0x0002
        #FLAG_ORIGINAL = 0x0004
        #FLAG_COMMENT = 0x0008
        #FLAG_LYRICS = 0x0010
        #FLAG_KARAOKE = 0x0020
        #FLAG_FORCED = 0x0040
        #FLAG_HEARING_IMPAIRED = 0x0080
        #FLAG_VISUAL_IMPAIRED = 0x0100
        SQLData = []

        if utils.DatabaseFiles["video-version"] >= 149:
            for track in videostream:
                Flags = 0x0000

                if track['default']:
                    Flags |= 0x0001

                if track['hearingimpaired']:
                    Flags |= 0x0080

                SQLData.append((KodiFileId, 0, track['codec'], track['aspect'], track['width'], track['height'], runtime, track['stereomode'], track['language'], track['hdrtype'], None, None, None, None, track['hdrdetail'], 10, 2, Flags))

            for track in audiostream:
                Flags = 0x0000

                if track['default']:
                    Flags |= 0x0001

                if track['hearingimpaired']:
                    Flags |= 0x0080

                SQLData.append((KodiFileId, 1, None, None, None, None, None, None, None, None, track['codec'], track['channels'], track['language'], None, None, 10, 2, Flags))

            for track in subtitlestream:
                Flags = 0x0000

                if track['forced']:
                    Flags |= 0x0040

                if track['default']:
                    Flags |= 0x0001

                SQLData.append((KodiFileId, 2, None, None, None, None, None, None, None, None, None, None, None, track['language'], None, 10, 2, Flags))
        elif utils.DatabaseFiles["video-version"] >= 148:
            for track in videostream:
                SQLData.append((KodiFileId, 0, track['codec'], track['aspect'], track['width'], track['height'], runtime, track['stereomode'], track['language'], track['hdrtype'], None, None, None, None, track['hdrdetail'], 10, 2))

            for track in audiostream:
                SQLData.append((KodiFileId, 1, None, None, None, None, None, None, None, None, track['codec'], track['channels'], track['language'], None, None, 10, 2))

            for track in subtitlestream:
                if track['external'] == "0":
                    SQLData.append((KodiFileId, 2, None, None, None, None, None, None, None, None, None, None, None, track['language'], None, 10, 2))
        elif utils.DatabaseFiles["video-version"] >= 144:
            for track in videostream:
                SQLData.append((KodiFileId, 0, track['codec'], track['aspect'], track['width'], track['height'], runtime, track['stereomode'], track['language'], track['hdrtype'], None, None, None, None, track['hdrdetail']))

            for track in audiostream:
                SQLData.append((KodiFileId, 1, None, None, None, None, None, None, None, None, track['codec'], track['channels'], track['language'], None, None))

            for track in subtitlestream:
                if track['external'] == "0":
                    SQLData.append((KodiFileId, 2, None, None, None, None, None, None, None, None, None, None, None, track['language'], None))
        else:
            for track in videostream:
                SQLData.append((KodiFileId, 0, track['codec'], track['aspect'], track['width'], track['height'], runtime, track['stereomode'], track['language'], track['hdrtype'], None, None, None, None))

            for track in audiostream:
                SQLData.append((KodiFileId, 1, None, None, None, None, None, None, None, None, track['codec'], track['channels'], track['language'], None))

            for track in subtitlestream:
                if track['external'] == "0":
                    SQLData.append((KodiFileId, 2, None, None, None, None, None, None, None, None, None, None, None, track['language']))

        if not SQLData:
            if (DeleteExisting or Compare) and not PreserveKodiStreams:
                self.delete_streams(KodiFileId)
            return

        Columns = self._stream_columns()
        if DeleteExisting or Compare:
            PreserveKodiStreams = PreserveKodiStreams and utils.DatabaseFiles["video-version"] >= 148
            if PreserveKodiStreams:
                self.cursor.execute("SELECT DISTINCT iStreamType FROM streamdetails "
                                    "WHERE idFile = ? AND iSource IN (20, 30)", (KodiFileId,))
                NativeTypes = {StreamType for StreamType, in self.cursor.fetchall()}
                SQLData = [Stream for Stream in SQLData if Stream[1] not in NativeTypes]
            if Compare:
                SourceFilter = " AND (iSource IS NULL OR iSource NOT IN (20, 30))" if PreserveKodiStreams else ""
                Previous = self.cursor.execute(f"SELECT {Columns} FROM streamdetails WHERE idFile = ?{SourceFilter} ORDER BY rowid",
                                               (KodiFileId,)).fetchall()
                if Previous == SQLData:
                    return
            if PreserveKodiStreams:
                self.cursor.execute("DELETE FROM streamdetails WHERE idFile = ? AND (iSource IS NULL OR iSource NOT IN (20, 30))", (KodiFileId,))
            else:
                self.delete_streams(KodiFileId)
        if SQLData:
            Placeholders = ", ".join("?" for _ in SQLData[0])
            self.cursor.executemany(f"INSERT INTO streamdetails({Columns}) VALUES ({Placeholders})", SQLData)

    # stacked times
    def delete_stacktimes(self, KodiFileId):
        self.cursor.execute("DELETE FROM stacktimes WHERE idFile = ?", (KodiFileId,))

    def add_stacktimes(self, idFile, times):
        self.cursor.execute("INSERT OR REPLACE INTO stacktimes(idFile, times) VALUES (?, ?)", (idFile, times))

    # tags
    def get_add_tag(self, TagName):
        Cache = self.__dict__.setdefault("_TagIds", {})
        Cached = Cache.get(TagName)
        if Cached is not None:
            return Cached

        self.cursor.execute("SELECT tag_id FROM tag WHERE name = ?", (TagName,))
        Data = self.cursor.fetchone()

        if Data:
            TagId = Data[0]
        else:
            TagId = self._next_id("tag", "tag_id")
            self.cursor.execute("INSERT OR REPLACE INTO tag(tag_id, name) VALUES (?, ?)", (TagId, TagName))

        Cache[TagName] = TagId
        return TagId

    def update_tag(self, TagName, TagId):
        while True:
            try:
                self.cursor.execute("UPDATE tag SET name = ? WHERE tag_id = ?", (TagName, TagId))
                self._invalidate_cache("_TagIds")
                break
            except Exception:
                TagName += " "

            if len(TagName) >= 255:
                return

    def add_tag_link(self, TagId, MediaId, MediaType):
        self.cursor.execute("INSERT OR REPLACE INTO tag_link(tag_id, media_id, media_type) VALUES (?, ?, ?)", (TagId, MediaId, MediaType))

    def add_tag_links(self, Rows):
        self.cursor.executemany("INSERT OR REPLACE INTO tag_link(tag_id, media_id, media_type) VALUES (?, ?, ?)", Rows)

    def delete_library_links_tags(self, MediaId, MediaType, TagId):
        if TagId:
            self.cursor.execute("DELETE FROM tag_link WHERE tag_id = ? AND media_id = ? AND media_type = ?", (TagId, MediaId, MediaType))

    def delete_links_tags(self, MediaId, MediaType, KodiLibraryTagIds, All):
        if All:
            self.cursor.execute("DELETE FROM tag_link WHERE media_id = ? AND media_type = ?", (MediaId, MediaType))
        elif KodiLibraryTagIds:
            KodiLibraryTagIdsArray = ()

            for KodiLibraryTagId in KodiLibraryTagIds:
                KodiLibraryTagIdsArray += (KodiLibraryTagId[0], )

            Param = ",".join(len(KodiLibraryTagIdsArray) * ["?"]  )
            self.cursor.execute(f"DELETE FROM tag_link WHERE media_id = ? AND media_type = ? AND tag_id NOT IN ({Param})", (MediaId, MediaType) + KodiLibraryTagIdsArray)
        else: # Keep favorites tag
            self.cursor.execute("SELECT tag_id FROM tag_link WHERE media_id = ? AND media_type = ?", (MediaId, MediaType))
            TagIds = self.cursor.fetchall()

            for TagId in TagIds:
                self.cursor.execute("SELECT EXISTS(SELECT 1 FROM tag WHERE tag_id = ? AND name NOT LIKE ?)", (TagId[0], "% (Favorites)"))

                if self.cursor.fetchone()[0]:
                    self.cursor.execute("DELETE FROM tag_link WHERE tag_id = ? AND media_id = ? AND media_type = ?", (TagId[0], MediaId, MediaType))


    def delete_tag_by_Id(self, TagId):
        TagName = ""
        self.cursor.execute("SELECT name FROM tag WHERE tag_id = ?", (TagId,))
        Data = self.cursor.fetchone()

        if Data:
            TagName = Data[0]

        self.cursor.execute("DELETE FROM tag WHERE tag_id = ?", (TagId,))
        self.cursor.execute("DELETE FROM tag_link WHERE tag_id = ?", (TagId,))
        self._invalidate_cache("_TagIds")
        return TagName

    def add_link_tag(self, TagId, KodiItemId, KodiType):
        self.cursor.execute("INSERT OR REPLACE INTO tag_link(tag_id, media_id, media_type) VALUES (?, ?, ?)", (TagId, KodiItemId, KodiType)) # IGNORE required for stacked content

    def set_Favorite_Tag(self, IsFavorite, KodiItemId, KodiType):
        if KodiType == "tvshow":
            TagName = "TVShows (Favorites)"
        else:
            TagName = f"{KodiType[:1].upper() + KodiType[1:]}s (Favorites)"

        TagId = self.get_add_tag(TagName)

        if IsFavorite:
            self.add_link_tag(TagId, KodiItemId, KodiType)
        else:
            self.cursor.execute("DELETE FROM tag_link WHERE tag_id = ? AND media_type = ? AND media_id = ?", (TagId, KodiType, KodiItemId))

    def get_Tags(self, KodiItemId, KodiType):
        self.cursor.execute("SELECT tag_id FROM tag_link WHERE media_id = ? AND media_type = ?", (KodiItemId, KodiType))
        TagIds = self.cursor.fetchall()
        Tags = ()

        for Row in TagIds:
            self.cursor.execute("SELECT name FROM tag WHERE tag_id = ?", (Row[0],))
            TagData = self.cursor.fetchone()

            if TagData:
                Tags += (TagData[0],)

        return Tags

    # genres
    def get_genre_name(self, GenreId):
        self.cursor.execute("SELECT name FROM genre WHERE genre_id = ?", (GenreId,))
        Row = self.cursor.fetchone()
        return Row[0] if Row else ""

    def get_add_genre(self, GenreName):
        Cache = self.__dict__.setdefault("_GenreIds", {})
        Cached = Cache.get(GenreName)
        if Cached is not None:
            return Cached

        self.cursor.execute("SELECT genre_id FROM genre WHERE name = ?", (GenreName,))
        Data = self.cursor.fetchone()

        if Data:
            GenreId = Data[0]
        else:
            GenreId = self._next_id("genre", "genre_id")
            self.cursor.execute("INSERT INTO genre(genre_id, name) VALUES (?, ?)", (GenreId, GenreName))

        Cache[GenreName] = GenreId
        return GenreId

    def update_genre(self, GenreName, GenreId):
        self.cursor.execute("UPDATE OR IGNORE genre SET name = ? WHERE genre_id = ?", (GenreName, GenreId))
        self._invalidate_cache("_GenreIds")

    def add_genre_link(self, GenreId, MediaId, MediaType):
        self.cursor.execute("INSERT OR REPLACE INTO genre_link(genre_id, media_id, media_type) VALUES (?, ?, ?)", (GenreId, MediaId, MediaType))

    def add_genre_links(self, Rows):
        self.cursor.executemany("INSERT OR REPLACE INTO genre_link(genre_id, media_id, media_type) VALUES (?, ?, ?)", Rows)

    def delete_links_genres(self, Media_id, media_type):
        self.cursor.execute("DELETE FROM genre_link WHERE media_id = ? AND media_type = ?", (Media_id, media_type))


    def delete_genre_by_Id(self, GenreId):
        GenreName = ""
        self.cursor.execute("SELECT name FROM genre WHERE genre_id = ?", (GenreId,))
        Data = self.cursor.fetchone()

        if Data:
            GenreName = Data[0]

        self.cursor.execute("DELETE FROM genre_link WHERE genre_id = ?", (GenreId,))
        self.cursor.execute("DELETE FROM genre WHERE genre_id = ?", (GenreId,))
        self._invalidate_cache("_GenreIds")
        return GenreName

    # studios
    def get_add_studio(self, StudioName):
        Cache = self.__dict__.setdefault("_StudioIds", {})
        Cached = Cache.get(StudioName)
        if Cached is not None:
            return Cached

        self.cursor.execute("SELECT studio_id FROM studio WHERE name = ?", (StudioName,))
        Data = self.cursor.fetchone()

        if Data:
            StudioId = Data[0]
        else:
            StudioId = self._next_id("studio", "studio_id")
            self.cursor.execute("INSERT OR REPLACE INTO studio(studio_id, name) VALUES (?, ?)", (StudioId, StudioName))

        Cache[StudioName] = StudioId
        return StudioId

    def update_studio(self, StudioName, StudioId):
        self.cursor.execute("UPDATE OR IGNORE studio SET name = ? WHERE studio_id = ?", (StudioName, StudioId))
        self._invalidate_cache("_StudioIds")

    def add_studio_link(self, GenreId, MediaId, MediaType):
        self.cursor.execute("INSERT OR REPLACE INTO studio_link(studio_id, media_id, media_type) VALUES (?, ?, ?)", (GenreId, MediaId, MediaType))

    def add_studio_links(self, Rows):
        self.cursor.executemany("INSERT OR REPLACE INTO studio_link(studio_id, media_id, media_type) VALUES (?, ?, ?)", Rows)

    def delete_links_studios(self, Media_id, media_type):
        self.cursor.execute("DELETE FROM studio_link WHERE media_id = ? AND media_type = ?", (Media_id, media_type))

    def delete_studio_by_Id(self, StudioId):
        StudioName = ""
        self.cursor.execute("SELECT name FROM studio WHERE studio_id = ?", (StudioId,))
        Data = self.cursor.fetchone()

        if Data:
            StudioName = Data[0]

        self.cursor.execute("DELETE FROM studio_link WHERE studio_id = ?", (StudioId,))
        self.cursor.execute("DELETE FROM studio WHERE studio_id = ?", (StudioId,))
        self._invalidate_cache("_StudioIds")
        return StudioName


    # ratings
    def delete_ratings(self, Media_id, media_type, All=True):
        self.restore_native_indexes(("ix_rating",))
        if All:
            self.cursor.execute("DELETE FROM rating WHERE media_id = ? AND media_type = ?", (Media_id, media_type))
        else:
            self.cursor.execute("DELETE FROM rating WHERE media_id = ? AND media_type = ? AND rating_type = ?", (Media_id, media_type, "default"))

    def add_ratings(self, KodiItemId, media_type, rating_type, Rating):
        if Rating:
            rating_id = self._next_id("rating", "rating_id")
            self.cursor.execute("INSERT INTO rating(rating_id, media_id, media_type, rating_type, rating) VALUES (?, ?, ?, ?, ?)", (rating_id, KodiItemId, media_type, rating_type, Rating))
            return rating_id

        return None

    # uniqueid
    def delete_uniqueids(self, Media_id, media_type):
        self.restore_native_indexes(("ix_uniqueid1", "ix_uniqueid2"))
        self.cursor.execute("DELETE FROM uniqueid WHERE media_id = ? AND media_type = ?", (Media_id, media_type))

    def add_uniqueids(self, KodiItemId, ProviderIds, MediaId, DefaulId):
        SQLData = []
        SQLData1 = ()

        for Provider, Value in list(ProviderIds.items()):
            if not Value:
                continue

            Provider = Provider.lower()

            if Provider in ("facebook", "instagram", "official website", "x (twitter)", "twitter", "x", "fan site", "wikipedia"):
                continue

            if Provider == DefaulId:
                SQLData1 = (KodiItemId, MediaId, Value, Provider)
            else:
                SQLData.append((KodiItemId, MediaId, Value, Provider))

        AllRows = []
        if SQLData1:
            UniqueId = self._next_id("uniqueid", "uniqueid_id")
            AllRows.append((UniqueId,) + SQLData1)
        else:
            UniqueId = None

        for Row in SQLData:
            AllRows.append((self._next_id("uniqueid", "uniqueid_id"),) + Row)

        if AllRows:
            self.cursor.executemany("INSERT INTO uniqueid(uniqueid_id, media_id, media_type, value, type) VALUES (?, ?, ?, ?, ?)", AllRows)

        del SQLData
        del SQLData1
        return UniqueId

    def get_movie_tmdb_ids(self):
        self.cursor.execute("SELECT media_id, value FROM uniqueid WHERE media_type = 'movie' AND type = 'tmdb' AND value IS NOT NULL")
        TmdbIds = {}
        for KodiId, TmdbId in self.cursor:
            TmdbId = TmdbId.strip()
            if TmdbId.isascii() and TmdbId.isdecimal() and int(TmdbId) > 0:
                TmdbIds[KodiId] = str(int(TmdbId))
        return TmdbIds

    def get_UniqueIds(self, KodiItemId, KodiType):
        self.restore_native_indexes(("ix_uniqueid1", "ix_uniqueid2"))
        self.cursor.execute("SELECT type, value FROM uniqueid WHERE media_id = ? AND media_type = ?", (KodiItemId, KodiType))
        UniqueIdData = self.cursor.fetchall()
        UniqueIds = {}

        for Row in UniqueIdData:
            UniqueIds[Row[0]] = Row[1]

        return UniqueIds

    # bookmarks

    def delete_bookmark(self, KodiFileId, BookmarkType):
        self.cursor.execute("DELETE FROM bookmark WHERE idFile = ? AND type = ?", (KodiFileId, BookmarkType))

    def add_bookmarks(self, KodiFileId, RunTimeTicks, KodiChapters):
        SQLData = []

        for StartPositionTicks, Image in list(KodiChapters.items()):
            SQLData.append((KodiFileId, StartPositionTicks, RunTimeTicks, Image, "VideoPlayer", 0))

        if SQLData:
            self.cursor.executemany("INSERT INTO bookmark(idFile, timeInSeconds, totalTimeInSeconds, thumbNailImage, player, type) VALUES (?, ?, ?, ?, ?, ?)", SQLData)

        del SQLData

    def replace_synced_chapters(self, KodiFileId, Runtime, Chapters):
        # Kodi stores manual bookmarks in type 0 too. Gen identifies its chapter
        # thumbnails by their image provider prefix.
        Predicate = """idFile = ? AND type = 0 AND
            (thumbNailImage LIKE 'image://emby@%' OR thumbNailImage LIKE 'image://epg@%')"""
        self.cursor.execute(f"SELECT timeInSeconds, totalTimeInSeconds, thumbNailImage FROM bookmark WHERE {Predicate}", (KodiFileId,))
        Previous = self.cursor.fetchall()
        Updated = [(Position, Runtime, Image) for Position, Image in Chapters.items()]
        if len(Previous) == len(Updated) and set(Previous) == set(Updated):
            return
        self.cursor.execute(f"DELETE FROM bookmark WHERE {Predicate}", (KodiFileId,))
        self.add_bookmarks(KodiFileId, Runtime, Chapters)

    def delete_movie_resume_bookmarks(self, KodiItemId):
        self.cursor.execute(
            "DELETE FROM bookmark WHERE type = 1 AND idFile IN "
            "(SELECT idFile FROM videoversion WHERE idMedia = ? AND media_type = 'movie' AND itemType = ?)",
            (KodiItemId, VideoversionTypes["regular"]))
        return self.cursor.rowcount > 0

    def fill_resume_bookmark_duration(self, KodiFileId, Runtime):
        if Runtime and Runtime > 0:
            self.cursor.execute(
                "UPDATE bookmark SET totalTimeInSeconds = ? WHERE idFile = ? AND type = 1 "
                "AND COALESCE(totalTimeInSeconds, 0) <= 0 AND timeInSeconds > 0 AND timeInSeconds < ?",
                (Runtime, KodiFileId, Runtime))

    def update_bookmark_playstate(self, KodiFileId, playcount=_UNCHANGED, date_played=_UNCHANGED,
                                  Progress=_UNCHANGED, Runtime=None, *, MarkPlayed=False):
        Update = False

        if Progress is not self._UNCHANGED:
            self.cursor.execute("SELECT timeInSeconds, totalTimeInSeconds FROM bookmark WHERE idFile = ? AND type = 1", (KodiFileId,))
            Data = self.cursor.fetchone()
            if Data:
                if not Progress:
                    self.cursor.execute("DELETE FROM bookmark WHERE idFile = ? AND type = 1", (KodiFileId,))
                    Update = True
                elif Data[0] != Progress or (Runtime and (Data[1] or 0) <= 0):
                    self.cursor.execute("UPDATE bookmark SET timeInSeconds = ?, totalTimeInSeconds = ? WHERE idFile = ? AND type = 1",
                                        (Progress, Runtime or Data[1], KodiFileId))
                    Update = True
            elif Progress:
                self.cursor.execute("INSERT INTO bookmark(idFile, timeInSeconds, totalTimeInSeconds, player, type) VALUES (?, ?, ?, ?, 1)", (KodiFileId, Progress, Runtime, "VideoPlayer"))
                Update = True

        if playcount is self._UNCHANGED and date_played is self._UNCHANGED and not MarkPlayed:
            return Update

        # Update playcounter and last played date
        self.cursor.execute("SELECT playCount, lastPlayed FROM files WHERE idFile = ?", (KodiFileId,))
        Data = self.cursor.fetchone()

        if Data:
            CurrentPlayCount, CurrentLastPlayed = Data
            if playcount is self._UNCHANGED:
                playcount = (CurrentPlayCount or 1) if MarkPlayed else CurrentPlayCount
            if date_played is self._UNCHANGED:
                date_played = CurrentLastPlayed
            if (playcount, date_played) != Data:
                self.cursor.execute("UPDATE files SET playCount = ?, lastPlayed = ? WHERE idFile = ?", (playcount, date_played, KodiFileId))

            if (CurrentPlayCount != playcount) and ((CurrentPlayCount and playcount and playcount -1 != CurrentPlayCount) or (not playcount and CurrentPlayCount) or (not CurrentPlayCount and playcount)):
                Update = True
        else:
            xbmc.log(f"EMBY.database.video_db: update_bookmark_playstate, idFile not found {KodiFileId}", xbmc.LOGERROR)

        return Update

    # countries
    def get_missing_series_countries(self, KodiIds):
        self.cursor.execute("""
            SELECT u.media_id, u.value FROM uniqueid u JOIN tvshow t ON t.idShow = u.media_id
            WHERE u.media_type = 'tvshow' AND u.type = 'tmdb' AND u.value IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM country_link c
                            WHERE c.media_type = 'tvshow' AND c.media_id = u.media_id)
        """)
        Missing = {}
        for KodiId, TmdbId in self.cursor:
            if KodiId in KodiIds and TmdbId.isascii() and TmdbId.isdecimal() and int(TmdbId) > 0:
                Missing.setdefault(TmdbId, []).append(KodiId)
        return Missing

    def fill_series_countries(self, KodiId, TmdbId, Countries):
        # The show may have been refreshed or replaced while TMDb was being queried.
        self.cursor.execute("""
            SELECT 1 FROM uniqueid WHERE media_type = 'tvshow' AND media_id = ?
            AND type = 'tmdb' AND value = ? AND NOT EXISTS (
                SELECT 1 FROM country_link WHERE media_type = 'tvshow' AND media_id = ?)
        """, (KodiId, TmdbId, KodiId))
        if self.cursor.fetchone():
            self.add_countries_and_links(Countries, KodiId, "tvshow")

    def delete_links_countries(self, Media_id, media_type):
        self.cursor.execute("DELETE FROM country_link WHERE media_id = ? AND media_type = ?", (Media_id, media_type))

    def add_countries_and_links(self, ProductionLocations, media_id, media_type):
        if not ProductionLocations:
            return
        Cache = self.__dict__.setdefault("_CountryIds", {})
        SQLData = []

        for CountryName in ProductionLocations:
            CountryId = Cache.get(CountryName)
            if CountryId is None:
                self.cursor.execute("SELECT country_id FROM country WHERE name = ?", (CountryName,))
                Data = self.cursor.fetchone()

                if Data:
                    CountryId = Data[0]
                else:
                    CountryId = self._next_id("country", "country_id")
                    self.cursor.execute("INSERT INTO country(country_id, name) VALUES (?, ?)", (CountryId, CountryName))
                Cache[CountryName] = CountryId

            SQLData.append((CountryId, media_id, media_type))

        if SQLData:
            self.cursor.executemany("INSERT OR REPLACE INTO country_link(country_id, media_id, media_type) VALUES (?, ?, ?)", SQLData)

        del SQLData

    # settings
    def get_FileSettings(self, KodiFileId):
        self.cursor.execute("SELECT idFile, Deinterlace, ViewMode, ZoomAmount, PixelRatio, VerticalShift, AudioStream, SubtitleStream, SubtitleDelay, SubtitlesOn, Brightness, Contrast, Gamma, VolumeAmplification, AudioDelay, ResumeTime, Sharpness, NoiseReduction, NonLinStretch, PostProcess, ScalingMethod, StereoMode, StereoInvert, VideoStream, TonemapMethod, TonemapParam, Orientation, CenterMixLevel FROM settings WHERE idFile = ?", (KodiFileId,))
        return self.cursor.fetchone()


    def get_Progress(self, KodiFileId):
        self.cursor.execute("SELECT playCount, lastPlayed FROM files WHERE idFile = ?", (KodiFileId,))
        FileInfo = self.cursor.fetchone()

        if FileInfo:
            self.cursor.execute("SELECT timeInSeconds FROM bookmark WHERE idFile = ? AND type = ?", (KodiFileId, 1))
            Progress = self.cursor.fetchone()

            if Progress:
                return True, Progress[0], FileInfo[0], FileInfo[1]

            return True, 0, FileInfo[0], FileInfo[1]

        return False, None, None, None

    # Path
    def delete_path(self, Path):
        self.cursor.execute("DELETE FROM path WHERE strPath = ?", (Path,))
        self._invalidate_cache("_PathIds")


    def enable_fresh_path_fastpath(self):
        ProxyPrefix = getattr(utils, "ProxyBaseUrl", "")
        if not ProxyPrefix:
            self._FreshPathTable = False
            return
        DynamicPrefix = f"{ProxyPrefix}dynamic/"
        self.cursor.execute(
            "SELECT 1 FROM path WHERE substr(strPath, 1, ?) = ? AND substr(strPath, 1, ?) != ? LIMIT 1",
            (len(ProxyPrefix), ProxyPrefix, len(DynamicPrefix), DynamicPrefix),
        )
        self._FreshPathTable = self.cursor.fetchone() is None

    @staticmethod
    def _is_unique_proxy_path(Path):
        ProxyPrefix = getattr(utils, "ProxyBaseUrl", "")
        if not ProxyPrefix or not Path or not Path.startswith(ProxyPrefix):
            return False
        Base = Path.partition("|")[0]
        if not Base.endswith("/"):
            return False
        Tail = Base[:-1].rsplit("/", 1)[-1]
        Parts = Tail.split("-", 3)
        return (len(Parts) >= 4
                and Parts[0] in ("m", "e", "v", "M")
                and Parts[1].isdigit() and Parts[1] != "0"
                and Parts[2].isdigit() and Parts[2] != "0")

    def get_add_path(self, Path, MediaType, LinkId=None):
        IsUniqueProxyPath = self._is_unique_proxy_path(Path)
        if IsUniqueProxyPath and self.__dict__.get("_FreshPathTable"):
            KodiPathId = self._next_id("path", "idPath")

            if MediaType:
                self.cursor.execute("INSERT INTO path(idPath, strPath, strContent, strScraper, noUpdate, idParentPath) VALUES (?, ?, ?, ?, ?, ?)", (KodiPathId, Path, MediaType, 'metadata.local', 1, LinkId))
            else:
                self.cursor.execute("INSERT INTO path(idPath, strPath, strContent, strScraper, noUpdate, idParentPath) VALUES (?, ?, ?, ?, ?, ?)", (KodiPathId, Path, MediaType, None, 1, LinkId))

            return KodiPathId

        Cache = self.__dict__.setdefault("_PathIds", {})
        if not IsUniqueProxyPath:
            Cached = Cache.get(Path)
            if Cached is not None:
                return Cached

        self.cursor.execute("SELECT idPath FROM path WHERE strPath = ?", (Path,))
        Data = self.cursor.fetchone()

        if Data:
            KodiPathId = Data[0]
        else:
            KodiPathId = self._next_id("path", "idPath")

            if MediaType:
                self.cursor.execute("INSERT INTO path(idPath, strPath, strContent, strScraper, noUpdate, idParentPath) VALUES (?, ?, ?, ?, ?, ?)", (KodiPathId, Path, MediaType, 'metadata.local', 1, LinkId))
            else:
                self.cursor.execute("INSERT INTO path(idPath, strPath, strContent, strScraper, noUpdate, idParentPath) VALUES (?, ?, ?, ?, ?, ?)", (KodiPathId, Path, MediaType, None, 1, LinkId))

        if not IsUniqueProxyPath:
            if len(Cache) >= 32768:
                Cache.clear()
            Cache[Path] = KodiPathId
        return KodiPathId
