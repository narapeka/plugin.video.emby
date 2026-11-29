from helper import utils, copy
from . import common, musicgenre, tag, studio, person, musicartist, boxsets


class MusicVideo:
    def __init__(self, Library, SQLs):
        self.Library = Library
        self.SQLs = SQLs.copy()
        self.SQLs['music'] = None
        self.MusicGenreObject = musicgenre.MusicGenre(Library, self.SQLs)
        self.MusicArtistObject = musicartist.MusicArtist(Library, self.SQLs)
        self.TagObject = tag.Tag(Library, self.SQLs)
        self.StudioObject = studio.Studio(Library, self.SQLs)
        self.PersonObject = person.Person(Library, self.SQLs)
        self.BoxSetObject = boxsets.BoxSets(Library, self.SQLs)

    def update_SQLs(self, SQLs): # When paused, databases are closed and re-opened -> Update database
        self.SQLs = SQLs.copy()
        self.SQLs['music'] = None
        self.MusicGenreObject.update_SQLs(self.SQLs)
        self.MusicArtistObject.update_SQLs(self.SQLs)
        self.TagObject.update_SQLs(self.SQLs)
        self.StudioObject.update_SQLs(self.SQLs)
        self.PersonObject.update_SQLs(self.SQLs)
        self.BoxSetObject.update_SQLs(self.SQLs)

    def change(self, Item, IncrementalSync, PlaylistTag=False):
        if not common.verify_content(Item, "musicvideo"):
            return False

        if not common.load_ExistingItem(Item, self.Library, self.SQLs["emby"], "MusicVideo"):
            return False

        common.set_TracksByMediasourceName(Item)
        common.set_RunTimeTicks(Item)
        common.set_streams(Item)
        common.set_common(Item, self.Library.ServerData['ServerId'], False, IncrementalSync)
        Item['Album'] = Item.get('Album', "--NO INFO--")

        # Load Arrays
        LibraryIds = common.get_Ids_SingleContent(Item['LibraryIds'])
        KodiItemIds = common.get_Ids_SingleContent(Item['KodiItemId'])
        KodiPathIds = common.get_Ids_SingleContent(Item['KodiPathId'])
        KodiFileIds = common.get_Ids_SingleContent(Item['KodiFileId'])

        for Index, LibraryId in enumerate(LibraryIds):
            UpdateItem = copy.Object(Item)
            UpdateItem['LibraryId'] = LibraryId
            KodiItemIdCurrent = KodiItemIds[Index]
            KodiPathIdCurrent = KodiPathIds[Index]
            KodiFileIdCurrent = KodiFileIds[Index]
            UpdateItem['KodiItemId'] = KodiItemIdCurrent
            UpdateItem['KodiFileId'] = KodiFileIdCurrent
            EmbyMusicArtistIds, EmbyMusicGenreIds = self.set_metadata(UpdateItem, IncrementalSync)
            common.delete_ContentItemReferences(KodiItemIdCurrent, KodiFileIdCurrent, self.SQLs, "musicvideo", False, Item['MediaSources'][0]['KodiStreams']['Subtitle'] or Item['MediaSources'][0]['KodiStreams']['Audio'] or Item['MediaSources'][0]['KodiStreams']['Video'])
            common.set_path_filename(UpdateItem, self.Library.ServerData['ServerId'], None)
            common.set_multipart(UpdateItem, self.Library)
            if LibraryId == Item['LibraryId']:
                Item['KodiPath'] = UpdateItem['KodiPath']
                Item['KodiFilename'] = UpdateItem['KodiFilename']
                Item['KodiFullPath'] = UpdateItem['KodiFullPath']
            self.assign_metadata(UpdateItem, KodiItemIdCurrent, KodiFileIdCurrent)
            self.SQLs["video"].update_musicvideos(KodiItemIdCurrent, KodiFileIdCurrent, UpdateItem['Name'], UpdateItem['KodiArtwork']['poster'], UpdateItem['KodiRunTimeTicks'], UpdateItem['Directors'], UpdateItem['Studio'], UpdateItem['Overview'], UpdateItem['Album'], UpdateItem['MusicArtist'], UpdateItem['MusicGenre'], UpdateItem['IndexNumber'], UpdateItem['KodiPremiereDate'], UpdateItem['KodiFilename'], UpdateItem['KodiStackedFilename'], UpdateItem['KodiDateCreated'], KodiPathIdCurrent, UpdateItem['KodiPath'], bool(PlaylistTag), UpdateItem['KodiFullPath'])
            common.remove_old_EmbyMusicArtist(self.SQLs["emby"], UpdateItem['Id'], UpdateItem['LibraryId'], EmbyMusicArtistIds, self.MusicArtistObject, IncrementalSync)
            common.remove_old_EmbyMusicGenre(self.SQLs["emby"], UpdateItem['Id'], UpdateItem['LibraryId'], EmbyMusicGenreIds, self.MusicGenreObject, IncrementalSync)
            self.SQLs["emby"].update_reference_musicvideo(UpdateItem['Id'], UpdateItem['PresentationUniqueKey'], UpdateItem['LibraryId'], EmbyMusicArtistIds, EmbyMusicGenreIds, UpdateItem['Path'])

            common.add_multiversion(UpdateItem, "MusicVideo", self.Library, self.SQLs, EmbyMusicArtistIds, EmbyMusicGenreIds)
            del UpdateItem

        # New library (insert new Kodi record)
        if Item['LibraryId'] not in LibraryIds:
            if PlaylistTag:
                Item['TagItems'].append(PlaylistTag)

            EmbyMusicArtistIds, EmbyMusicGenreIds = self.set_metadata(Item, IncrementalSync)
            KodiItemIdCurrent = self.SQLs["video"].create_entry_musicvideos()
            KodiFileIdCurrent = self.SQLs["video"].create_entry_file()
            Item['KodiItemId'] = KodiItemIdCurrent
            Item['KodiFileId'] = KodiFileIdCurrent
            common.set_path_filename(Item, self.Library.ServerData['ServerId'], None)
            common.set_multipart(Item, self.Library)
            KodiPathIdCurrent = self.SQLs["video"].get_add_path(Item['KodiPath'], "musicvideos")
            Item['KodiItemId'] = common.add_Ids_SingleContent(KodiItemIds, KodiItemIdCurrent)
            Item['KodiFileId'] = common.add_Ids_SingleContent(KodiFileIds, KodiFileIdCurrent)
            Item['KodiPathId'] = common.add_Ids_SingleContent(KodiPathIds, KodiPathIdCurrent)
            Item['LibraryIds'] = common.add_Ids_SingleContent(LibraryIds, Item['LibraryId'])
            self.assign_metadata(Item, KodiItemIdCurrent, KodiFileIdCurrent)
            self.SQLs["video"].add_musicvideos(KodiItemIdCurrent, KodiFileIdCurrent, Item['Name'], Item['KodiArtwork']['poster'], Item['KodiRunTimeTicks'], Item['Directors'], Item['Studio'], Item['Overview'], Item['Album'], Item['MusicArtist'], Item['MusicGenre'], Item['IndexNumber'], Item['KodiFullPath'], KodiPathIdCurrent, Item['KodiPremiereDate'], Item['KodiDateCreated'], Item['KodiFilename'], Item['KodiStackedFilename'], bool(PlaylistTag))
            self.SQLs["emby"].add_reference_musicvideo(Item['Id'], Item['LibraryId'], KodiItemIds, KodiFileIds, Item['PresentationUniqueKey'], Item['Path'], KodiPathIds, Item['LibraryIds'], EmbyMusicArtistIds, EmbyMusicGenreIds)

            common.add_multiversion(Item, "MusicVideo", self.Library, self.SQLs, EmbyMusicArtistIds, EmbyMusicGenreIds)

        return not Item['UpdateItem']

    def set_metadata(self, Item, IncrementalSync):
        LibrarySyncedName = self.Library.LibrarySyncedNames[Item['LibraryId']]
        Item['TagItems'].append({"LibraryId": Item['LibraryId'], "Type": "Tag", "Id": f"{utils.MappingIds['Tag']}00{Item['LibraryId']}", "Name": LibrarySyncedName, "Memo": "library"})
        common.set_chapters(Item, self.Library.ServerData['ServerId'])
        common.set_MetaItems(Item, self.SQLs, self.MusicArtistObject, self.Library, "MusicArtist", 'ArtistItems', "video", IncrementalSync, Item['LibraryId'])
        common.set_MetaItems(Item, self.SQLs, self.MusicGenreObject, self.Library, "MusicGenre", 'GenreItems', "video", IncrementalSync, Item['LibraryId'])
        common.set_MetaItems(Item, self.SQLs, self.TagObject, self.Library, "Tag", 'TagItems', "", IncrementalSync, Item['LibraryId'])
        common.set_MetaItems(Item, self.SQLs, self.StudioObject, self.Library, "Studio", 'Studios', "", IncrementalSync, Item['LibraryId'])
        EmbyMusicArtistIds = common.get_Artist_Ids(Item, True, True, True)
        EmbyMusicGenreIds = common.get_MusicGenre_Ids(Item)
        common.set_people(Item, self.SQLs, self.PersonObject, self.Library, IncrementalSync)
        self.SQLs["emby"].add_streamdata(Item['Id'], Item['MediaSources'])
        return EmbyMusicArtistIds, EmbyMusicGenreIds

    def assign_metadata(self, Item, KodiItemIdCurrent, KodiFileIdCurrent):
        common.set_VideoCommon(KodiItemIdCurrent, KodiFileIdCurrent, Item, self.SQLs, "musicvideo")
        common.set_MusicGenre_links(KodiItemIdCurrent, self.SQLs, "musicvideo", Item["GenreItems"], 1)
        common.set_Studio_links(KodiItemIdCurrent, self.SQLs, "musicvideo", Item["Studios"])
        common.set_Tag_links(KodiItemIdCurrent, self.SQLs, "musicvideo", Item["TagItems"])
        common.set_Writer_links(KodiItemIdCurrent, self.SQLs, "musicvideo", Item["WritersItems"])
        common.set_Director_links(KodiItemIdCurrent, self.SQLs, "musicvideo", Item["DirectorsItems"])
        common.set_Actor_links(KodiItemIdCurrent, self.SQLs, "musicvideo", Item["CastItems"])
        common.set_Actor_MusicArtist_links(KodiItemIdCurrent, self.SQLs, "musicvideo", Item["ArtistItems"], Item['LibraryId'])
        self.SQLs["video"].add_uniqueids(KodiItemIdCurrent, Item['ProviderIds'], "musicvideo", 'imvdb')
        self.SQLs["video"].add_ratings(KodiItemIdCurrent, "musicvideo", "default", Item['CommunityRating'])

    def userdata(self, Item, IncrementalSync, UpdateKodiFavorite):
        if not common.verify_KodiIds(Item, IncrementalSync, True):
            return False

        FavoriteChanged = common.set_Favorite(Item)
        if FavoriteChanged:
            self.SQLs["emby"].update_favourite(Item['IsFavorite'], Item['Id'], "MusicVideo")
            if UpdateKodiFavorite and Item['Type'] != "Playlist":
                self.set_favorite(Item['IsFavorite'], Item)

        common.set_playstate(Item)
        common.set_RunTimeTicks(Item)
        Playstate = common.get_playstate_updates(Item)
        Update = False
        KodiItemIds = common.get_Ids_SingleContent(Item['KodiItemId'])
        KodiFileIds = common.get_Ids_SingleContent(Item['KodiFileId'])

        for KodiItemId, KodiFileId in zip(KodiItemIds, KodiFileIds):
            if FavoriteChanged:
                self.SQLs["video"].set_Favorite_Tag(Item['IsFavorite'], KodiItemId, "musicvideo")
            if self.SQLs["video"].update_bookmark_playstate(KodiFileId, Runtime=Item['KodiRunTimeTicks'], **Playstate):
                Update = True

        return Update

    def remove(self, Item, IncrementalSync):
        LibraryIdsRemove = ()
        LibraryIdStr = str(Item['LibraryId'])
        Item['LibraryIds'], Item['KodiItemId'], Item['KodiFileId'], Item['KodiPathId'] = self.SQLs["emby"].get_KodiIds_LibraryIds_from_ContentItem(Item['Id'], "MusicVideo") # (Re)Load LibraryIds, KodiItemId as references could be modify data after collecting

        if not Item['LibraryIds']:
            return

        self.set_favorite(False, Item)

        # Load Arrays
        LibraryIds = common.get_Ids_SingleContent(Item['LibraryIds'])
        KodiItemIds = common.get_Ids_SingleContent(Item['KodiItemId'])
        KodiPathIds = common.get_Ids_SingleContent(Item['KodiPathId'])
        KodiFileIds = common.get_Ids_SingleContent(Item['KodiFileId'])

        if LibraryIdStr not in LibraryIds:
            if not LibraryIdStr: # Realtime remove
                LibraryIdsRemove = LibraryIds
            else: # Select all items if a playlist library was removed (playlist libraryids syntax: LibraryId_PlaylistId)
                for EmbyLibraryId in LibraryIds:
                    if EmbyLibraryId.startswith(f"{LibraryIdStr}_"):
                        LibraryIdsRemove += (EmbyLibraryId,)
        else:
            LibraryIdsRemove = (LibraryIdStr,)

        for Item['LibraryId'] in LibraryIdsRemove:
            Item['LibraryId'] = str(Item['LibraryId'])

            if Item['LibraryId'] not in LibraryIds:
                continue

            Links = self.SQLs['emby'].get_Links(Item['Id'], Item['LibraryId'])
            Deleted = self.SQLs["emby"].remove_item(Item['Id'], "MusicVideo", Item['LibraryId'])
            common.delete_MusicArtist_Links(Item['LibraryId'], Links, self.MusicArtistObject, IncrementalSync, self.SQLs["emby"])
            common.delete_MusicGenre_Links(Item['LibraryId'], Links, self.MusicGenreObject, IncrementalSync, self.SQLs["emby"])
            Index = LibraryIds.index(Item['LibraryId'])

            if KodiItemIds:
                KodiItemIdCurrent = KodiItemIds[Index]
                KodiFileIdCurrent = KodiFileIds[Index]
                KodiPathIdCurrent = KodiPathIds[Index]
                Item['KodiItemId'] = common.del_Ids_SingleContent(KodiItemIds, KodiItemIdCurrent)
                Item['KodiFileId'] = common.del_Ids_SingleContent(KodiFileIds, KodiFileIdCurrent)
                Item['KodiPathId'] = common.del_Ids_SingleContent(KodiPathIds, KodiPathIdCurrent)
                common.delete_ContentItemReferences(KodiItemIdCurrent, KodiFileIdCurrent, self.SQLs, "musicvideo", True, True)
            else:
                KodiItemIdCurrent = None
                KodiFileIdCurrent = None

            self.SQLs["video"].delete_musicvideos(KodiItemIdCurrent, KodiFileIdCurrent)
            common.update_multiversion(self.SQLs["emby"], "MusicVideo", Item['Id'], Item['LibraryId'], Item.get('PresentationUniqueKey', ''))

            if not Deleted:
                Item['LibraryIds'] = common.del_Ids_SingleContent(LibraryIds, Item['LibraryId'])
                self.SQLs["emby"].update_deleted_musicvideo(Item['Id'], Item['KodiItemId'], Item['KodiFileId'], Item['KodiPathId'], Item['LibraryIds'])
                TagId = self.SQLs["emby"].get_KodiId_by_EmbyId_EmbyType(f"{utils.MappingIds['Tag']}00{Item['LibraryId']}", "Tag")
                self.SQLs["video"].delete_library_links_tags(KodiItemIdCurrent, "musicvideo", TagId)

    def set_favorite(self, IsFavorite, Item):
        common.validate_FavoriteImage(Item)

        if IsFavorite and not Item['KodiArtwork']['favourite'] or "KodiFullPath" not in Item:
            Item['KodiFullPath'], Item['KodiArtwork']['favourite'], Item['Name'] = self.SQLs["video"].get_favoriteData(Item['KodiFileId'], Item['KodiItemId'], "musicvideo")

        utils.FavoriteQueue.put((((Item['KodiArtwork']['favourite'] or ""), IsFavorite, Item['KodiFullPath'], Item['Name'].replace('"', "'"), "media", 0),))
