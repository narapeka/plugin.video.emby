import xbmc
from helper import versions, artwork

MediaIdMapping = {"m": "movie", "e": "episode", "M": "musicvideo", "p": "picture", "a": "song", "i": "movie", "v": "video"} # i=iso
SelectedIsoFilename = "selected.iso"
EpisodeVersionApi = "/api/v1/episodes/"
EpisodeMediaPrefix = EpisodeVersionApi + "media/"
MediaSourceContextMenu = None


def load_episode_versions(Payload):
    MetaData = load_MetaData(Payload, False, False)
    return MetaData if MetaData.get('KodiType') == 'episode' else {}


def load_selected_episode(Path):
    Path = Path.split('|', 1)[0]
    if not Path.startswith(EpisodeMediaPrefix):
        return {}

    Session, _, Selection = Path[len(EpisodeMediaPrefix):].partition('/')
    SourceId, _, Payload = Selection.partition('/')
    MetaData = load_episode_versions('/' + Payload)
    if not MetaData:
        return {}

    for Index, Source in enumerate(MetaData['MediaSources']):
        if Source[0]['Id'].encode('utf-8').hex() == SourceId:
            MetaData.update(SelectionIndexMediaSource=Index, PlaySessionId=Session,
                            EpisodeSelection=True, PreselectedEpisode=True, VersionSelectionDone=True)
            return MetaData

    return {}

def selected_iso_payload(Payload, SourceRecord):
    Prefix, MetaFolder, _ = Payload.rsplit('/', 2)
    Header = MetaFolder.rsplit('-', 1)[0]
    return f"{Prefix}/{Header}-{SourceRecord.encode('utf-8').hex().upper()}/{SelectedIsoFilename}"

def load_MetaData(Payload, isPicture, isAudio):
    try:
        return _load_MetaData(Payload, isPicture, isAudio)
    except (IndexError, KeyError, TypeError, ValueError, OverflowError) as Error:
        xbmc.log(f"EMBY.emby.metadata: Invalid proxy metadata ({type(Error).__name__})", xbmc.LOGDEBUG)
        return {}


def _load_MetaData(Payload, isPicture, isAudio):
    if not isinstance(Payload, str) or not Payload.startswith('/'):
        raise ValueError("Invalid proxy path")

    MetaData = {'isDynamic': False}
    PayloadMod = Payload

    if PayloadMod.startswith("/dynamic/"):
        MetaData['isDynamic'] = True
        PayloadMod = PayloadMod.replace("/dynamic", "")

    if PayloadMod.startswith("/http/"):
        PayloadMod = PayloadMod.replace("/http", "")

    PayloadSplit = PayloadMod.split("/")
    MediaSources = []

    if isPicture:  # Image/picture
        MetaData["PlayerId"] = -1
        Data = PayloadMod.split('/', 3)

        if len(Data) < 4:
            raise ValueError("Incomplete picture path")

        PosSlash = Data[3].find("/")

        if PosSlash != -1:
            Data = Data[3][:PosSlash] # MetaData
        else:
            Data = Data[3]

        Data = Data.split("-") # MetaData

        if len(Data) < 7:
            return {}

        ServerId = PayloadSplit[2]
        EmbyId = Data[1]
        int(Data[2]) # Validate the image index before sending it to Emby.
        Profile, Format = Data[6].rsplit(".", 1)
        if Format != artwork.PROFILES[Profile][2]:
            raise ValueError("Invalid picture format")
        MetaData.update({'ImageIndex': Data[2], 'ImageType': artwork.IMAGE_TYPES[Data[3]], 'ImageTag': Data[4], 'KodiType': "picture", 'Format': Format, 'ImageProfile': Profile})
    else:
        if isAudio:
            MetaData["PlayerId"] = 0
            MetaData["EmbyStreamType"] = "audio"
        else:
            MetaData["PlayerId"] = 1
            MetaData["EmbyStreamType"] = "videos"

        if len(PayloadSplit) < 8:
            raise ValueError("Incomplete media path")

        EmbyId = PayloadSplit[-3]
        ServerId = PayloadSplit[-6]
        Data = PayloadSplit[-2]
        Data = Data.split("-")

        if len(Data) < 5 or not Data[4]:
            raise ValueError("Incomplete media metadata")

        Data[4] = bytes.fromhex(Data[4]).decode('utf-8')
        KodiIds = []
        for Value in Data[1:3]:
            if Data[0] in ('a', 'M') and (not Value or "," in Value):
                # Older music paths contain no local ID or IDs from several libraries.
                # Neither can safely identify a single local item or file.
                if Value:
                    for Part in Value.split(","):
                        int(Part)
                KodiIds.append("")
            else:
                int(Value)
                KodiIds.append(Value)
        MetaData.update({'KodiId': KodiIds[0], 'KodiFileId': KodiIds[1]})

        # Extract metatdata, sperators are <>, ><, <<, :
        MetadataSubs = Data[4].split("<>")

        for Index, MetadataSub in enumerate(MetadataSubs):
            KodiStreamVideoIndex = 0
            KodiStreamAudioIndex = 0
            KodiStreamSubtitleIndex = 0
            MediaDatas = MetadataSub.split("<<")
            MediaSources.append([{}, [], [], []])

            for IndexSub, MediaData in enumerate(MediaDatas):
                if IndexSub == 0:
                    MediaSourceInfos = MediaData.split(":")

                    if len(MediaSourceInfos) < 4:
                        raise ValueError("Incomplete media source")

                    MediaSources[Index][0].update({'IntroStartPositionTicks': 0, 'IntroEndPositionTicks': 0, 'CreditsPositionTicks': 0, 'IsRemote': False})
                    MediaSources[Index][0]['IndexMappingVideoEmby'] = {}
                    MediaSources[Index][0]['IndexMappingAudioEmby'] = {}
                    MediaSources[Index][0]['IndexMappingSubtitleEmby'] = {}
                    MediaSources[Index][0]['IndexMappingVideoKodi'] = {}
                    MediaSources[Index][0]['IndexMappingAudioKodi'] = {}
                    MediaSources[Index][0]['IndexMappingSubtitleKodi'] = {}

                    for MediaSourceInfoIndex, MediaSourceInfo in enumerate(MediaSourceInfos):
                        if MediaSourceInfoIndex == 0:
                            MediaSources[Index][0]['Name'] = MediaSourceInfo.replace("<;>", ":")
                        elif MediaSourceInfoIndex == 1:
                            MediaSources[Index][0]['Size'] = MediaSourceInfo
                        elif MediaSourceInfoIndex == 2:
                            MediaSources[Index][0]['Id'] = MediaSourceInfo
                        elif MediaSourceInfoIndex == 3:
                            MediaSources[Index][0]['Path'] = MediaSourceInfo.replace("<;>", ":")
                        elif MediaSourceInfoIndex == 4:
                            MediaSources[Index][0]['IntroStartPositionTicks'] = int(MediaSourceInfo)
                        elif MediaSourceInfoIndex == 5:
                            MediaSources[Index][0]['IntroEndPositionTicks'] = int(MediaSourceInfo)
                        elif MediaSourceInfoIndex == 6:
                            MediaSources[Index][0]['CreditsPositionTicks'] = int(MediaSourceInfo)
                        elif MediaSourceInfoIndex == 7:
                            MediaSources[Index][0]['IsRemote'] = bool(int(MediaSourceInfo))
                        elif MediaSourceInfoIndex == 8 and MediaSourceInfo == '1':
                            if MediaSources[Index][0]['Path'].lower().startswith(('http://', 'https://')):
                                MediaSources[Index][0]['HttpIsoRecord'] = MetadataSub
                elif IndexSub == 1 and MediaData:
                    VideoStreams = MediaData.split("><")

                    for VideoStreamIndex, VideoStream in enumerate(VideoStreams):
                        MediaSources[Index][1].append({'Width': 0})
                        VideoStreamInfos = VideoStream.split(":")

                        if len(VideoStreamInfos) < 3:
                            raise ValueError("Incomplete video stream")

                        for VideoStreamInfoIndex, VideoStreamInfo in enumerate(VideoStreamInfos):
                            if VideoStreamInfoIndex == 0:
                                MediaSources[Index][1][VideoStreamIndex]['Codec'] = VideoStreamInfo
                            elif VideoStreamInfoIndex == 1:
                                MediaSources[Index][1][VideoStreamIndex]['BitRate'] = int(VideoStreamInfo)
                            elif VideoStreamInfoIndex == 2:
                                MediaSources[Index][1][VideoStreamIndex]['Index'] = VideoStreamInfo
                                MediaSources[Index][0]['IndexMappingVideoEmby'][str(VideoStreamInfo)] = KodiStreamVideoIndex
                                MediaSources[Index][0]['IndexMappingVideoKodi'][KodiStreamVideoIndex] = str(VideoStreamInfo)
                                KodiStreamVideoIndex += 1
                            elif VideoStreamInfoIndex == 3:
                                MediaSources[Index][1][VideoStreamIndex]['Width'] = int(VideoStreamInfo)
                elif IndexSub == 2 and MediaData:
                    AudioStreams = MediaData.split("><")

                    for AudioStreamIndex, AudioStream in enumerate(AudioStreams):
                        MediaSources[Index][2].append({})
                        AudioStreamInfos = AudioStream.split(":")

                        if len(AudioStreamInfos) < 4:
                            raise ValueError("Incomplete audio stream")

                        for AudioStreamInfoIndex, AudioStreamInfo in enumerate(AudioStreamInfos):
                            if AudioStreamInfoIndex == 0:
                                MediaSources[Index][2][AudioStreamIndex]['DisplayTitle'] = AudioStreamInfo
                            elif AudioStreamInfoIndex == 1:
                                MediaSources[Index][2][AudioStreamIndex]['Codec'] = AudioStreamInfo
                            elif AudioStreamInfoIndex == 2:
                                MediaSources[Index][2][AudioStreamIndex]['BitRate'] = int(AudioStreamInfo)
                            elif AudioStreamInfoIndex == 3:
                                MediaSources[Index][2][AudioStreamIndex]['Index'] = AudioStreamInfo
                                MediaSources[Index][0]['IndexMappingAudioEmby'][str(AudioStreamInfo)] = KodiStreamAudioIndex
                                MediaSources[Index][0]['IndexMappingAudioKodi'][KodiStreamAudioIndex] = str(AudioStreamInfo)
                                KodiStreamAudioIndex += 1
                elif IndexSub == 3 and MediaData:
                    SubtitleStreams = MediaData.split("><")

                    for SubtitleStreamIndex, SubtitleStream in enumerate(SubtitleStreams):
                        MediaSources[Index][3].append({'Forced': False})
                        SubtitleStreamInfos = SubtitleStream.split(":")

                        if len(SubtitleStreamInfos) < 5:
                            raise ValueError("Incomplete subtitle stream")

                        for SubtitleStreamInfoIndex, SubtitleStreamInfo in enumerate(SubtitleStreamInfos):
                            if SubtitleStreamInfoIndex == 0:
                                MediaSources[Index][3][SubtitleStreamIndex]['language'] = SubtitleStreamInfo
                            elif SubtitleStreamInfoIndex == 1:
                                MediaSources[Index][3][SubtitleStreamIndex]['DisplayTitle'] = SubtitleStreamInfo
                            elif SubtitleStreamInfoIndex == 2:
                                MediaSources[Index][3][SubtitleStreamIndex]['external'] = bool(int(SubtitleStreamInfo))
                            elif SubtitleStreamInfoIndex == 3:
                                MediaSources[Index][3][SubtitleStreamIndex]['Index'] = SubtitleStreamInfo
                                MediaSources[Index][0]['IndexMappingSubtitleEmby'][str(SubtitleStreamInfo)] = KodiStreamSubtitleIndex
                                MediaSources[Index][0]['IndexMappingSubtitleKodi'][KodiStreamSubtitleIndex] = str(SubtitleStreamInfo)
                                KodiStreamSubtitleIndex += 1
                            elif SubtitleStreamInfoIndex == 4:
                                MediaSources[Index][3][SubtitleStreamIndex]['Codec'] = SubtitleStreamInfo
                            elif SubtitleStreamInfoIndex == 5:
                                MediaSources[Index][3][SubtitleStreamIndex]['Forced'] = bool(int(SubtitleStreamInfo))

    if (Data[0] == 'p') != isPicture:
        raise ValueError("Mismatched picture metadata")

    if not ServerId or not EmbyId:
        raise ValueError("Missing server or item identity")

    MetaData.update({'MediaSources': versions.sort_sources(MediaSources), 'Payload': Payload, 'KodiType': MediaIdMapping[Data[0]], 'ServerId': ServerId, 'EmbyId': EmbyId, 'MediaType': Data[0], "DelayedContentSet": False, "SelectionIndexMediaSource": 0})
    return MetaData
