from helper import utils


def join_media_path(Path, Filename):
    if Filename.startswith(("stack://", "plugin://")):
        return Filename
    if "://" in Path:
        Folder, Separator, Options = Path.partition("|")
        return Folder + Filename + Separator + Options
    return Path + Filename


class CommonDatabase:
    def __init__(self, cursor):
        self.cursor = cursor
        self.PendingArtworkDelete = set()


    # reset
    def delete_tables(self, DatabaseName):
        utils.create_ProgressBar("delete_tables", utils.Translate(33199), f"{utils.Translate(33415)}-{DatabaseName} {utils.Translate(33416)}")

        # Temporay remove triggers
        self.cursor.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'")
        Triggers = self.cursor.fetchall()

        for Trigger in Triggers:
            self.cursor.execute(f"DROP TRIGGER {Trigger[0]}")

        # Temporay remove Indices
        self.cursor.execute("SELECT name, sql FROM sqlite_master WHERE type='index'")
        Indexs = self.cursor.fetchall()

        for Index in Indexs:
            if not Index[0].startswith("sqlite_autoindex"):
                self.cursor.execute(f"DROP INDEX {Index[0]}")

        # Delete tables
        self.cursor.execute("SELECT tbl_name FROM sqlite_master WHERE type='table'")
        Tables = self.cursor.fetchall()
        Counter = 0

        if Tables:
            Increment = 100.0 / len(Tables)

            for Table in Tables:
                Counter += 1
                utils.update_ProgressBar("delete_tables", Counter * Increment, utils.Translate(33199), f"{utils.Translate(33415)}-{DatabaseName} {utils.Translate(33416)}: {Table[0]}")

                if Table[0] not in ('version', 'versiontagscan', 'videoversiontype'):
                    self.cursor.execute(f"DELETE FROM {Table[0]}")

        # reading triggers
        for Trigger in Triggers:
            self.cursor.execute(Trigger[1])

        # reading index
        for Index in Indexs:
            if not Index[0].startswith("sqlite_autoindex"):
                self.cursor.execute(Index[1])

        utils.close_ProgressBar("delete_tables")

    # artwork
    def delete_artwork(self, KodiId, KodiType):
        self.cursor.execute("SELECT DISTINCT url FROM art WHERE media_id = ? AND media_type = ? AND type != 'favourite'", (KodiId, KodiType))
        self.PendingArtworkDelete.update(Url for Url, in self.cursor if Url)
        self.cursor.execute("DELETE FROM art WHERE media_id = ? AND media_type = ?", (KodiId, KodiType))


    @staticmethod
    def artwork_rows(KodiArtworks):
        Rows = [(Name, Url) for Name, Url in KodiArtworks.items() if Name not in ("fanart", "favourite") and Url]
        Rows.extend(KodiArtworks.get("fanart", {}).items())
        return Rows

    def add_artwork(self, KodiArtworks, KodiId, KodiType):
        Rows = self.artwork_rows(KodiArtworks)
        if Rows:
            self.cursor.executemany("INSERT INTO art(media_id, media_type, type, url) VALUES (?, ?, ?, ?)",
                                    ((KodiId, KodiType, Name, Url) for Name, Url in Rows))

    def add_artwork_rows(self, Rows):
        if Rows:
            self.cursor.executemany("INSERT INTO art(media_id, media_type, type, url) VALUES (?, ?, ?, ?)", Rows)

    def replace_artwork(self, KodiArtworks, KodiId, KodiType):
        Rows = self.artwork_rows(KodiArtworks)
        self.cursor.execute("SELECT type, url FROM art WHERE media_id = ? AND media_type = ?", (KodiId, KodiType))
        Previous = self.cursor.fetchall()
        if len(Previous) == len(Rows) and set(Previous) == set(Rows):
            return

        self.cursor.execute("DELETE FROM art WHERE media_id = ? AND media_type = ?", (KodiId, KodiType))
        if Rows:
            self.cursor.executemany("INSERT INTO art(media_id, media_type, type, url) VALUES (?, ?, ?, ?)",
                                    ((KodiId, KodiType, Name, Url) for Name, Url in Rows))

        Obsolete = {Url for Name, Url in Previous if Name != "favourite" and Url} - {Url for _, Url in Rows}
        self.PendingArtworkDelete.update(Obsolete)

    def referenced_artwork(self, Urls):
        # Kodi indexes art by media ID. Test all candidates in one pass over art.
        self.cursor.execute("CREATE TEMP TABLE IF NOT EXISTS EmbyArtworkCandidates(url TEXT PRIMARY KEY) WITHOUT ROWID")
        self.cursor.execute("DELETE FROM EmbyArtworkCandidates")
        self.cursor.executemany("INSERT INTO EmbyArtworkCandidates VALUES (?)", ((Url,) for Url in Urls))
        self.cursor.execute("SELECT DISTINCT url FROM art WHERE type != 'favourite' AND url IN (SELECT url FROM EmbyArtworkCandidates)")
        return {Url for Url, in self.cursor}

    def get_artwork(self, KodiItemId, ContentType, PrefixKey):
        if not KodiItemId:
            return {}

        Artwork = {}
        self.cursor.execute("SELECT type, url FROM art WHERE media_id = ? AND media_type = ?", (KodiItemId, ContentType))
        ArtworksData = self.cursor.fetchall()

        for ArtworkData in ArtworksData:
            Artwork[f"{PrefixKey}{ArtworkData[0]}"] = ArtworkData[1]

        return Artwork
