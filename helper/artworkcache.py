import xbmc
from database import dbio
from . import utils


def delete_artworkcache_watchdog():
    RetryDelay = 1
    while True:
        if utils.sleep(RetryDelay):
            return

        if delete_artworkcache():
            RetryDelay = 1
        else:
            RetryDelay = min(30, 5 if RetryDelay < 5 else RetryDelay * 2)

def delete_artworkcache():
    with utils.SafeLock(utils.ArtworkDeleteLock):
        if not utils.ArtworkDelete:
            return True
        Pending = set(utils.ArtworkDelete)
        utils.ArtworkDelete.clear()

    SQLs = {}
    try:
        for Database in ("video", "music"):
            if not Pending or not utils.DatabaseFiles.get(Database):
                continue
            KodiDb = dbio.DBOpenRO(Database, "artwork_cache", Timeout=1)
            try:
                Pending.difference_update(KodiDb.common_db.referenced_artwork(Pending))
            finally:
                dbio.DBCloseRO(Database, "artwork_cache")

        if not Pending:
            return True

        Urls = list(Pending)
        dbio.DBOpenRW("texture", "artwork_cache", SQLs)
        try:
            for Index in range(0, len(Urls), 500):
                for CachedUrl, in SQLs['texture'].delete_textures(Urls[Index:Index + 500]):
                    Path = f"{utils.FolderUserdataThumbnails}{CachedUrl}"
                    utils.delFile(Path)
                    utils.delFile(f"{Path.rsplit('.', 1)[0]}.dds")
        except Exception:
            dbio.DBCloseRW("texture", "artwork_cache", SQLs, Commit=False)
            raise
        dbio.DBCloseRW("texture", "artwork_cache", SQLs)
        return True
    except Exception as Error:
        with utils.SafeLock(utils.ArtworkDeleteLock):
            utils.ArtworkDelete.update(Pending)
        xbmc.log(f"EMBY.helper.artworkcache: Texture cleanup deferred: {type(Error).__name__}", xbmc.LOGWARNING)
        return False
