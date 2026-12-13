"""Internal paging policy. Edit these constants for controlled comparisons.

These values do not read Kodi settings, including values saved by older builds.
"""

DEFAULT_PAGE_SIZE = 500
PAGE_SIZE_OVERRIDES = {
    "episode": 1000,
    "audio": 1000,
    "musicartist": 1000,
    "season": 1000,
    "musicalbum": 1000,
    "boxset": 1000,
    "genre": 1000,
    "musicgenre": 1000,
    "tag": 1000,
    "studio": 1000,
    "playlist": 1000,
    "folder": 5000,
    "person": 5000,
}
MAX_URI_LENGTH = 1500

# Change discovery and box-set member prefetch use separate pools of this size.
# Both feed results in source order so database writes stay serial.
CHANGE_QUERY_WORKERS = 4
CHANGE_PAGE_SIZE = 2000
VIDEO_CHANGE_PAGE_SIZE = CHANGE_PAGE_SIZE


def get_limit(media_type):
    media_type = (media_type or "").lower()
    return PAGE_SIZE_OVERRIDES.get(media_type, DEFAULT_PAGE_SIZE)
