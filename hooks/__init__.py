def open_listener():
    # Keep the import path lightweight so Kodi can queue requests during startup.
    import socket
    import xbmc

    Listener = None
    try:
        Listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        Listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        Listener.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        Listener.bind(('127.0.0.1', 57342))
        Listener.listen()
        Listener.settimeout(0.1)
        return Listener
    except OSError as Error:
        if Listener is not None:
            Listener.close()
        xbmc.log(f"EMBY.hooks.webservice: Socket start (error) {Error}", xbmc.LOGERROR)
        return None
