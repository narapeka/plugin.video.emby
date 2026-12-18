import threading
import json
import sqlite3
import zlib
import gzip
import uuid
from contextlib import contextmanager
from urllib.parse import urljoin, urlsplit, quote_plus
import xbmc
from helper import utils, queue, paging

class HTTP:
    def __init__(self, Common):
        self.Common = Common
        self.ServerData = Common.ServerData
        self.Connection = Common.Connection
        self.HTTPThreadsRunningCondition = Common.HTTPThreadsRunningCondition
        self.Queues = {"ASYNC": queue.Queue(), "QUEUEDREQUESTMAIN": queue.Queue(), "QUEUEDREQUESTMAINFALLBACK": queue.Queue()}
        self.Connecting = threading.Lock()
        self.RequestBusy = {"MAIN": threading.Lock(), "MAINFALLBACK": threading.Lock(), "REQUESTMAIN": threading.Lock(), "REQUESTMAINFALLBACK": threading.Lock(), "ASYNC": threading.Lock()}
        self.CounterLock = threading.Lock()
        self.HttpIdleEvent = threading.Event()
        self.HttpIdleEvent.set()
        self.Running = False
        self.Response = {}
        self.ThreadsRunning = {"ASYNC": False, "QUEUEDREQUESTMAIN": False, "QUEUEDREQUESTMAINFALLBACK": False}
        self.RequestsCounter = 0
        self.ResponseLock = threading.Lock()
        self.ResponseCanceled = set()
        self.RequestAbort = {}
        self.OnPlaybackReport = None

    @contextmanager
    def query_connection(self, Abort, Name="CHANGES"):
        """Reserve a private connection for a cancellable query."""
        ConnectionId = f"{Name}_{uuid.uuid4()}"
        self.RequestBusy[ConnectionId] = threading.Lock()
        self.RequestAbort[ConnectionId] = Abort

        try:
            yield ConnectionId
        finally:
            self.Common.socket_close(ConnectionId)
            self.RequestBusy.pop(ConnectionId, None)
            self.RequestAbort.pop(ConnectionId, None)

    def start_http(self):
        if not self.ThreadsRunning["QUEUEDREQUESTMAIN"]:
            self.ThreadsRunning["QUEUEDREQUESTMAIN"] = True
            self.Queues["QUEUEDREQUESTMAIN"].clear()
            utils.start_thread(self.queued_request, ("MAIN",))

        if not self.ThreadsRunning["QUEUEDREQUESTMAINFALLBACK"]:
            self.ThreadsRunning["QUEUEDREQUESTMAINFALLBACK"] = True
            self.Queues["QUEUEDREQUESTMAINFALLBACK"].clear()
            utils.start_thread(self.queued_request, ("MAINFALLBACK",))

        if not self.ThreadsRunning["ASYNC"]:
            self.ThreadsRunning["ASYNC"] = True
            utils.start_thread(self.async_commands, ())


    def stop_http(self):
        self.Queues["ASYNC"].put((("QUIT", "", {}, False),))
        self.Queues["QUEUEDREQUESTMAIN"].put("QUIT")
        self.Queues["QUEUEDREQUESTMAINFALLBACK"].put("QUIT")
        self.HttpIdleEvent.set()

    def Requests_Counter(self, Increase):
        with utils.SafeLock(self.CounterLock):
            if Increase:
                self.RequestsCounter += 1
                self.HttpIdleEvent.clear()
            else:
                self.RequestsCounter -= 1
                if self.RequestsCounter <= 0:
                    self.RequestsCounter = 0
                    self.HttpIdleEvent.set()

    def socket_request(self, Method, Handler, Params, Binary, TimeoutSend, TimeoutRecv, ConnectionId, ConnectionString, CloseConnection):
        self.Requests_Counter(True)
        try:
            Response = self._socket_request(Method, Handler, Params, Binary, TimeoutSend, TimeoutRecv, ConnectionId, ConnectionString, CloseConnection)
            if Response[0] == 612:
                self.Common.socket_close(ConnectionId)
            return Response
        except Exception as Error:
            xbmc.log(f"EMBY.emby.http: Request parsing failed on {ConnectionId}: {type(Error).__name__}", xbmc.LOGERROR)
            self.Common.socket_close(ConnectionId)
            return noData(612, {}, Binary)
        finally:
            self.Requests_Counter(False)

    def _socket_request(self, Method, Handler, Params, Binary, TimeoutSend, TimeoutRecv, ConnectionId, ConnectionString, CloseConnection):
        if ConnectionId not in self.Connection:
            return 601, {}, {}

        PayloadTotal = []
        PayloadTotalLength = 0
        StatusCode = 612
        IncomingData = b""
        IncomingDataHeader = {}
        CloseDelimited = False

        # Prepare HTTP Header
        HeaderString = ""
        HasRange = False
        HasAcceptEncoding = False

        for Key, Values in list(self.Connection[ConnectionId]['RequestHeader'].items()):
            if Key.lower() == "range":
                HasRange = True
            elif Key.lower() == "accept-encoding":
                HasAcceptEncoding = True

        for Key, Values in list(self.Connection[ConnectionId]['RequestHeader'].items()):
            if HasRange and Key.lower() == "accept-encoding":
                Values = "identity"

            HeaderString += f"{Key}: {Values}\r\n"

        if HasRange and not HasAcceptEncoding:
            HeaderString += "Accept-Encoding: identity\r\n"

        # Prepare HTTP Payload
        if Method in ("GET", "HEAD"):
            ParamsString = ""
            GETPayload = ""

            for Query, Param in list(Params.items()):
                if Query == "Ids":
                    IdsLen = len(str(Param))

                    if Method == "GET" and IdsLen >= paging.MAX_URI_LENGTH:
                        xbmc.log(f"EMBY.emby.http: GET params exceeds maximum len, sending Ids as body: {IdsLen}/{paging.MAX_URI_LENGTH}", xbmc.LOGDEBUG)
                        GETPayload = Param
                    else:
                        ParamsString += f"{quote_plus(str(Query))}={quote_plus(str(Param))}&"
                elif Param not in ([], None):
                    ParamsString += f"{quote_plus(str(Query))}={quote_plus(str(Param))}&"

            if ParamsString:
                ParamsString = f"?{ParamsString[:-1]}"

            if GETPayload:
                GETPayload = f'{{"Ids": "{GETPayload}"}}'
                Request = f"{Method} {self.Connection[ConnectionId]['SubUrl']}{Handler}{ParamsString} HTTP/1.1\r\n{HeaderString}Content-Length: {len(GETPayload.encode('utf-8'))}\r\n\r\n{GETPayload}"
            else:
                Request = f"{Method} {self.Connection[ConnectionId]['SubUrl']}{Handler}{ParamsString} HTTP/1.1\r\n{HeaderString}Content-Length: 0\r\n\r\n"

            StatusCodeSocket, _ = self.Common.socket_io(Request.encode("utf-8"), ConnectionId, TimeoutSend)
        else:
            if Params:
                ParamsString = json.dumps(Params)
            else:
                ParamsString = ""

            Request = f"{Method} {self.Connection[ConnectionId]['SubUrl']}{Handler} HTTP/1.1\r\n{HeaderString}Content-Length: {len(ParamsString.encode('utf-8'))}\r\n\r\n{ParamsString}"
            StatusCodeSocket, _ = self.Common.socket_io(Request.encode("utf-8"), ConnectionId, TimeoutSend)

        if StatusCodeSocket:
            return StatusCodeSocket, {}, ""

        PayloadRequestStart = 0
        PayloadRequestEnd = None

        while True:
            if b'\r\n\r\n' not in IncomingData:
                StatusCodeSocket, PayloadRecv = self.Common.socket_io("", ConnectionId, TimeoutRecv)
                IncomingData += PayloadRecv

                if StatusCodeSocket or utils.SystemShutdown:
                    return StatusCodeSocket, {}, ""

                continue

            IncomingDataHeaderData, IncomingDataPayload = IncomingData.split(b'\r\n\r\n', 1)

            try:
                IncomingMetaData = IncomingDataHeaderData.decode("latin-1").split("\r\n")
                StatusLine = IncomingMetaData[0].split(" ", 2)
                HttpVersion = StatusLine[0]
                StatusCode = int(StatusLine[1])
            except Exception as error: # Can happen on Emby server hard reboot
                xbmc.log(f"EMBY.emby.http: Failed to read HTTP headers on {ConnectionId}: {type(error).__name__}", xbmc.LOGERROR)
                return 612, {}, ""

            IncomingDataHeaderArray = IncomingMetaData[1:]
            IncomingDataHeader = {}

            for IncomingDataHeaderArrayData in IncomingDataHeaderArray:
                Temp = IncomingDataHeaderArrayData.split(":", 1)
                HeaderKey = Temp[0].strip().lower()
                HeaderValue = Temp[1].strip()

                if HeaderKey == "content-length" and HeaderKey in IncomingDataHeader:
                    IncomingDataHeader[HeaderKey] += f",{HeaderValue}"
                elif HeaderKey in ("content-encoding", "transfer-encoding", "connection") and HeaderKey in IncomingDataHeader:
                    IncomingDataHeader[HeaderKey] += f",{HeaderValue}"
                else:
                    IncomingDataHeader[HeaderKey] = HeaderValue

            ConnectionTokens = set()

            for Token in IncomingDataHeader.get("connection", "").lower().split(","):
                Token = Token.strip()

                if Token:
                    ConnectionTokens.add(Token)

            if "close" in ConnectionTokens:
                CloseDelimited = True
            elif HttpVersion == "HTTP/1.0" and "keep-alive" not in ConnectionTokens:
                CloseDelimited = True

            if 100 <= StatusCode < 200:
                if StatusCode == 101:
                    return StatusCode, IncomingDataHeader, IncomingDataPayload

                IncomingData = IncomingDataPayload
                continue

            if StatusCode in (304, 204) or Method == "HEAD":

                if IncomingDataPayload or CloseDelimited:
                    self.Common.socket_close(ConnectionId)


                if Binary:
                    return StatusCode, IncomingDataHeader, b""

                return StatusCode, IncomingDataHeader, ""

            # Decompress flags
            ContentEncodings = []

            for Encoding in IncomingDataHeader.get("content-encoding", "").lower().split(","):
                Encoding = Encoding.strip()

                if Encoding:
                    ContentEncodings.append(Encoding)

            # Recv payload
            TransferEncoding = IncomingDataHeader.get('transfer-encoding', "").lower()
            TransferEncodings = []

            for Encoding in TransferEncoding.split(","):
                Encoding = Encoding.strip()

                if Encoding:
                    TransferEncodings.append(Encoding)


            try:
                PayloadTotalLengthBeforeRequest = PayloadTotalLength

                if PayloadTotalLength:
                    if StatusCode == 200 and (PayloadRequestStart > 0 or PayloadTotalLength > 0):

                        PayloadTotal = []
                        PayloadTotalLength = 0
                        PayloadRequestStart = 0
                        PayloadRequestEnd = None
                else:
                    PayloadRequestStart = 0
                    PayloadRequestEnd = None

                    for HeaderKey, HeaderValue in self.Connection[ConnectionId]["RequestHeader"].items():
                        if HeaderKey.lower() != "range":
                            continue

                        RangeValue = HeaderValue.strip()

                        if not RangeValue.lower().startswith("bytes="):
                            continue

                        RangeData = RangeValue[6:].split(",", 1)

                        if len(RangeData) != 1:
                            continue

                        RangePositions = RangeData[0].strip().split("-", 1)

                        if len(RangePositions) != 2:
                            continue

                        RangeStart = RangePositions[0].strip()
                        RangeEnd = RangePositions[1].strip()

                        if not RangeStart:
                            continue

                        for Character in RangeStart:
                            if Character not in "0123456789":
                                RangeStart = ""
                                break

                        if not RangeStart:
                            continue

                        PayloadRequestStart = int(RangeStart)

                        if RangeEnd:
                            for Character in RangeEnd:
                                if Character not in "0123456789":
                                    RangeEnd = ""
                                    break

                            if not RangeEnd:
                                continue

                            PayloadRequestEnd = int(RangeEnd)

                        break

                if TransferEncodings and TransferEncodings[-1] == "chunked":
                    PayloadTotal, PayloadTotalLength, StatusCodeSocket = self.getPayloadByChunks(PayloadTotal, PayloadTotalLength, IncomingDataPayload, ConnectionId, TimeoutRecv)
                elif "content-length" in IncomingDataHeader and not TransferEncoding:
                    ContentLengthValue = int(IncomingDataHeader["content-length"].split(",", 1)[0].strip())
                    PayloadTotal, PayloadTotalLength, StatusCodeSocket = self.getPayloadByFrames(PayloadTotal, PayloadTotalLength, IncomingDataPayload, ConnectionId, TimeoutRecv, ContentLengthValue)
                else:
                    PayloadTotal, PayloadTotalLength, StatusCodeSocket = self.getPayloadUntilClose(PayloadTotal, PayloadTotalLength, IncomingDataPayload, ConnectionId, TimeoutRecv)
                    CloseDelimited = True

                if StatusCodeSocket:
                    return StatusCodeSocket, {}, ""

                # request additional data
                if StatusCode == 206: # partial content
                    ContentRange = IncomingDataHeader["content-range"].split("/", 1)
                    ContentRangeStart, ContentRangeEnd = ContentRange[0].split(" ", 1)[1].split("-", 1)
                    ContentRangeStart = int(ContentRangeStart)
                    ContentRangeEnd = int(ContentRangeEnd)

                    ContentSize = ContentRange[1].strip()
                    ContentSizeUnknown = ContentSize == "*"

                    if not ContentSizeUnknown:
                        ContentSize = int(ContentSize)

                    if ContentRangeStart != PayloadRequestStart:
                        return 612, {}, ""

                    if ContentRangeEnd < ContentRangeStart:
                        return 612, {}, ""

                    if not ContentSizeUnknown and ContentSize <= ContentRangeEnd:
                        return 612, {}, ""

                    if ContentRangeEnd - ContentRangeStart + 1 != PayloadTotalLength - PayloadTotalLengthBeforeRequest:
                        return 612, {}, ""

                    if PayloadRequestEnd is not None:
                        if ContentRangeEnd > PayloadRequestEnd:
                            return 612, {}, ""

                        if ContentSizeUnknown:
                            RequestComplete = ContentRangeEnd == PayloadRequestEnd
                        else:
                            RequestComplete = ContentRangeEnd == min(PayloadRequestEnd, ContentSize - 1)
                    elif ContentSizeUnknown:
                        RequestComplete = True
                    else:
                        RequestComplete = ContentRangeEnd == ContentSize - 1

                    if RequestComplete:
                        if PayloadRequestStart == 0 and PayloadRequestEnd is None and not ContentSizeUnknown and ContentSize == PayloadTotalLength:
                            StatusCode = 200

                        if CloseDelimited:
                            self.Common.socket_close(ConnectionId)

                        break

                    PayloadRequestStart = ContentRangeEnd + 1

                    if CloseDelimited:
                        Abort = self.Connection[ConnectionId].get("Abort")
                        self.Common.socket_close(ConnectionId)
                        StatusCodeConnect = self.Common.socket_open(
                            ConnectionString, ConnectionId, CloseConnection, Abort)

                        if StatusCodeConnect:
                            return StatusCodeConnect, {}, ""

                        CloseDelimited = False

                    if Method == "GET":
                        FollowUpHeaderString = ""

                        for HeaderLine in HeaderString.split("\r\n"):
                            if HeaderLine and HeaderLine.split(":", 1)[0].strip().lower() != "range":
                                FollowUpHeaderString += f"{HeaderLine}\r\n"

                        if PayloadRequestEnd is None:
                            RangeHeader = f"Range: bytes={PayloadRequestStart}-"
                        else:
                            RangeHeader = f"Range: bytes={PayloadRequestStart}-{PayloadRequestEnd}"

                        StatusCodeSocket, _ = self.Common.socket_io(f"{Method} {self.Connection[ConnectionId]['SubUrl']}{Handler}{ParamsString} HTTP/1.1\r\n{FollowUpHeaderString}{RangeHeader}\r\nContent-Length: 0\r\n\r\n".encode("utf-8"), ConnectionId, TimeoutSend)
                    else:
                        StatusCodeSocket, _ = self.Common.socket_io(f"{Method} {self.Connection[ConnectionId]['SubUrl']}{Handler} HTTP/1.1\r\n{HeaderString}Content-Length: {len(ParamsString.encode('utf-8'))}\r\n\r\n{ParamsString}".encode("utf-8"), ConnectionId, TimeoutSend)

                    if StatusCodeSocket:
                        return StatusCodeSocket, {}, ""

                    IncomingData = b""
                    continue

                if CloseDelimited:
                    self.Common.socket_close(ConnectionId)

                break
            except Exception as error: # Could happen on Emby server hard reboot
                xbmc.log(f"EMBY.emby.http: Invalid HTTP headers on {ConnectionId}: {type(error).__name__}", xbmc.LOGERROR)
                return 612, {}, ""

        PayloadTotal = b''.join(PayloadTotal)

        # Decompress transfer encoding
        try:
            for Encoding in reversed(TransferEncodings):
                if Encoding in ("gzip", "x-gzip"):
                    PayloadTotal = gzip.decompress(PayloadTotal)
                elif Encoding == "deflate": # Emby server bug, not RFC conform
                    try:
                        PayloadTotal = zlib.decompress(PayloadTotal, zlib.MAX_WBITS)
                    except:
                        PayloadTotal = zlib.decompress(PayloadTotal, -zlib.MAX_WBITS)
        except Exception as error:
            xbmc.log(f"EMBY.emby.http: Transfer decompression failed on {ConnectionId}: {type(error).__name__}", xbmc.LOGERROR)
            return 612, {}, ""

        # Decompress data
        try:
            for Encoding in reversed(ContentEncodings):
                if Encoding == "deflate": # Emby server bug, not RFC conform
                    try:
                        PayloadTotal = zlib.decompress(PayloadTotal, zlib.MAX_WBITS)
                    except:
                        PayloadTotal = zlib.decompress(PayloadTotal, -zlib.MAX_WBITS)
                elif Encoding in ("gzip", "x-gzip"):
                    PayloadTotal = gzip.decompress(PayloadTotal)
        except Exception as error: # could happen on server overload
            xbmc.log(f"EMBY.emby.http: Response decompression failed on {ConnectionId}: {type(error).__name__}", xbmc.LOGERROR)
            return 612, {}, ""

        if Binary:

            return StatusCode, IncomingDataHeader, PayloadTotal

        isJSON = "json" in IncomingDataHeader.get("content-type", "").lower()

        if isJSON:
            try:
                return StatusCode, IncomingDataHeader, json.loads(PayloadTotal)
            except MemoryError:
                xbmc.log(f"EMBY.emby.http: Not enough memory to decode JSON on {ConnectionId}", xbmc.LOGERROR)
                return 612, {}, ""
            except Exception as error:
                xbmc.log(f"EMBY.emby.http: Invalid JSON on {ConnectionId}: {type(error).__name__}", xbmc.LOGERROR)
                return 612, {}, ""
        else:
            try:
                Charset = "utf-8"
                ContentType = IncomingDataHeader.get("content-type", "")

                for Parameter in ContentType.split(";")[1:]:
                    if "=" not in Parameter:
                        continue

                    ParameterKey, ParameterValue = Parameter.split("=", 1)

                    if ParameterKey.strip().lower() == "charset":
                        Charset = ParameterValue.strip().strip('"').strip("'")
                        break

                return StatusCode, IncomingDataHeader, PayloadTotal.decode(Charset)
            except Exception as error:
                xbmc.log(f"EMBY.emby.http: Invalid text on {ConnectionId}: {type(error).__name__}", xbmc.LOGERROR)
                return 612, {}, ""


    def request(self, Method, Handler, Params, RequestHeader, Binary, ConnectionString, BusyFunction, ConnectionId):
        CloseConnection = False

        # Set Ids
        if not ConnectionId:
            # Reserve the connection in the same operation that checks availability.
            if self.RequestBusy["MAIN"].acquire(blocking=False):
                ConnectionId = "MAIN"
            elif self.RequestBusy["MAINFALLBACK"].acquire(blocking=False):
                ConnectionId = "MAINFALLBACK"
            else:
                ConnectionId = str(uuid.uuid4())
                CloseConnection = True
        elif Handler == "System/Ping":
            # A keepalive must never wait behind a request paused for playback or sleep.
            if not self.RequestBusy[ConnectionId].acquire(blocking=False):
                return noData(0, {}, Binary)
        else:
            while not self.RequestBusy[ConnectionId].acquire(timeout=0.1):
                if utils.SystemShutdown:
                    return noData(601, {}, Binary)

        RequestId = f"REQUEST{ConnectionId}_{uuid.uuid4()}"
        self.Response[RequestId] = False
        self.RequestBusy[RequestId] = threading.Lock()
        self.RequestBusy[RequestId].acquire()
        Canceled = False

        # Simple request
        if CloseConnection or not BusyFunction or not self.ThreadsRunning["QUEUEDREQUESTMAIN"] or not self.ThreadsRunning["QUEUEDREQUESTMAINFALLBACK"]:
            try:
                self.send_request(Method, Handler, Params, RequestHeader, Binary, ConnectionString, CloseConnection, ConnectionId, RequestId)
                return self.Response[RequestId]
            finally:
                self.Response.pop(RequestId, None)
                self.RequestBusy.pop(RequestId, None)

                if ConnectionId in self.RequestBusy:
                    self.RequestBusy[ConnectionId].release()

        with utils.SafeLock(self.Connecting):
            if not self.Running:
                del self.Response[RequestId]
                del self.RequestBusy[RequestId]

                if ConnectionId in self.RequestBusy and self.RequestBusy[ConnectionId].locked():
                    self.RequestBusy[ConnectionId].release()

                return noData(601, {}, Binary)

            if ConnectionId not in ("MAIN", "MAINFALLBACK"):
                self.Queues[f"QUEUEDREQUEST{ConnectionId}"] = queue.Queue()
                utils.start_thread(self.queued_request, (ConnectionId,))

            self.Queues[f"QUEUEDREQUEST{ConnectionId}"].put(((Method, Handler, Params, RequestHeader, Binary, ConnectionString, CloseConnection, RequestId),))

        # Check conditions while waiting for data -> BusyFunction
        while True:
            self.RequestBusy[RequestId].acquire(blocking=True, timeout=0.1)
            Data = self.Response[RequestId]

            # Data received, request finished
            if Data:
                Data = self.Response[RequestId]
                self.RequestBusy[ConnectionId].release()
                del self.Response[RequestId]
                ReturnData = Data
                break

            # trigger busy function: Interrupt query if necessary, e.g. Kodi shutdown or simply wait till BusyFunction continues
            try:
                Continue = BusyFunction["Object"](*BusyFunction["Params"])
            except Exception:
                # The worker owns the connection until it publishes its response.
                with utils.SafeLock(self.ResponseLock):
                    self.ResponseCanceled.add(RequestId)
                    if self.Response[RequestId]:
                        self.release_canceled_request(ConnectionId, RequestId)
                if ConnectionId not in ("MAIN", "MAINFALLBACK"):
                    self.Queues[f"QUEUEDREQUEST{ConnectionId}"].put("QUIT")
                raise

            if not Continue:
                with utils.SafeLock(self.ResponseLock):
                    if self.Response[RequestId]:
                        ReturnData = self.Response[RequestId]
                        self.RequestBusy[ConnectionId].release()
                        del self.Response[RequestId]
                        break

                    self.ResponseCanceled.add(RequestId)
                    Canceled = True

                ReturnData = noData(601, {}, Binary)
                break

        if ConnectionId not in ("MAIN", "MAINFALLBACK"):
            self.Queues[f"QUEUEDREQUEST{ConnectionId}"].put("QUIT")

            if not Canceled:
                with utils.SafeLock(self.ResponseLock):
                    del self.RequestBusy[ConnectionId]
                    del self.RequestBusy[RequestId]
        elif not Canceled:
            with utils.SafeLock(self.ResponseLock):
                del self.RequestBusy[RequestId]

        return ReturnData

    def queued_request(self, ConnectionId):

        while True:
            Incoming = self.Queues[f"QUEUEDREQUEST{ConnectionId}"].get()

            if Incoming == "QUIT":

                if ConnectionId not in ("MAIN", "MAINFALLBACK"):
                    del self.Queues[f"QUEUEDREQUEST{ConnectionId}"]
                else:
                    self.disable_thread(f"QUEUEDREQUEST{ConnectionId}")

                return

            Method, Handler, Params, RequestHeader, Binary, ConnectionString, CloseConnection, RequestId = Incoming
            self.send_request(Method, Handler, Params, RequestHeader, Binary, ConnectionString, CloseConnection, ConnectionId, RequestId)

    def send_request(self, Method, Handler, Params, RequestHeader, Binary, ConnectionString, CloseConnection, ConnectionId, RequestId):
        try:
            self._send_request(Method, Handler, Params, RequestHeader, Binary, ConnectionString, CloseConnection, ConnectionId, RequestId)
        except Exception as Error:
            xbmc.log(f"EMBY.emby.http: Request failed on {ConnectionId}: {type(Error).__name__}", xbmc.LOGERROR)
            self.Common.socket_close(ConnectionId)
            self.Response[RequestId] = noData(612, {}, Binary)
        finally:
            self.finish_request(ConnectionId, RequestId)

    def _send_request(self, Method, Handler, Params, RequestHeader, Binary, ConnectionString, CloseConnection, ConnectionId, RequestId):
        if not ConnectionString:
            ConnectionString = self.ServerData['ServerUrl']

        SimilarRequest = ConnectionId.startswith("SIMILAR_")
        # Discovery has its own retry state and private sockets. An unavailable
        # change endpoint must not tear down working playback and reset backoff.
        ChangeQuery = ConnectionId.startswith(("CHANGES_", "SYNCQUEUE_"))
        Abort = self.RequestAbort.get(ConnectionId)
        RedirectedCrossOrigin = False
        RetryCounter = 0

        if not CloseConnection and ConnectionId in self.Connection:
            Scheme, Hostname, Port, SubUrl = utils.get_url_info(ConnectionString)

            if Hostname != self.Connection[ConnectionId]["Hostname"] or Port != self.Connection[ConnectionId]["Port"] or SubUrl != self.Connection[ConnectionId]["SubUrl"] or bool(Scheme == "https") != self.Connection[ConnectionId]["SSL"]:
                self.Common.socket_close(ConnectionId)

        RedirectedLocations = set()
        RedirectCounter = 0

        while True:
            # Shutdown
            if utils.SystemShutdown or (Abort and Abort()):
                self.Common.socket_close(ConnectionId)
                self.Response[RequestId] = noData(0, {}, Binary)
                break

            # open socket
            if ConnectionId not in self.Connection:
                StatusCodeConnect = self.Common.socket_open(
                    ConnectionString, ConnectionId, CloseConnection, Abort)

                if StatusCodeConnect:
                    if not ChangeQuery and not SimilarRequest and StatusCodeConnect not in (601, 608, 609, 610, 611):
                        if self.ServerData['ServerId'] in utils.EmbyServers:
                            utils.EmbyServers[self.ServerData['ServerId']].ServerReconnect(True)

                    self.Response[RequestId] = noData(StatusCodeConnect, {}, Binary)
                    break

            # Update Header information
            if RequestHeader:
                if ":" in self.Connection[ConnectionId]["Hostname"]:
                    HostHeader = f'[{self.Connection[ConnectionId]["Hostname"]}]:{self.Connection[ConnectionId]["Port"]}'
                else:
                    HostHeader = f'{self.Connection[ConnectionId]["Hostname"]}:{self.Connection[ConnectionId]["Port"]}'

                self.Connection[ConnectionId]["RequestHeader"].update({"Host": HostHeader, 'Accept': "application/json", 'Accept-Charset': "utf-8", 'X-Application': f"{utils.addon_name}/{utils.addon_version}", 'Content-Type': 'application/json'})
                self.Connection[ConnectionId]["RequestHeader"].update(RequestHeader)
            else:
                self.update_header(ConnectionId)

            if RedirectedCrossOrigin:
                RedirectedRequestHeader = {}

                for Key, Value in self.Connection[ConnectionId]["RequestHeader"].items():
                    if Key.lower() not in ("authorization", "x-emby-token"):
                        RedirectedRequestHeader[Key] = Value

                self.Connection[ConnectionId]["RequestHeader"] = RedirectedRequestHeader

            # Response framing may close and remove the connection before a redirect.
            CurrentSubUrl = self.Connection[ConnectionId]["SubUrl"]
            # Request data with different timeout settings
            if SimilarRequest:
                # Leave time for the local API to answer before Kodi's recommendation deadline.
                StatusCode, Header, Payload = self.socket_request(Method, Handler, Params, Binary, 3, 8, ConnectionId, ConnectionString, CloseConnection)
            elif Handler == "System/Ping":
                StatusCode, Header, Payload = self.socket_request(Method, Handler, Params, Binary, 12, 6, ConnectionId,  ConnectionString, CloseConnection)
            elif "Subtitles" in Handler:
                StatusCode, Header, Payload = self.socket_request(Method, Handler, Params, Binary, 12, 30, ConnectionId,  ConnectionString, CloseConnection)
            else:
                StatusCode, Header, Payload = self.socket_request(Method, Handler, Params, Binary, 12, 1200, ConnectionId,  ConnectionString, CloseConnection)

            if Abort and Abort():
                self.Response[RequestId] = noData(601, {}, Binary)
                break

            # Redirects
            if StatusCode in (301, 302, 303, 307, 308):
                LocationHeader = Header.get("location", "")

                if not LocationHeader:
                    self.Response[RequestId] = (StatusCode, Header, Payload)
                    break

                RedirectCounter += 1

                if RedirectCounter > 5:
                    xbmc.log(f"EMBY.emby.http: Maximum redirects exceeded: {ConnectionId}", xbmc.LOGWARNING)
                    self.Common.socket_close(ConnectionId)
                    self.Response[RequestId] = (StatusCode, Header, Payload)
                    break

                Origin = urlsplit(ConnectionString)
                RedirectBase = f'{Origin.scheme}://{Origin.netloc}{CurrentSubUrl}{Handler.lstrip("/")}'

                if Method in ("GET", "HEAD") and Params:
                    ParamsString = ""

                    for Query, Param in list(Params.items()):
                        if Query == "Ids":
                            IdsLen = len(str(Param))

                            if IdsLen < paging.MAX_URI_LENGTH:
                                ParamsString += f"{quote_plus(str(Query))}={quote_plus(str(Param))}&"
                        elif Param not in ([], None):
                            ParamsString += f"{quote_plus(str(Query))}={quote_plus(str(Param))}&"

                    if ParamsString:
                        RedirectBase += f"?{ParamsString[:-1]}"

                Location = urljoin(RedirectBase, LocationHeader).split("#", 1)[0]

                if Location in RedirectedLocations:
                    xbmc.log(f"EMBY.emby.http: Redirect loop on {ConnectionId}", xbmc.LOGWARNING)
                    self.Common.socket_close(ConnectionId)
                    self.Response[RequestId] = (StatusCode, Header, Payload)
                    break

                RedirectedLocations.add(Location)
                self.Common.socket_close(ConnectionId)
                CurrentScheme, CurrentHostname, CurrentPort, _ = utils.get_url_info(ConnectionString)
                Scheme, Hostname, Port, _ = utils.get_url_info(Location)

                if CurrentScheme.lower() != Scheme.lower() or CurrentHostname.lower() != Hostname.lower() or CurrentPort != Port:
                    RedirectedCrossOrigin = True

                Scheme, Hostname, Port, _ = utils.get_url_info(Location)
                Host = f"[{Hostname}]" if ":" in Hostname else Hostname
                ConnectionString = f"{Scheme}://{Host}:{Port}"

                LocationParts = urlsplit(Location)
                Handler = LocationParts.path.lstrip("/")

                if LocationParts.query:
                    Handler += f"?{LocationParts.query}"

                if Method in ("GET", "HEAD"):
                    Params = {}
                elif StatusCode == 303 and Method not in ("GET", "HEAD"):
                    Method = "GET"
                    Params = {}

                if ConnectionId == "MAIN" and StatusCode in (301, 308) and not RedirectedCrossOrigin:
                    self.ServerData['ServerUrl'] = f"{ConnectionString}{CurrentSubUrl}"

                continue

            if CloseConnection:
                self.Common.socket_close(ConnectionId)

            if SimilarRequest:
                # An optional recommendation lookup should not reconnect or disconnect the server.
                self.Response[RequestId] = (StatusCode, Header, Payload)
                break

            if StatusCode in (200, 206): # OK / partial content
                self.Response[RequestId] = (StatusCode, Header, Payload)
                break

            if StatusCode == 204: # OK, no data
                self.Response[RequestId] = (StatusCode, Header, Payload)
                break

            if StatusCode == 401: # Unauthorized
                Text = f"{utils.Translate(33147)}\n{str(Payload)}"
                xbmc.log(f"EMBY.emby.http: Server rejected authentication on {ConnectionId} (HTTP {StatusCode})", xbmc.LOGERROR)
                utils.Dialog.notification(heading=utils.addon_name, message=Text, time=utils.displayMessage)

                if self.ServerData['ServerId'] in utils.EmbyServers:
                    # stop() waits for queued HTTP workers, including this caller.
                    utils.start_thread(utils.EmbyServers[self.ServerData['ServerId']].ServerDisconnect, (True,))

                self.Response[RequestId] = noData(StatusCode, {}, Binary)
                break

            if StatusCode == 403: # Access denied
                Text = f"{utils.Translate(33696)}\n{str(Payload)}"
                xbmc.log(f"EMBY.emby.http: Access denied on {ConnectionId} (HTTP {StatusCode})", xbmc.LOGDEBUG)
                utils.Dialog.notification(heading=utils.addon_name, message=Text, time=utils.displayMessage)
                self.Response[RequestId] = noData(StatusCode, {}, Binary)
                break

            if StatusCode == 605:
                self.Common.socket_close(ConnectionId)

                if not ChangeQuery and self.ServerData['ServerId'] in utils.EmbyServers:
                    utils.EmbyServers[self.ServerData['ServerId']].ServerReconnect(True)

                self.Response[RequestId] = noData(StatusCode, {}, Binary)
                break

            if StatusCode in (600, 698): # no data received, broken pipes, undefined error, Socket IO error
                if Method in ("GET", "HEAD", "PUT", "DELETE", "OPTIONS", "TRACE"):
                    RetryCounter += 1
                    self.Common.socket_close(ConnectionId)

                    if not self.Running or utils.SystemShutdown:
                        self.Response[RequestId] = noData(601, {}, Binary)
                        break

                    if RetryCounter >= 10:
                        self.Response[RequestId] = noData(StatusCode, {}, Binary)
                        break

                    continue

                self.Response[RequestId] = noData(StatusCode, {}, Binary)
                break

            if StatusCode in (602, 603): # timeouts
                xbmc.log(f"EMBY.emby.http: Request timeout {StatusCode} / {ConnectionId}", xbmc.LOGDEBUG)
                self.Common.socket_close(ConnectionId)
                self.Response[RequestId] = noData(StatusCode, {}, Binary)
                break

            if StatusCode == 601: # quit
                self.Response[RequestId] = noData(StatusCode, {}, Binary)
                break

            if StatusCode == 503: # Service Unavailable, usually happens when server is (re)booting
                self.Response[RequestId] = noData(StatusCode, {}, Binary)

                if not ChangeQuery and self.ServerData['ServerId'] in utils.EmbyServers:
                    utils.EmbyServers[self.ServerData['ServerId']].ServerReconnect(True)

                break

            xbmc.log(f"EMBY.emby.http: Request failed on {ConnectionId} with status {StatusCode}", xbmc.LOGDEBUG)
            self.Response[RequestId] = noData(StatusCode, {}, Binary)
            break

    def finish_request(self, ConnectionId, RequestId):
        with utils.SafeLock(self.ResponseLock):
            if RequestId in self.ResponseCanceled:
                self.release_canceled_request(ConnectionId, RequestId)
            elif RequestId in self.RequestBusy and self.RequestBusy[RequestId].locked():
                self.RequestBusy[RequestId].release()

    def release_canceled_request(self, ConnectionId, RequestId):
        # Both callers hold ResponseLock, so completion and cancellation clean up once.
        self.ResponseCanceled.discard(RequestId)
        self.Response.pop(RequestId, None)
        RequestLock = self.RequestBusy.pop(RequestId, None)
        if RequestLock and RequestLock.locked():
            RequestLock.release()
        if ConnectionId in self.RequestBusy and self.RequestBusy[ConnectionId].locked():
            self.RequestBusy[ConnectionId].release()
        if ConnectionId not in ("MAIN", "MAINFALLBACK"):
            self.RequestBusy.pop(ConnectionId, None)

    def update_header(self, ConnectionId):
        if 'X-Emby-Token' not in self.Connection[ConnectionId]["RequestHeader"] and self.ServerData['AccessToken'] and self.ServerData['UserId']:
            self.Connection[ConnectionId]["RequestHeader"].update({'Authorization': f'{self.Connection[ConnectionId]["RequestHeader"]["Authorization"]}, Emby UserId="{self.ServerData["UserId"]}"', 'X-Emby-Token': self.ServerData['AccessToken']})

    # No return values are expected, usually also lower priority
    def async_commands(self):

        # Process commands
        while True:
            CommandsReceived = self.Queues["ASYNC"].getall() # (Method, URL-handler, Parameters, Priority)

            # Sort by Priority:
            CommandsPriority = ()
            CommandsRegular = ()

            for CommandReceived in CommandsReceived:
                InsertCommand = ((CommandReceived[0], CommandReceived[1], CommandReceived[2]),)

                if CommandReceived[3]: # Priority
                    CommandsPriority += InsertCommand
                else: # Regular command
                    CommandsRegular += InsertCommand

            StoppedSessions = {Command[2]['PlaySessionId'] for Command in CommandsPriority
                               if Command[1] == "Sessions/Playing/Stopped" and Command[2].get('PlaySessionId')}
            for CommandPriority in CommandsPriority: # do not interrupt priority commands
                self.async_commands_worker(CommandPriority, True)

            for CommandRegular in CommandsRegular:
                # A stop can overtake a queued time update for its own session.
                # The initial runtime report has priority and stays before the stop.
                if CommandRegular[1] == "Sessions/Playing/Progress" and CommandRegular[2].get('PlaySessionId') in StoppedSessions:
                    continue
                if self.async_commands_worker(CommandRegular, False): # Shutdown
                    self.Common.socket_close("ASYNC")
                    self.disable_thread("ASYNC")
                    return

    def notify_playback_report(self, Command, Accepted=False):
        try:
            self.OnPlaybackReport(Command[1], Command[2], Accepted)
        except (OSError, RuntimeError, sqlite3.Error) as Error:
            xbmc.log(f"EMBY.emby.http: Failed to update movie resume source: {type(Error).__name__}", xbmc.LOGWARNING)

    def async_commands_worker(self, Command, Priority):
        if Command[0] == "QUIT":
            return True

        PlaybackReport = self.OnPlaybackReport and Command[1] in ("Sessions/Playing", "Sessions/Playing/Progress", "Sessions/Playing/Stopped")
        ReportPending = PlaybackReport
        with utils.SafeLock(self.RequestBusy["ASYNC"]):
            while True:
                # Connect socket
                if "ASYNC" not in self.Connection:
                    if self.Common.socket_open(self.ServerData['ServerUrl'], "ASYNC", False):
                        if not self.Running or utils.sleep(1):
                            return True

                        continue

                self.update_header("ASYNC")

                if ReportPending:
                    self.notify_playback_report(Command)
                    ReportPending = False

                TimeoutSend, TimeoutRecv = (1, 1) if Command[1] == "System/Ping" else (3, 3)
                StatusCode, _, _ = self.socket_request(Command[0], Command[1], Command[2], True,
                    TimeoutSend, TimeoutRecv, "ASYNC", self.ServerData['ServerUrl'], False)

                if PlaybackReport and Command[1] == "Sessions/Playing/Stopped" and 200 <= StatusCode < 300:
                    self.notify_playback_report(Command, Accepted=True)

                if StatusCode == 601: # quit
                    return True

                if StatusCode in (600, 605, 612, 698): # no data received, broken pipes, undefined error, Socket IO error -> Re-try
                    self.Common.socket_close("ASYNC")

                    if not self.Running or utils.sleep(0.1):
                        return True

                    continue

                if StatusCode in (602, 603): # timeouts
                    self.Common.socket_close("ASYNC")

                    if Priority:
                        xbmc.log(f"EMBY.emby.http: Async timeout {StatusCode}", xbmc.LOGDEBUG)

                return False

    def getPayloadByFrames(self, PayloadTotal, PayloadTotalLength, PayloadRecv, ConnectionId, TimeoutRecv, PayloadFrameLenght):
        PayloadFrameTotalLenght = PayloadFrameLenght + PayloadTotalLength

        if len(PayloadRecv) > PayloadFrameLenght:
            return None, None, 612

        PayloadTotalLength, PayloadTotal = self.processData(PayloadTotal, PayloadTotalLength, PayloadRecv)

        while PayloadTotalLength < PayloadFrameTotalLenght:
            StatusCodeSocket, PayloadRecv = self.Common.socket_io("", ConnectionId, TimeoutRecv)

            if StatusCodeSocket:
                return None, None, StatusCodeSocket

            PayloadRemaining = PayloadFrameTotalLenght - PayloadTotalLength

            if len(PayloadRecv) > PayloadRemaining:
                return None, None, 612

            PayloadTotalLength, PayloadTotal = self.processData(PayloadTotal, PayloadTotalLength, PayloadRecv)

        return PayloadTotal, PayloadTotalLength, 0

    def getPayloadUntilClose(self, PayloadTotal, PayloadTotalLength, PayloadRecv, ConnectionId, TimeoutRecv):
        PayloadTotalLength, PayloadTotal = self.processData(PayloadTotal, PayloadTotalLength, PayloadRecv)

        while True:
            StatusCodeSocket, PayloadRecv = self.Common.socket_io("", ConnectionId, TimeoutRecv)

            if StatusCodeSocket == 600 and not PayloadRecv:
                return PayloadTotal, PayloadTotalLength, 0

            if StatusCodeSocket:
                return None, None, StatusCodeSocket

            PayloadTotalLength, PayloadTotal = self.processData(PayloadTotal, PayloadTotalLength, PayloadRecv)

    def getPayloadByChunks(self, PayloadTotal, PayloadTotalLength, PayloadRecv, ConnectionId, TimeoutRecv):
        PayloadChunkBuffer = bytearray(PayloadRecv)

        while True:
            while b"\r\n" not in PayloadChunkBuffer:
                StatusCodeSocket, PayloadRecv = self.Common.socket_io("", ConnectionId, TimeoutRecv)

                if StatusCodeSocket:
                    return None, None, StatusCodeSocket

                PayloadChunkBuffer.extend(PayloadRecv)

            HeaderEnd = PayloadChunkBuffer.index(b"\r\n")
            ChunkDataLen = int(PayloadChunkBuffer[:HeaderEnd].split(b";", 1)[0].strip(), 16)
            del PayloadChunkBuffer[:HeaderEnd + 2]

            if not ChunkDataLen:
                while b"\r\n" not in PayloadChunkBuffer:
                    StatusCodeSocket, PayloadRecv = self.Common.socket_io("", ConnectionId, TimeoutRecv)

                    if StatusCodeSocket:
                        return None, None, StatusCodeSocket

                    PayloadChunkBuffer.extend(PayloadRecv)

                if PayloadChunkBuffer.startswith(b"\r\n"):
                    return PayloadTotal, PayloadTotalLength, 0

                while b"\r\n\r\n" not in PayloadChunkBuffer:
                    StatusCodeSocket, PayloadRecv = self.Common.socket_io("", ConnectionId, TimeoutRecv)

                    if StatusCodeSocket:
                        return None, None, StatusCodeSocket

                    PayloadChunkBuffer.extend(PayloadRecv)

                return PayloadTotal, PayloadTotalLength, 0

            while len(PayloadChunkBuffer) < ChunkDataLen + 2:
                StatusCodeSocket, PayloadRecv = self.Common.socket_io("", ConnectionId, TimeoutRecv)

                if StatusCodeSocket:
                    return None, None, StatusCodeSocket

                PayloadChunkBuffer.extend(PayloadRecv)

            Data = bytes(memoryview(PayloadChunkBuffer)[:ChunkDataLen])
            PayloadTotalLength, PayloadTotal = self.processData(PayloadTotal, PayloadTotalLength, Data)
            del PayloadChunkBuffer[:ChunkDataLen + 2]


    def disable_thread(self, Id):
        self.ThreadsRunning[Id] = False

        with utils.SafeLock(self.HTTPThreadsRunningCondition):
            self.HTTPThreadsRunningCondition.notify_all()

    def processData(self, PayloadTotal, PayloadTotalLength, Data):
        PayloadTotalLength += len(Data)

        PayloadTotal.append(Data)

        return PayloadTotalLength, PayloadTotal


# Return empty data
def noData(StatusCode, Header, Binary):
    if Binary:
        return (StatusCode, Header, b"")

    return (StatusCode, Header, {})
