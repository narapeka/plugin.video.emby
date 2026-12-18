import json
import threading
from time import monotonic
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit
import uuid
import socket
import sqlite3
import xbmc
import xbmcgui
import xbmcplugin
import xbmcvfs
from database import dbio
from emby import metadata, httpcache
from hooks import open_listener
from helper import utils, context, playerops, pluginmenu, player, xmls, queue, versions, artwork, cache, similar
sendOK = 'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: 0\r\n\r\n'.encode()
sendNotFound = 'HTTP/1.1 404 Not Found\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: 0\r\n\r\n'.encode()
sendHeadNotImplemented = 'HTTP/1.1 501 Not Implemented\r\nServer: Emby-Next-Gen\r\nConnection: close\r\n\r\n'.encode()
sendHeadPicture = 'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Type: image/jpeg\r\nAccept-Ranges: none\r\n\r\n'.encode()
sendHeadAudio = 'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Type: audio/unknown\r\nAccept-Ranges: none\r\n\r\n'.encode()
sendHeadVideo = 'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Type: video/unknown\r\nAccept-Ranges: none\r\n\r\n'.encode()
Running = False
Socket = None
ServiceLock = threading.Lock()
ServerWaits = {}
DelayedContent = {}
EpisodeSelectionLock = threading.Lock()
EpisodeSelections = {}
EpisodeSelectionsByToken = {}
EpisodeVersionRequests = tuple(f"{Method} {metadata.EpisodeVersionApi}".encode() for Method in ("GET", "HEAD"))
SimilarRequests = tuple(f"{Method} {similar.API_PATH}".encode() for Method in ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"))
ApiVersionProperty = "EmbyPluginX"
EpisodeRetryWindow = 1.0
EpisodeStopTimeout = 0.3
EpisodeResponseLifetime = 5.0
EmbyIdCurrentlyPlaying = 0
MaxWorkers = utils.WebserviceWorkers
WorkerQueue = queue.Queue()
AsyncCommandQueue = queue.Queue()


class DelayedResponse:
    def __init__(self, Token):
        self.Token = Token
        self.Clients = {}
        self.Response = None
        self.Expires = None
        self.Remaining = None

    def redirect(self):
        return f"HTTP/1.1 307 Temporary Redirect\r\nServer: Emby-Next-Gen\r\nLocation: http://127.0.0.1:57342/delayed_content/{self.Token}\r\nConnection: close\r\nContent-Length: 0\r\nAccept-Ranges: none\r\n\r\n".encode()

    def send(self, client):
        # A disconnected reader must not consume a retry.
        client.sendall(self.Response)
        with ServiceLock:
            self.Remaining -= 1
            if self.Remaining == 0:
                DelayedContent.pop(self.Token, None)


class EpisodeSelection:
    def __init__(self, MetaData):
        self.Payload = MetaData['Payload']
        self.KodiId = int(MetaData['KodiId'])
        self.Token = f"episode-{MetaData['ETag']}"
        self.Ready = threading.Event()
        self.Response = sendNotFound
        self.Cancelled = False
        self.ReuseUntil = None
        self.Expires = None

# Load binary files once
BlackMP4 = utils.readFileBinary("special://home/addons/plugin.service.emby-next-gen/resources/black.mp4")
BlackMKV = utils.readFileBinary("special://home/addons/plugin.service.emby-next-gen/resources/black.mkv")
BlackAVI = utils.readFileBinary("special://home/addons/plugin.service.emby-next-gen/resources/black.avi")
BlackWEBM = utils.readFileBinary("special://home/addons/plugin.service.emby-next-gen/resources/black.webm")
BlackMOV = utils.readFileBinary("special://home/addons/plugin.service.emby-next-gen/resources/black.mov")
BlackTS = utils.readFileBinary("special://home/addons/plugin.service.emby-next-gen/resources/black.ts")
BlackMPEG = utils.readFileBinary("special://home/addons/plugin.service.emby-next-gen/resources/black.mpeg")
BlackWMV = utils.readFileBinary("special://home/addons/plugin.service.emby-next-gen/resources/black.wmv")
BlackOGV = utils.readFileBinary("special://home/addons/plugin.service.emby-next-gen/resources/black.ogv")
Black3GP = utils.readFileBinary("special://home/addons/plugin.service.emby-next-gen/resources/black.3gp")
BlackVOB = utils.readFileBinary("special://home/addons/plugin.service.emby-next-gen/resources/black.vob")
BlackFLV = utils.readFileBinary("special://home/addons/plugin.service.emby-next-gen/resources/black.flv")
BlackMXF = utils.readFileBinary("special://home/addons/plugin.service.emby-next-gen/resources/black.mxf")
BlackASF = utils.readFileBinary("special://home/addons/plugin.service.emby-next-gen/resources/black.asf")

# Generate HTTP responses
sendBlackMP4 = f'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: {len(BlackMP4)}\r\nContent-Type: video/mp4\r\nAccept-Ranges: none\r\n\r\n'.encode() + BlackMP4
sendBlackMKV = f'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: {len(BlackMKV)}\r\nContent-Type: video/x-matroska\r\nAccept-Ranges: none\r\n\r\n'.encode() + BlackMKV
sendBlackAVI = f'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: {len(BlackAVI)}\r\nContent-Type: video/x-msvideo\r\nAccept-Ranges: none\r\n\r\n'.encode() + BlackAVI
sendBlackWEBM = f'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: {len(BlackWEBM)}\r\nContent-Type: video/webm\r\nAccept-Ranges: none\r\n\r\n'.encode() + BlackWEBM
sendBlackMOV = f'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: {len(BlackMOV)}\r\nContent-Type: video/quicktime\r\nAccept-Ranges: none\r\n\r\n'.encode() + BlackMOV
sendBlackTS = f'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: {len(BlackTS)}\r\nContent-Type: video/mp2t\r\nAccept-Ranges: none\r\n\r\n'.encode() + BlackTS
sendBlackMPEG = f'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: {len(BlackMPEG)}\r\nContent-Type: video/mpeg\r\nAccept-Ranges: none\r\n\r\n'.encode() + BlackMPEG
sendBlackWMV = f'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: {len(BlackWMV)}\r\nContent-Type: video/x-ms-wmv\r\nAccept-Ranges: none\r\n\r\n'.encode() + BlackWMV
sendBlackOGV = f'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: {len(BlackOGV)}\r\nContent-Type: video/ogg\r\nAccept-Ranges: none\r\n\r\n'.encode() + BlackOGV
sendBlack3GP = f'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: {len(Black3GP)}\r\nContent-Type: video/3gpp\r\nAccept-Ranges: none\r\n\r\n'.encode() + Black3GP
sendBlackVOB = f'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: {len(BlackVOB)}\r\nContent-Type: video/dvd\r\nAccept-Ranges: none\r\n\r\n'.encode() + BlackVOB
sendBlackFLV = f'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: {len(BlackFLV)}\r\nContent-Type: video/x-flv\r\nAccept-Ranges: none\r\n\r\n'.encode() + BlackFLV
sendBlackMXF = f'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: {len(BlackMXF)}\r\nContent-Type: application/mxf\r\nAccept-Ranges: none\r\n\r\n'.encode() + BlackMXF
sendBlackASF = f'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: {len(BlackASF)}\r\nContent-Type: video/x-ms-asf\r\nAccept-Ranges: none\r\n\r\n'.encode() + BlackASF

def get_MediaHandler(Payload):
    p = Payload.lower()

    if p.endswith(".mp4") or p.endswith(".m4v"):
        return sendBlackMP4

    if p.endswith(".mkv"):
        return sendBlackMKV

    if p.endswith(".avi"):
        return sendBlackAVI

    if p.endswith(".ts") or p.endswith(".m2ts") or p.endswith(".mts"):
        return sendBlackTS

    if p.endswith(".mpg") or p.endswith(".mpeg") or p.endswith(".mpe"):
        return sendBlackMPEG

    if p.endswith(".webm"):
        return sendBlackWEBM

    if p.endswith(".mov"):
        return sendBlackMOV

    if p.endswith(".wmv"):
        return sendBlackWMV

    if p.endswith(".ogv"):
        return sendBlackOGV

    if p.endswith(".3gp"):
        return sendBlack3GP

    if p.endswith(".flv"):
        return sendBlackFLV

    if p.endswith(".mxf"):
        return sendBlackMXF

    if p.endswith(".vob"):
        return sendBlackVOB

    if p.endswith(".asf"):
        return sendBlackASF

    return sendBlackMP4

def start(LocalSocket=None):
    global Running
    global Socket

    with ServiceLock:
        if Running:
            return True

        HomeWindow = xbmcgui.Window(10000)
        HomeWindow.clearProperty(ApiVersionProperty)
        Socket = LocalSocket or open_listener()
        if not Socket:
            return False

        Running = True

        for WorkerNumber in range(MaxWorkers):
            utils.start_thread(worker_Query, (WorkerNumber,))

        utils.start_thread(Listen, ())
        utils.start_thread(AsyncCommands, ())
        # EmbyPluginX advertises the local v1 API. Waiting for a server login
        # here would send early episode plays down Kodi's legacy picker path.
        HomeWindow.setProperty(ApiVersionProperty, "1")
        return True

def close():
    global Running

    with ServiceLock:
        xbmcgui.Window(10000).clearProperty(ApiVersionProperty)

        if not Running:
            return

        Running = False
        for Wait in ServerWaits.values():
            if Wait.Client:
                Wait.Client.close()
        ServerWaits.clear()
        for Pending in DelayedContent.values():
            for Client in Pending.Clients:
                Client.close()
        DelayedContent.clear()
        with EpisodeSelectionLock:
            for Selection in EpisodeSelectionsByToken.values():
                Selection.Ready.set()
            EpisodeSelections.clear()
            EpisodeSelectionsByToken.clear()
        AsyncCommandQueue.put("QUIT")

        for _ in range(MaxWorkers):
            WorkerQueue.put("QUIT")

        try:
            Socket.close()
        except Exception:
            pass


def Listen():
    while not utils.SystemShutdown and Running:
        httpcache.expire()
        if EpisodeSelectionsByToken:
            expire_episode_selections()
        if DelayedContent:
            expire_delayed_content()
        if ServerWaits:
            resume_server_requests()

        try:
            ClientSocket, _ = Socket.accept()
        except OSError:
            continue

        with ServiceLock:
            if not Running:
                ClientSocket.close()
                return
            WorkerQueue.put(ClientSocket)


def read_request(client):
    """Read an HTTP request line; preserve the legacy local EVENT protocol."""
    Deadline = monotonic() + 5.0
    Data = b""
    while len(Data) < 131072:
        Remaining = Deadline - monotonic()
        if Remaining <= 0:
            raise TimeoutError("Incomplete local request")
        client.settimeout(Remaining)
        Chunk = client.recv(min(16384, 131072 - len(Data)))
        if not Chunk:
            return b""
        Data += Chunk
        if Data.startswith(b"EVENT "):
            if Data.endswith(b"\n"):
                return Data.rstrip(b"\r\n") + b"\n" if Data.startswith(b"EVENT service;multiversion;") else Data.rstrip(b"\r\n")
            # Older installed entry scripts send unframed EVENT messages.
            if Data.startswith(b"EVENT service;") and not Data.startswith(b"EVENT service;multiversion;"):
                return Data
        elif b"\r\n" in Data:
            return Data
    raise ValueError("Local request too large")


def worker_Query(WorkerNumber):
    while True:
        client = WorkerQueue.get()
        if client == "QUIT":
            return
        try:
            if isinstance(client, tuple):
                client, Response = client
                if Running:
                    if isinstance(Response, DelayedResponse):
                        Response.send(client)
                    else:
                        client.sendall(Response)
            elif Running and handle_query(client):
                client = None  # The listener now owns this pending connection.
        except OSError:
            pass  # The caller can cancel at any point during a response.
        except Exception as Error:
            xbmc.log(f"EMBY.hooks.webservice: Request failed: {type(Error).__name__}", xbmc.LOGERROR)
        finally:
            if client is not None:
                client.close()


def handle_query(client):
    client.settimeout(5.0)
    try:
        RequestData = read_request(client)
        IsSimilar = RequestData.startswith(SimilarRequests)
        if IsSimilar or RequestData.startswith(EpisodeVersionRequests):
            HeaderDeadline = monotonic() + 1.0
            # The Similar handler polls for disconnects after the request headers are read.
            RequestEnd = b'\r\n\r\n' if IsSimilar else b'\r\n'
            while RequestEnd not in RequestData and len(RequestData) < 131072:
                Remaining = HeaderDeadline - monotonic()
                if Remaining <= 0:
                    raise TimeoutError("Incomplete local headers")
                client.settimeout(Remaining)
                Chunk = client.recv(16384)
                if not Chunk:
                    break
                RequestData += Chunk

            if RequestEnd in RequestData and len(RequestData) <= 131072:
                Method, Path, _ = RequestData.split(b'\r\n', 1)[0].decode().split(' ', 2)
                if IsSimilar:
                    serve_similar(client, Method, Path)
                else:
                    serve_episode_version(client, Method, Path)
            client.close()
            return

        if RequestData.startswith(b"EVENT service;multiversion;"):
            # The clicked item's encoded URL can span more than one socket read.
            client.settimeout(1.0)
            while not RequestData.endswith(b"\n") and len(RequestData) < 65536:
                Chunk = client.recv(16384)
                if not Chunk:
                    break
                RequestData += Chunk

            if not RequestData.endswith(b"\n") or len(RequestData) > 65536:
                client.close()
                return

            RequestData = RequestData[:-1]

        data = RequestData.decode()
    except (OSError, UnicodeError, ValueError):
        client.close()
        return

    IncomingData = data.split(' ')

    if len(IncomingData) < 2 or (IncomingData[0] != "EVENT" and not IncomingData[1].startswith('/')):
        client.sendall(sendNotFound)
        client.close()
        return

    if IncomingData[0] not in ("EVENT", "GET", "HEAD"):
        client.sendall(sendHeadNotImplemented)
        client.close()
        return

    # events by event.py
    if IncomingData[0] == "EVENT":
        args = IncomingData[1].split(";")

        if len(args) < 2:
            client.sendall(sendNotFound)
            client.close()
            return

        if args[1] == "multiversion":
            client.sendall(sendOK)
            client.close()
            context.multiversion(unquote(args[2]) if len(args) > 2 else "")
            return


        if args[1] == "refreshitem":
            client.sendall(sendOK)
            client.close()
            context.refreshitem()
            return


        if args[1] == "settings":
            client.sendall(sendOK)
            client.close()
            xbmc.executebuiltin('Addon.OpenSettings(plugin.service.emby-next-gen)')
            return

        # Remaining events use a numeric plugin handle. Retired menu actions end here.
        if len(args) < 3 or not args[1].lstrip("-").isdigit():
            client.sendall(sendNotFound)
            client.close()
            return

        # no delay
        params = args[2]

        if params.endswith("/&reload="):
            params = params[:-9]
        elif params.endswith("/"):
            params = params[:-1]

        Handle = args[1]
        params = dict(parse_qsl(params[1:]))
        mode = params.get('mode', "")
        ServerId = params.get('server', "")

        if mode == 'settings':  # Simple commands
            client.sendall(sendOK)
            client.close()
            xbmc.executebuiltin('Addon.OpenSettings(plugin.service.emby-next-gen)')
            return

        if mode == 'managelibsselection':  # Simple commands
            client.sendall(sendOK)
            client.close()
            pluginmenu.select_managelibs()
            return


        if mode == 'nodesreset':  # Simple commands
            client.sendall(sendOK)
            client.close()
            utils.nodesreset()
            return


        if mode == 'play':
            client.sendall(sendOK)
            client.close()
            playerops.PlayEmby((params.get('item'),), "PlayNow", -1, -1, utils.EmbyServers[ServerId].ServerData, utils.EmbyServers[ServerId].API)
            return

        if mode == 'syncednodes' or (mode == 'browse' and params.get('query') == 'NodesSynced'):
            Media = params.get('media') or {'audio': 'music', 'video': 'video'}.get(params.get('contentsupported'), "")
            pluginmenu.listing(Handle, ServerId, Media)
        elif mode in ('browse', 'search'):
            # Retired URLs must not reopen server-side dynamic browsing.
            xbmcplugin.endOfDirectory(int(Handle), succeeded=False, cacheToDisc=False, updateListing=False)
        elif mode == 'playlist':
            pluginmenu.get_playlist(Handle, ServerId, params['mediatype'], params.get('id', ""), params.get('playlistid', ""))
        elif mode == 'nextepisodes':
            pluginmenu.get_next_episodes(Handle, params['libraryname'])
        elif mode == 'nextepisodesplayed':
            pluginmenu.get_next_episodes_played(Handle, params['libraryname'])
        elif mode == 'favepisodes':
            pluginmenu.favepisodes(Handle)
        elif mode == 'favseasons':
            pluginmenu.favseasons(Handle)
        elif mode == 'inprogressmixed':
            pluginmenu.get_inprogress_mixed(Handle)
        elif mode == 'recentlyaddedmusicvideoalbums':
            pluginmenu.get_recentlyadded_musicvideosalbums(Handle, params.get('libraryname'))
        else:  # 'listing'
            pluginmenu.listing(Handle)

        client.sendall(sendOK)
        client.close()
        return

    # Detect content type
    isPicture = False
    isAudio = False
    isVideo = False
    isDelayedContent = IncomingData[1].startswith("/delayed_content/")
    Payload = IncomingData[1].replace("/delayed_content", "")

    if "/picture/" in IncomingData[1]:
        isPicture = True
    elif "/audio/" in IncomingData[1]:
        isAudio = True
    else:
        isVideo = True

    PayloadLower = Payload.lower()

    if PayloadLower.endswith('/') or 'extrafanart' in PayloadLower or 'extrathumbs' in PayloadLower or 'extras/' in PayloadLower or PayloadLower.endswith('.edl') or PayloadLower.endswith('index.bdmv') or PayloadLower.endswith('index.bdm') or PayloadLower.endswith('.txt') or PayloadLower.endswith('.vprj') or PayloadLower.endswith('.xml') or PayloadLower.endswith('.nfo') or (not isPicture and (PayloadLower.endswith('.bmp') or PayloadLower.endswith('.jpg') or PayloadLower.endswith('.jpeg') or PayloadLower.endswith('.ico') or PayloadLower.endswith('.png') or PayloadLower.endswith('.ifo') or PayloadLower.endswith('.gif') or PayloadLower.endswith('.tbn') or PayloadLower.endswith('.tiff'))): # Filter invalid requests
        client.sendall(sendNotFound)
    else: # Process request
        if IncomingData[0] == "GET":
            return GetRequest(client, Payload, isDelayedContent, isPicture, isAudio, isVideo)
        elif IncomingData[0] == "HEAD":
            if isPicture or isAudio:
                MimeType, _ = utils.get_MimeType(Payload)

                if not MimeType:
                    if isPicture:
                        client.sendall(sendHeadPicture)
                    elif isAudio:
                        client.sendall(sendHeadAudio)
                else:
                    client.sendall(f'HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Type: {MimeType}\r\nAccept-Ranges: none\r\n\r\n'.encode())
            else: # Send a neutral mime type, otherwise not possible to change it after head request (multi content selection)
                client.sendall(sendHeadVideo)
        else:
            client.sendall(sendOK)

    client.close()
    del IncomingData


def serve_similar(client, Method, Request):
    Deadline = monotonic() + 10.0
    client.setblocking(False)

    def ClientDisconnected():
        try:
            return not client.recv(1, socket.MSG_PEEK)
        except BlockingIOError:
            return False
        except OSError:
            return True

    def Cancelled():
        return monotonic() >= Deadline or ClientDisconnected()

    Status = 200
    try:
        Path, _, Query = Request.partition('?')
        if Path != f"{similar.API_PATH}similar":
            raise similar.QueryError(404, "not_found")
        if Method != 'GET':
            raise similar.QueryError(405, "method_not_allowed")
        try:
            Pairs = parse_qsl(Query, keep_blank_values=True, strict_parsing=True, max_num_fields=3)
            Params = dict(Pairs)
            if len(Pairs) != len(Params) or set(Params) - {'type', 'dbid', 'limit'}:
                raise ValueError
            KodiType = Params['type']
            if KodiType not in similar.MEDIA_TYPES or not Params['dbid'].isascii() or not Params['dbid'].isdecimal():
                raise ValueError
            KodiId = int(Params['dbid'])
            LimitText = Params.get('limit', str(similar.DEFAULT_LIMIT))
            if not LimitText.isascii() or not LimitText.isdecimal():
                raise ValueError
            Limit = int(LimitText)
            if not 0 < KodiId <= 2147483647 or not 1 <= Limit <= similar.MAX_LIMIT:
                raise ValueError
        except (KeyError, ValueError):
            raise similar.QueryError(400, "invalid_request") from None
        Data = similar.get_items(KodiType, KodiId, Limit, Cancelled)
        if monotonic() >= Deadline:
            raise similar.QueryError(502, "upstream_error")
    except similar.QueryError as Error:
        Status, Data = Error.status, {'error': Error.code}
    except (sqlite3.Error, KeyError):
        Status, Data = 503, {'error': 'unavailable'}
    except Exception as Error:
        xbmc.log(f"EMBY.hooks.webservice: Similar API failed: {type(Error).__name__}", xbmc.LOGERROR)
        Status, Data = 500, {'error': 'internal_error'}

    if ClientDisconnected():
        return

    Reason = {200: 'OK', 400: 'Bad Request', 404: 'Not Found', 405: 'Method Not Allowed',
              500: 'Internal Server Error', 502: 'Bad Gateway', 503: 'Service Unavailable'}[Status]
    Body = json.dumps(Data).encode('utf-8')
    Allow = "Allow: GET\r\n" if Status == 405 else ""
    Header = (f"HTTP/1.1 {Status} {Reason}\r\nConnection: close\r\nContent-Type: application/json\r\n"
              f"Cache-Control: no-store\r\n{Allow}Content-Length: {len(Body)}\r\n\r\n")
    try:
        client.settimeout(1.0)
        client.sendall(Header.encode() + (b'' if Method == 'HEAD' else Body))
    except OSError:
        pass


def episode_source_label(Path):
    if "://" not in Path:
        return Path

    Url = urlsplit(Path.split('|', 1)[0])
    return f"{Url.hostname or ''}{unquote(Url.path)}"


def serve_episode_version(client, Method, Request):
    Path, _, Query = Request.partition('?')
    if Path.startswith(metadata.EpisodeMediaPrefix):
        # Kodi may probe and reopen this fixed source before AVStart. Routing it
        # through GetRequest could reopen the picker or queue a second session.
        # AVStart calls start_selected_episode once playback actually begins.
        MetaData = metadata.load_selected_episode(Path)
        if not MetaData or MetaData['ServerId'] not in utils.EmbyServers:
            send_episode_response(client, sendNotFound)
        elif Method == 'HEAD':
            send_episode_response(client, sendHeadVideo)
        else:
            send_redirect(client, MetaData, f"videos/{MetaData['EmbyId']}/stream?static=true", AddCache=False)
        return

    Action = Path.removeprefix(metadata.EpisodeVersionApi)
    Params = dict(parse_qsl(Query))
    if Method != 'GET' or Action not in ('versions', 'resolve') or 'path' not in Params:
        send_episode_response(client, sendNotFound)
        return

    MetaData = metadata.load_episode_versions(Params['path'])
    if not MetaData:
        send_episode_response(client, sendNotFound)
        return

    Sources = MetaData['MediaSources']
    if Action == 'versions':
        Mode = Params.get('mode')
        Preferred = 0 if len(Sources) == 1 else None
        if Preferred is None and Mode != 'select':
            Context = player.get_version_context(MetaData['ServerId'], MetaData['EmbyId'], 'episode')
            Preferred = versions.recall_choice(Sources, Context, clear_mismatch=False)
            if Preferred is None and utils.autoSelectHighestPlaybackResolution:
                Preferred = versions.highest_resolution_index(Sources)
            if Preferred is None and Mode == 'next':
                Preferred = 0
        send_episode_json(client, {'preferred': Preferred, 'versions': [
            {'id': Source[0]['Id'], 'name': Source[0]['Name'],
             'pathLabel': episode_source_label(Source[0]['Path']),
             'size': utils.SizeToText(Source[0]['Size'] or 0),
             'width': Source[1][0]['Width'] if Source[1] else 0}
            for Source in Sources]})
        return

    for Source, *_ in Sources:
        if Source['Id'] == Params.get('source'):
            break
    else:
        send_episode_response(client, sendNotFound)
        return

    if versions.http_iso_directory(Source['Path']) and versions.unique_http_source_index(Sources, Source['Path']) is not None:
        send_episode_json(client, {'path': Source['Path']})
        return

    Payload = MetaData['Payload'].rsplit('/', 1)[0] + '/stream'
    Selection = f"{metadata.EpisodeMediaPrefix}{uuid.uuid4().hex}/{Source['Id'].encode('utf-8').hex()}{Payload}"
    PlaybackPath = f"{utils.ProxyBaseUrl}{Selection[1:]}{utils.PlaybackUrlOptions}"

    send_episode_json(client, {'path': PlaybackPath})


def send_episode_json(client, Data):
    Body = json.dumps(Data).encode('utf-8')
    Header = f"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: {len(Body)}\r\n\r\n"
    send_episode_response(client, Header.encode() + Body)


def start_selected_episode(MetaData):
    global EmbyIdCurrentlyPlaying
    EmbyIdCurrentlyPlaying = MetaData['EmbyId']
    Context = player.get_version_context(MetaData['ServerId'], MetaData['EmbyId'], 'episode')
    versions.remember_choice(MetaData['MediaSources'], MetaData['SelectionIndexMediaSource'], Context)
    set_QueuedPlayingItem(MetaData)


def LoadISO(MetaData, client, PlaybackPath=None): # Disc image handed to Kodi
    player.MultiselectionDone = True
    Path = MetaData['MediaSources'][MetaData['SelectionIndexMediaSource']][0]['Path']

    if Path.startswith('\\\\'):
        Path = Path.replace('\\\\', "smb://", 1).replace('\\\\', "\\").replace('\\', "/")

    MetaData['MediaSources'][MetaData['SelectionIndexMediaSource']][0]['Path'] = Path
    ListItem = None
    if PlaybackPath and MetaData['isDynamic']:
        ListItem = cache.get_ItemByEmbyId(MetaData['EmbyId'], MetaData['ServerId']).get('ListItem')
    if not ListItem:
        ListItem = player.load_KodiItem("LoadISO", MetaData['KodiId'], MetaData['KodiType'], None, 0)

    if not ListItem:
        if client is None:
            return sendOK
        client.sendall(sendOK)
        return

    set_QueuedPlayingItem(MetaData)
    player.replace_playlist_listitem(ListItem, PlaybackPath or Path, PreserveStartOffset=PlaybackPath == Path)
    if MetaData['KodiId']:
        player.ForceStopKodiId = int(MetaData['KodiId'])
    # Only a delayed reader should receive the placeholder. The original
    # request must not start a second playable stream after the handoff.
    if client is None:
        return get_MediaHandler(MetaData['Payload'])

def build_Path(MetaData, Data):
    if "?" in Data:
        Parameter = "&"
    else:
        Parameter = "?"

    _, Format = utils.get_MimeType(MetaData['MediaSources'][MetaData['SelectionIndexMediaSource']][0]['Path'])


    if Format != "unknown":

        Data = Data.replace("/stream?", f"/stream.{Format}?")


    Path = f"{utils.EmbyServers[MetaData['ServerId']].ServerData['ServerUrl']}/emby/{Data}{Parameter}MediaSourceId={MetaData['MediaSources'][MetaData['SelectionIndexMediaSource']][0]['Id']}&PlaySessionId={MetaData['PlaySessionId']}&DeviceId={utils.EmbyServers[MetaData['ServerId']].ServerData['DeviceId']}&api_key={utils.EmbyServers[MetaData['ServerId']].ServerData['AccessToken']}"
    return Path

def send_redirect(client, MetaData, Data, AddCache=True):

    if AddCache:
        httpcache.add(MetaData, Data)

    Path = MetaData['MediaSources'][MetaData['SelectionIndexMediaSource']][0]['Path']
    if not Path.lower().startswith(('http://', 'https://')):
        Path = build_Path(MetaData, Data)

    SendData = f"HTTP/1.1 307 Temporary Redirect\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nLocation: {Path}\r\nContent-Length: 0\r\nAccept-Ranges: none\r\n\r\n".encode()

    if client is None:
        return SendData

    if MetaData.get('EpisodeSelection'):
        send_episode_response(client, SendData)
        return

    client.sendall(SendData)


def GetRequest(client, Payload, isDelayedContent, isPicture, isAudio, isVideo):
    global EmbyIdCurrentlyPlaying

    if isDelayedContent:
        Token = Payload[1:]
        if Token.startswith('server-'):
            return defer_server_request(client, Token)
        if Token.startswith('episode-'):
            send_episode_selection(client, Token)
            return
        return send_delayed_content(client, Token)

    # Only playback requests have a cached redirect.
    if not isPicture and not metadata.MediaSourceContextMenu:
        Cached = httpcache.get(Payload)
        if Cached and Cached[0]['ServerId'] in utils.EmbyServers:
            send_redirect(client, Cached[0], Cached[1], False)
            return

    # Load parameters from url request
    MetaData = metadata.load_MetaData(Payload, isPicture, isAudio)

    if not MetaData: # Invalid request
        client.sendall(sendNotFound)
        return

    if isPicture and MetaData['ImageTag'] == "noimage":
        BinaryData = utils.noimagejpg
        client.sendall(f"HTTP/1.1 200 OK\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nContent-Length: {len(BinaryData)}\r\nContent-Type: image/jpeg\r\nAccept-Ranges: none\r\n\r\n".encode() + BinaryData)
        return

    if isVideo and Payload.endswith(f"/{metadata.SelectedIsoFilename}") and len(MetaData['MediaSources']) == 1:
        if MetaData['MediaSources'][0][0].get('HttpIsoRecord'):
            # LoadISO already queued the session. Disc reads must only resolve its fixed source.
            send_episode_response(client, send_redirect(None, MetaData, "", AddCache=False))
            return

    MultiVersionEpisode = MetaData['KodiType'] == 'episode' and len(MetaData['MediaSources']) > 1
    # Legacy clients may GET the same URL for a probe, the actual open and
    # retries. Reuse even a cancelled choice before changing any player state.
    if MultiVersionEpisode and reuse_episode_selection(MetaData, client):
        return

    ServerId = MetaData['ServerId']
    if ServerId in utils.EmbyServersBan:
        client.sendall(sendNotFound)
        return

    Server = ready_server(ServerId, isPicture)
    if not Server:
        # A server wait is independent of the selected media. In particular,
        # a .jpg suffix would cause the delayed URL to be filtered as artwork.
        return defer_server_request(client, "server-" + uuid.uuid4().hex, MetaData)

    if isPicture:
        Params = artwork.image_params(MetaData['ImageProfile'], MetaData['ImageTag'], utils.ActiveArtwork4K)
        Params['api_key'] = Server.ServerData['AccessToken']
        client.sendall(f"HTTP/1.1 307 Temporary Redirect\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nLocation: {Server.ServerData['ServerUrl']}/emby/Items/{MetaData['EmbyId']}/Images/{MetaData['ImageType']}/{MetaData['ImageIndex']}?{urlencode(Params)}\r\nAccept-Ranges: none\r\nContent-Length: 0\r\n\r\n".encode())
        return

    MetaData['ETag'] = f'{str(uuid.uuid4()).replace("-", "")}{Payload[-5:]}'

    if MetaData['KodiType'] in ("movie", "episode", "musicvideo", "video"):
        playerops.PlayerId = 1
    elif MetaData['KodiType'] == "audio":
        playerops.PlayerId = 0

    # Set player id
    if isVideo:
        if not MultiVersionEpisode:
            player.PlaylistRemoveItem = -1
        player.set_PlayerId({"player": {"playerid": 1}})
    elif isAudio:
        player.set_PlayerId({"player": {"playerid": 0}})

    if MetaData['KodiType'] == 'audio':
        set_QueuedPlayingItem(MetaData)
        send_redirect(client, MetaData, f"audio/{MetaData['EmbyId']}/stream?static=true")
        return

    EmbyIdCurrentlyPlaying = MetaData['EmbyId']


    VersionContext = player.get_version_context(MetaData['ServerId'], MetaData['EmbyId'], MetaData['KodiType'])
    RememberedIndex = versions.recall_choice(MetaData['MediaSources'], VersionContext)

    if len(MetaData['MediaSources']) == 1 or (MetaData['MediaType'] in ("i", "v", "m") and not MetaData['isDynamic']): # no multiversion select for iso or movie/video -> Kodi takes care
        SourcePath = MetaData['MediaSources'][0][0]['Path']
        DirectIso = not Payload.lower().endswith('.iso') and versions.http_iso_directory(SourcePath)
        if MetaData['MediaType'] == 'i' or DirectIso:
            delayed_playback(MetaData, client, VersionContext, SingleISO=True, PlaybackPath=SourcePath if DirectIso else None)
            return

        LoadData(MetaData, client)
        return

    # Select multiversion content
    ExplicitChoice = metadata.MediaSourceContextMenu
    metadata.MediaSourceContextMenu = None
    SelectionIndex = None
    if ExplicitChoice and ExplicitChoice[:2] == (MetaData['ServerId'], MetaData['EmbyId']):
        SelectionIndex = next((Index for Index, Source in enumerate(MetaData['MediaSources']) if Source[0]['Id'] == ExplicitChoice[2]), None)
    if SelectionIndex is None:
        SelectionIndex = RememberedIndex

    if MultiVersionEpisode and SelectionIndex is not None and reuse_episode_selection(MetaData, client):
        return

    if SelectionIndex is None and utils.autoSelectHighestPlaybackResolution:
        SelectionIndex = versions.highest_resolution_index(MetaData['MediaSources'])

    if SelectionIndex is None: # Manual select mediasource
        if MultiVersionEpisode:
            select_episode_version(MetaData, client, VersionContext)
            return

        delayed_playback(MetaData, client, VersionContext)
        return

    if MultiVersionEpisode:
        player.PlaylistRemoveItem = -1

    play_selected_version(MetaData, client, SelectionIndex, VersionContext)

def delayed_playback(MetaData, client, VersionContext, SingleISO=False, PlaybackPath=None):
    Pending = DelayedResponse(MetaData['ETag'])
    with ServiceLock:
        if not Running:
            return
        DelayedContent[Pending.Token] = Pending

    Response = sendNotFound
    Cancelled = False
    try:
        client.sendall(Pending.redirect())
        client.close()
        utils.close_busyDialog()

        if SingleISO:
            Response = LoadISO(MetaData, None, PlaybackPath)
        else:
            Index = choose_media_source(MetaData)
            if utils.SystemShutdown or not Running:
                return
            if Index == -1:
                versions.clear_choice()
                if MetaData['KodiId']:
                    player.ForceStopKodiId = int(MetaData['KodiId'])
                Response = get_MediaHandler(MetaData['Payload'])
                Cancelled = True
            else:
                Response = play_selected_version(MetaData, None, Index, VersionContext)
    finally:
        # Disc and cancellation placeholders allow a second successful read.
        Placeholder = Response is get_MediaHandler(MetaData['Payload'])
        with ServiceLock:
            Pending.Response = Response
            Pending.Remaining = 2 if Placeholder else 1
            Pending.Expires = monotonic() + max(5, utils.curltimeouts)
            if Pending.Clients:
                WorkerQueue.put([(Client, Pending) for Client in Pending.Clients])
                Pending.Clients.clear()

    if Cancelled:
        playerops.Stop()


def choose_media_source(MetaData):
    Choices = [f"{Source[0]['Name']} - {utils.SizeToText(Source[0].get('Size'))} - {Source[0]['Path']}" for Source in MetaData['MediaSources']]
    return utils.Dialog.select(utils.Translate(33453), Choices, preselect=0)

def play_selected_version(MetaData, client, SelectionIndex, VersionContext):
    MetaData['SelectionIndexMediaSource'] = SelectionIndex
    MetaData['VersionSelectionDone'] = True
    versions.remember_choice(MetaData['MediaSources'], SelectionIndex, VersionContext)

    # Hand disc images selected from multiple versions to Kodi
    Source = MetaData['MediaSources'][SelectionIndex][0]
    if versions.http_iso_directory(Source['Path']):
        return LoadISO(MetaData, client, Source['Path'])

    if Source.get('HttpIsoRecord'):
        Payload = metadata.selected_iso_payload(MetaData['Payload'], Source['HttpIsoRecord'])
        PlaybackPath = f"{utils.ProxyBaseUrl}{Payload[1:]}{utils.PlaybackUrlOptions}"
        return LoadISO(MetaData, client, PlaybackPath)

    LowerPath = Source['Path'].lower()
    if not LowerPath.startswith(('http://', 'https://')) and LowerPath.endswith('.iso'):
        return LoadISO(MetaData, client)

    return LoadData(MetaData, client)

def get_episode_selection(Payload):
    # Caller holds EpisodeSelectionLock.
    Selection = EpisodeSelections.get(Payload)
    if Selection and (Selection.ReuseUntil is None or monotonic() < Selection.ReuseUntil):
        return Selection
    return None

def reuse_episode_selection(MetaData, client):
    Payload = MetaData['Payload']
    with EpisodeSelectionLock:
        Selection = get_episode_selection(Payload)
        if not Selection:
            return False

        ExplicitChoice = metadata.MediaSourceContextMenu
        if Selection.Ready.is_set() and ExplicitChoice and ExplicitChoice[:2] == (MetaData['ServerId'], MetaData['EmbyId']):
            del EpisodeSelections[Payload]
            return False

    redirect_episode_selection(client, Selection)
    return True

def expire_episode_selections():
    Now = monotonic()
    with EpisodeSelectionLock:
        for Payload, Selection in list(EpisodeSelections.items()):
            if Selection.ReuseUntil is not None and Now >= Selection.ReuseUntil:
                del EpisodeSelections[Payload]

        for Token, Selection in list(EpisodeSelectionsByToken.items()):
            if Selection.Expires is not None and Now >= Selection.Expires:
                del EpisodeSelectionsByToken[Token]

def release_cancelled_episode(KodiId):
    # Keep serving requests with the old token, but allow a new play of the original URL.
    with EpisodeSelectionLock:
        for Payload, Selection in list(EpisodeSelections.items()):
            if Selection.Cancelled and Selection.KodiId == KodiId:
                del EpisodeSelections[Payload]

def send_episode_response(client, Response):
    try:
        client.settimeout(1.0)
        client.sendall(Response)
        return True
    except OSError:
        # Kodi may close its request as soon as playback stops.
        return False

def redirect_episode_selection(client, Selection):
    return send_episode_response(client, f"HTTP/1.1 307 Temporary Redirect\r\nServer: Emby-Next-Gen\r\nLocation: http://127.0.0.1:57342/delayed_content/{Selection.Token}\r\nConnection: close\r\nContent-Length: 0\r\nAccept-Ranges: none\r\n\r\n".encode())

def send_episode_selection(client, Token):
    with EpisodeSelectionLock:
        Selection = EpisodeSelectionsByToken.get(Token)
        if Selection and Selection.Expires is not None and monotonic() >= Selection.Expires:
            Selection = None

    if not Selection or utils.SystemShutdown:
        send_episode_response(client, sendNotFound)
    elif Selection.Ready.wait(timeout=max(0.1, utils.curltimeouts - 0.5)):
        send_episode_response(client, Selection.Response)
    else:
        redirect_episode_selection(client, Selection)

def cancel_episode_selection(Selection):
    with EpisodeSelectionLock:
        Selection.Cancelled = True

    OwnerPaths = (f"http://127.0.0.1:57342{Selection.Payload}",
                  f"http://127.0.0.1:57342/delayed_content/{Selection.Token}")
    # A probe can open the dialog before a player exists. A playable response
    # would let Kodi continue opening the URL, and Stop could hit another item.
    if playerops.GetPlayerFilepath().split('|', 1)[0] not in OwnerPaths:
        return sendNotFound

    # Never wait for Kodi to join an HTTP reader that may still need this response.
    xbmc.executebuiltin('PlayerControl(Stop, 1)')
    Deadline = monotonic() + EpisodeStopTimeout
    while monotonic() < Deadline and not utils.sleep(0.05):
        PlayingPath = playerops.GetPlayerFilepath().split('|', 1)[0]
        if not PlayingPath:
            return get_MediaHandler(Selection.Payload)
        if PlayingPath not in OwnerPaths:
            break

    # With no confirmed stop, avoid handing Kodi a playable placeholder.
    return sendNotFound

def select_episode_version(MetaData, client, VersionContext):
    Payload = MetaData['Payload']
    with EpisodeSelectionLock:
        Selection = get_episode_selection(Payload)
        Owner = Selection is None
        if Owner:
            Selection = EpisodeSelection(MetaData)
            EpisodeSelections[Payload] = Selection
            EpisodeSelectionsByToken[Selection.Token] = Selection

    if not Owner:
        redirect_episode_selection(client, Selection)
        return

    Response = sendNotFound
    Reuse = False
    try:
        if not redirect_episode_selection(client, Selection):
            return

        client.close()
        utils.close_busyDialog()
        SelectionIndex = choose_media_source(MetaData)
        if utils.SystemShutdown or not Running:
            return

        if SelectionIndex == -1:
            versions.clear_choice()
            Response = cancel_episode_selection(Selection)
        else:
            player.PlaylistRemoveItem = -1
            MetaData['EpisodeSelection'] = True
            Response = play_selected_version(MetaData, None, SelectionIndex, VersionContext)

        Reuse = True
    finally:
        with EpisodeSelectionLock:
            Now = monotonic()
            Selection.Response = Response
            Selection.ReuseUntil = Now + (EpisodeRetryWindow if Reuse else 0)
            Selection.Expires = Now + EpisodeResponseLifetime
            Selection.Ready.set()

# Load external subtitles
def SubTitlesAdd(MetaData):
    MediaSource = MetaData['MediaSources'][MetaData['SelectionIndexMediaSource']]

    if not MediaSource[3]:
        return

    DefaultVideoSettings = xmls.load_defaultvideosettings()
    SubtitlesLanguageDefault = DefaultVideoSettings.get("SubtitlesLanguage", "").lower()
    SubtitlesLanguageCode = xbmc.convertLanguage(SubtitlesLanguageDefault, xbmc.ISO_639_2)
    SubtitlesLanguageName = xbmc.convertLanguage(SubtitlesLanguageDefault, xbmc.ENGLISH_NAME).lower() or SubtitlesLanguageDefault
    SubtitleEnable = DefaultVideoSettings.get('ShowSubtitles', False)
    SubtitleIndexSelect = -1
    SubtitleIndexFallback = -1
    FileSettings = None
    KodiSubtitleState = None

    # Get Subtitle Settings
    if not MetaData['isDynamic']:
        videoDB = dbio.DBOpenRO("video", "SubTitlesAdd")
        FileSettings = videoDB.get_FileSettings(MetaData['KodiFileId'])
        dbio.DBCloseRO("video", "SubTitlesAdd")

        if FileSettings:
            SubtitleEnable = bool(FileSettings[9])
            SubtitleIndexSelect = FileSettings[7]

    # Narapeka matches all of an episode's external tracks together. Other Kodi
    # clients and non-episode playback retain the original JSON-RPC path.
    Batch = MetaData['KodiType'] == 'episode' and hasattr(playerops.XbmcPlayer, 'addExternalSubtitles')
    Paths = []
    SavedIndex = SubtitleIndexSelect
    for Subtitle in MediaSource[3]:
        if Subtitle['external']:
            SubtitleLanguage = (Subtitle['language'] or "").strip()

            if SubtitleLanguage.lower() in ("", "undefined", "und"):
                SubtitleLanguage = "und"
                # The neutral flag preserves the Chinese title without declaring a language.
                SubtitleFilename = "none.未知语言"
            else:
                SubtitleFilename = SubtitleLanguage

            BinaryData = utils.EmbyServers[MetaData['ServerId']].API.get_Subtitle_Binary(
                MetaData['EmbyId'], MediaSource[0]['Id'], Subtitle['Index'], Subtitle['Codec'])

            if (MetaData['EmbyId'] != EmbyIdCurrentlyPlaying or
                    (MetaData.get('PreselectedEpisode') and
                     player.PlayingItem['EmbySessionData'].get('PlaySessionId') != MetaData['PlaySessionId'])):
                del BinaryData
                return

            if BinaryData:
                SubtitleCodec = Subtitle['Codec']
                SubtitleFolder = (
                    f"{utils.FolderEmbyTemp}{utils.valid_Filename(MetaData['ServerId'])}/"
                    f"{utils.valid_Filename(MediaSource[0]['Id'])}/"
                    f"{utils.valid_Filename(str(Subtitle['Index']))}/")
                utils.mkDir(SubtitleFolder)
                Path = f"{SubtitleFolder}{utils.valid_Filename(f'{SubtitleFilename}.{SubtitleCodec}')}"
                utils.writeFile(Path, BinaryData)
                del BinaryData

                if Batch:
                    SubtitleIndexAdded = len(Paths)
                    Paths.append(xbmcvfs.translatePath(Path))
                else:
                    if KodiSubtitleState is None:
                        if not playerops.wait_AVStarted():
                            return

                        # Adding an external subtitle changes Kodi's selection and visibility.
                        KodiSubtitleState = utils.SendJson("Player.GetProperties", '{"playerid":1,"properties":["currentsubtitle","subtitleenabled"]}', False).get("result")
                        if not KodiSubtitleState:
                            return

                    SubtitleIndexAdded = playerops.AddSubtitle(Path)

                if SubtitleIndexSelect == -1:
                    SubtitleLanguageCode = xbmc.convertLanguage(SubtitleLanguage, xbmc.ISO_639_2)

                    if SubtitlesLanguageDefault == "forced_only":
                        if Subtitle.get('Forced', False):
                            SubtitleIndexSelect = SubtitleIndexAdded
                    elif SubtitlesLanguageDefault != "none":
                        if ((SubtitlesLanguageCode and SubtitlesLanguageCode == SubtitleLanguageCode) or
                            (SubtitlesLanguageName and SubtitlesLanguageName in Subtitle['DisplayTitle'].lower())):
                            SubtitleIndexSelect = SubtitleIndexAdded
                        elif SubtitleLanguageCode in ("", "und") and SubtitleIndexFallback == -1:
                            # Keep unknown-language external subtitles as a fallback after language matches.
                            SubtitleIndexFallback = SubtitleIndexAdded

    if SubtitleIndexSelect == -1:
        SubtitleIndexSelect = SubtitleIndexFallback

    if Batch:
        if Paths and playerops.wait_AVStarted():
            Active = player.PlayingItem
            Session = Active['EmbySessionData']
            if (Session.get('PlaySessionId') == MetaData['PlaySessionId'] and
                    Session.get('MediaSourceId') == MediaSource[0]['Id']):
                Preferred = SubtitleIndexSelect if SavedIndex == -1 else -1
                playerops.XbmcPlayer.addExternalSubtitles(Active['PlaybackPath'], Paths, Preferred, SavedIndex, SubtitleEnable)
        return

    if SubtitleIndexSelect != -1:
        playerops.SelectSubtitle(SubtitleIndexSelect)
        playerops.EnableSubtitle(SubtitleEnable)
    elif KodiSubtitleState is not None:
        # No match: keep the state from before external subtitles were added.
        KodiSubtitleIndex = KodiSubtitleState["currentsubtitle"].get("index", -1)

        if KodiSubtitleIndex != -1:
            playerops.SelectSubtitle(KodiSubtitleIndex)

        playerops.EnableSubtitle(KodiSubtitleState["subtitleenabled"])

def LoadData(MetaData, client):
    set_QueuedPlayingItem(MetaData)
    Response = send_redirect(client, MetaData, f"{MetaData['EmbyStreamType']}/{MetaData['EmbyId']}/stream?static=true")
    AsyncCommandQueue.put((("SUBTITLE", MetaData),))
    return Response

def send_delayed_content(client, Token):
    with ServiceLock:
        Pending = DelayedContent.get(Token)
        if Pending and Pending.Response is None:
            Pending.Clients[client] = monotonic() + min(4.5, utils.curltimeouts - 0.5)
            return True

    if Pending and monotonic() < Pending.Expires:
        Pending.send(client)
    else:
        client.sendall(sendNotFound)


def expire_delayed_content():
    Now = monotonic()
    Replies = []
    with ServiceLock:
        for Token, Pending in list(DelayedContent.items()):
            if Pending.Expires is not None:
                if Now >= Pending.Expires:
                    del DelayedContent[Token]
                continue

            for Client, RedirectAt in list(Pending.Clients.items()):
                if Now >= RedirectAt:
                    Replies.append((Client, Pending.redirect()))
                    del Pending.Clients[Client]

        if Replies:
            WorkerQueue.put(Replies)


def set_QueuedPlayingItem(MetaData):
    player.PlayerBusyDelay = 5
    if MetaData['KodiType'] != 'episode':
        versions.clear_choice()

    player.QueuedPlayingItem = {
        "EmbySessionData": {
            "QueueableMediaTypes": ["Audio", "Video"],
            "CanSeek": True,
            "IsPaused": False,
            "ItemId": int(MetaData["EmbyId"]),
            "MediaSourceId": MetaData["MediaSources"][MetaData["SelectionIndexMediaSource"]][0]["Id"],
            "PositionTicks": 0,
            "RunTimeTicks": 0,
            "VolumeLevel": player.Volume,
            "PlaybackRate": playerops.PlaybackRate[MetaData["PlayerId"]],
            "Shuffle": playerops.Shuffled[MetaData["PlayerId"]],
            "RepeatMode": playerops.RepeatMode[MetaData["PlayerId"]],
            "IsMuted": player.Muted
        },
        "IntroStartPositionTicks": MetaData["MediaSources"][MetaData["SelectionIndexMediaSource"]][0]["IntroStartPositionTicks"],
        "IntroEndPositionTicks": MetaData["MediaSources"][MetaData["SelectionIndexMediaSource"]][0]["IntroEndPositionTicks"],
        "CreditsPositionTicks": MetaData["MediaSources"][MetaData["SelectionIndexMediaSource"]][0]["CreditsPositionTicks"],
        "EmbyServer": utils.EmbyServers[MetaData["ServerId"]],
        "KodiType": MetaData["KodiType"],
        "IndexMappingVideoEmby": MetaData["MediaSources"][MetaData["SelectionIndexMediaSource"]][0]["IndexMappingVideoEmby"],
        "IndexMappingVideoKodi": MetaData["MediaSources"][MetaData["SelectionIndexMediaSource"]][0]["IndexMappingVideoKodi"],
        "IndexMappingAudioEmby": MetaData["MediaSources"][MetaData["SelectionIndexMediaSource"]][0]["IndexMappingAudioEmby"],
        "IndexMappingAudioKodi": MetaData["MediaSources"][MetaData["SelectionIndexMediaSource"]][0]["IndexMappingAudioKodi"],
        "IndexMappingSubtitleEmby": MetaData["MediaSources"][MetaData["SelectionIndexMediaSource"]][0]["IndexMappingSubtitleEmby"],
        "IndexMappingSubtitleKodi": MetaData["MediaSources"][MetaData["SelectionIndexMediaSource"]][0]["IndexMappingSubtitleKodi"],
        "SubtitleEnabled": False,
        "SubtitleIndexKodi": 0
    }

    if MetaData.get('VersionSelectionDone'):
        player.QueuedPlayingItem['SelectedVersion'] = (str(MetaData['ServerId']), str(MetaData['EmbyId']), MetaData['MediaSources'][MetaData['SelectionIndexMediaSource']][0]['Id'])

    if not MetaData.get('PreselectedEpisode'):
        MetaData['PlaySessionId'] = uuid.uuid4().hex
    player.QueuedPlayingItem["EmbySessionData"]['PlaySessionId'] = MetaData['PlaySessionId']

def ready_server(ServerId, Picture):
    Server = utils.EmbyServers.get(ServerId)
    if not Server or Server.ServerData['ServerRemoved']:
        return None
    # A successful handshake supplies an authenticated image endpoint.
    # Playback still needs the library mappings.
    Ready = Server.EmbySession if Picture else Server.Online and Server.library.SettingsLoaded
    return Server if Ready else None


class ServerWait:
    def __init__(self, MetaData):
        self.ServerId = MetaData['ServerId']
        self.Picture = MetaData['KodiType'] == 'picture'
        self.Payload = MetaData['Payload']
        self.Expires = monotonic() + 50
        self.Client = None


def defer_server_request(client, Token, MetaData=None):
    # A 307 follow-up shares the original deadline. Keep the socket, not a worker,
    # while the server connects. No media selection or playback is started here.
    with ServiceLock:
        if Running:
            if MetaData:
                ServerWaits[Token] = ServerWait(MetaData)
            Wait = ServerWaits.get(Token)
            if Wait and Wait.Client is None:
                Wait.Client = client
                Wait.RedirectAt = monotonic() + min(4.5, utils.curltimeouts - 0.5)
                return True
    client.sendall(sendNotFound)


def resume_server_requests():
    # Listen already wakes at least every 100 ms. Leave all socket writes to the
    # workers, including redirects needed to keep long waits alive in Kodi.
    Now = monotonic()
    Replies = []
    with ServiceLock:
        for Token, Wait in list(ServerWaits.items()):
            if Now >= Wait.Expires or Wait.ServerId in utils.EmbyServersBan:
                del ServerWaits[Token]
                if Wait.Client:
                    Replies.append((Wait.Client, sendNotFound))
                continue
            if not Wait.Client:
                continue
            if ready_server(Wait.ServerId, Wait.Picture):
                Path = Wait.Payload
                del ServerWaits[Token]
            elif Now >= Wait.RedirectAt:
                Path = f"/delayed_content/{Token}"
            else:
                continue

            Response = f"HTTP/1.1 307 Temporary Redirect\r\nServer: Emby-Next-Gen\r\nConnection: close\r\nLocation: http://127.0.0.1:57342{Path}\r\nContent-Length: 0\r\nAccept-Ranges: none\r\n\r\n".encode()
            Replies.append((Wait.Client, Response))
            Wait.Client = None

        if Replies:
            WorkerQueue.put(Replies)


def AsyncCommands():

    while True:
        IncomingCommand = AsyncCommandQueue.get()

        if IncomingCommand == "QUIT":
            return

        if IncomingCommand[0] == "SUBTITLE":
            SubTitlesAdd(IncomingCommand[1])
