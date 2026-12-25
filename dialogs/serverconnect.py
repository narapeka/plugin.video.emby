import xbmcgui
from helper import utils

ACTION_PARENT_DIR = 9
ACTION_PREVIOUS_MENU = 10
ACTION_BACK = 92
USER_IMAGE = 150
LIST = 155
CANCEL = 201
MESSAGE_BOX = 202
MESSAGE = 203
BUSY = 204
EMBY_CONNECT = 205
MANUAL_SERVER = 206


class ServerConnect(xbmcgui.WindowXMLDialog):
    def __init__(self, *args, **kwargs):
        self.user_image = ""
        self._connect_login = False
        self._manual_server = False
        self.message = None
        self.message_box = None
        self.busy = None
        self.list_ = None
        self.ServerSelected = {}
        self.Servers = []
        self.ConnectionMode = ""
        self.emby_connect = None
        xbmcgui.WindowXMLDialog.__init__(self, *args, **kwargs)

    def onInit(self):
        self.message = self.getControl(MESSAGE)
        self.message_box = self.getControl(MESSAGE_BOX)
        self.busy = self.getControl(BUSY)
        self.list_ = self.getControl(LIST)

        self.Servers = [server for server in self.Servers if server.get('Id') and server.get('Name')]
        for server in self.Servers:
            server_type = "wifi" if server.get('ExchangeToken') else "network"
            listitem = xbmcgui.ListItem(server['Name'])
            listitem.setProperty('server_type', server_type)
            self.list_.addItem(listitem)

        if self.user_image:
            self.getControl(USER_IMAGE).setImage(self.user_image)

        if not self.emby_connect:  # Change connect user
            self.getControl(EMBY_CONNECT).setLabel(f"[B]{utils.Translate(30618)}[/B]")

        self.list_.setEnabled(bool(self.Servers))
        self.setFocus(self.list_ if self.Servers else self.getControl(EMBY_CONNECT))

    def onAction(self, action):
        if action.getId() in (ACTION_BACK, ACTION_PREVIOUS_MENU, ACTION_PARENT_DIR):
            self.close()

    def onClick(self, controlId):
        # Kodi delivers a list click before the corresponding onAction callback.
        if controlId == LIST:
            position = self.list_.getSelectedPosition()
            if not 0 <= position < len(self.Servers):
                return
            server = self.Servers[position]
            self.ServerSelected = {
                'ServerId': server['Id'], 'ServerName': server['Name'],
                'LocalAddress': server.get('LocalAddress', ""),
                'RemoteAddress': server.get('RemoteAddress', ""),
                'EmbyConnectExchangeToken': server.get('ExchangeToken', ""),
            }
            self.message.setLabel(f"{utils.Translate(30610)} {server['Name']}...")
            self.message_box.setVisibleCondition('true')
            self.busy.setVisibleCondition('true')
            self.message_box.setVisibleCondition('false')
            self.ConnectionMode = "ListSelection"
        elif controlId == EMBY_CONNECT:
            self.ConnectionMode = "EmbyConnect"
        elif controlId == MANUAL_SERVER:
            self.ConnectionMode = "ManualAddress"
        elif controlId == CANCEL:
            self.ConnectionMode = ""
        else:
            return

        self.close()
