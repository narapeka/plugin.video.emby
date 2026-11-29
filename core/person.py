from helper import utils
from . import common

class Person:
    def __init__(self, Library, SQLs):
        self.Library = Library
        self.SQLs = SQLs

    def update_SQLs(self, SQLs): # When paused, databases are closed and re-opened -> Update database
        self.SQLs = SQLs

    def add_people_batch(self, PeopleItems):
        if not PeopleItems or "999999999" not in self.Library.LibrarySyncedNames:
            return

        ServerId = self.Library.ServerData['ServerId']
        Prepared = []
        for People in PeopleItems:
            PrimaryTag = People.get('PrimaryImageTag')
            if PrimaryTag and PrimaryTag != "None":
                Url = utils.image_url(ServerId, People['Id'], 'Primary', PrimaryTag, "Person")
            else:
                Url = None
            Prepared.append((People['Id'], People['Name'], Url))

        VideoDB = self.SQLs["video"]
        EmbyDB = self.SQLs["emby"]
        KodiIds = VideoDB.add_people([(Name, Url) for _, Name, Url in Prepared])

        EmbyRows = []
        ArtRows = []
        for (EmbyId, _, Url), KodiId in zip(Prepared, KodiIds):
            if not KodiId:
                continue
            EmbyRows.append((EmbyId, KodiId))
            if Url:
                ArtRows.append((KodiId, "actor", "landscape", Url))
                ArtRows.append((KodiId, "actor", "thumb", Url))
                ArtRows.append((KodiId, "actor", "poster", Url))

        EmbyDB.add_reference_metadata_batch("999999999", "Person", EmbyRows)
        VideoDB.common_db.add_artwork_rows(ArtRows)

    def change(self, Item, IncrementalSync):
        Item['LibraryId'] = "999999999"

        if Item.get('NewPerson'):
            if 'Id' not in Item or Item['LibraryId'] not in self.Library.LibrarySyncedNames:
                return False
            Item['KodiItemId'] = ""
            Item['UpdateItem'] = False
        elif not common.load_ExistingItem(Item, self.Library, self.SQLs["emby"], "Person"):
            return False

        # New people must be selected by a synced work, not by a global/person event.
        if not Item['KodiItemId'] and not Item.get('PersonForItem'):
            return False

        common.set_KodiArtwork(Item, self.Library.ServerData['ServerId'], False)

        if Item['KodiItemId']:
            self.SQLs["video"].update_person(Item['KodiItemId'], Item['Name'], Item['KodiArtwork']['favourite'])
            self.SQLs["video"].common_db.replace_artwork(Item['KodiArtwork'], Item['KodiItemId'], "actor")
        else:
            Item['KodiItemId'] = self.SQLs["video"].add_person(Item['Name'], Item['KodiArtwork']['favourite'])
            self.SQLs["emby"].add_reference_metadata(Item['Id'], Item['LibraryId'], "Person", Item['KodiItemId'])
            self.SQLs["video"].common_db.add_artwork(Item['KodiArtwork'], Item['KodiItemId'], "actor")

        return not Item['UpdateItem']

    def remove(self, Item, IncrementalSync):
        Delete = self.SQLs["emby"].remove_item(Item['Id'], "Person", Item['LibraryId'])

        if Delete:
            if not common.verify_KodiIds(Item, IncrementalSync, False):
                return

            self.SQLs["video"].delete_people_by_Id(Item['KodiItemId'])
