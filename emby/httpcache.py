import threading
from time import monotonic
from helper import utils

CacheLock = threading.Lock()
CacheByHTTPRequest = {}
RetryWindow = 1.0


def get(HTTPRequest):
    with utils.SafeLock(CacheLock):
        Entry = CacheByHTTPRequest.get(HTTPRequest)
        if Entry:
            Now = monotonic()
            Expires, MetaData, Response = Entry
            if Now < Expires:
                CacheByHTTPRequest[HTTPRequest] = (Now + RetryWindow, MetaData, Response)
                return MetaData, Response
            del CacheByHTTPRequest[HTTPRequest]

    return ""


def add(MetaData, Response):
    with utils.SafeLock(CacheLock):
        CacheByHTTPRequest[MetaData['Payload']] = (monotonic() + RetryWindow, MetaData, Response)


def delete(PlaySessionId):
    # A newer play may have replaced the entry for this same URL.
    with utils.SafeLock(CacheLock):
        for Path, (_, MetaData, _) in list(CacheByHTTPRequest.items()):
            if MetaData['PlaySessionId'] == PlaySessionId:
                del CacheByHTTPRequest[Path]


def expire():
    if CacheByHTTPRequest:
        Now = monotonic()
        with utils.SafeLock(CacheLock):
            for Path, (Expires, _, _) in list(CacheByHTTPRequest.items()):
                if Now >= Expires:
                    del CacheByHTTPRequest[Path]
