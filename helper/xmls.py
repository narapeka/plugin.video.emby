import os
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree
import xbmc
import xbmcvfs
from . import utils


InitialSettings = Path(__file__).parent.parent / "resources" / "initial-settings"
AdvancedSettingsPath = "special://profile/advancedsettings.xml"
ArtworkLimits = {"imageres": 1440, "fanartres": 2160}
LegacyRepository = ("kodi.emby.tv", "http://kodi.emby.tv")
ProfileSources = {
    "files": ("e4kng", "https://MediaBrowser.github.io/e4kng_kodi_repo/"),
    "video": ("emby-for-kodi-next-gen-addon-video", utils.ProxyBaseUrl),
    "music": ("emby-for-kodi-next-gen-addon-music", utils.ProxyBaseUrl),
}


def get_Section(FileData, Id):
    PosStart = FileData.find(f"<{Id}>")

    if PosStart != -1:
        PosEnd = FileData.find(f"</{Id}>")

        if PosEnd == -1:
            xbmc.log(f"EMBY.helper.xmls: Missing closing tag for {Id}", xbmc.LOGERROR)
        else:
            return FileData[PosStart + len(f"<{Id}>"):PosEnd]

    return ""

def replace_Section(Id, SectionReplace, SectionMain):
    PosStart = SectionMain.find(f"<{Id}>")
    PosEnd = SectionMain.find(f"</{Id}>")
    return SectionMain[:PosStart + len(f"<{Id}>")] + "\n" + SectionReplace + "\n    " + SectionMain[PosEnd:]

def add_replace_Section(Id, IdSub, SectionReplace, SectionMain):
    PosSubStart = SectionMain.find(f"<{IdSub}>") + len(f"<{IdSub}>")
    PosSubEnd = SectionMain.find(f"</{IdSub}>", PosSubStart)
    PosStart = SectionMain.find(f"<{Id}>", PosSubStart, PosSubEnd)

    if PosStart == -1:
        return SectionMain[:PosSubEnd] + "\n        " + SectionReplace + "\n    " + SectionMain[PosSubEnd:]

    PosEnd = SectionMain.find(f"</{Id}>", PosStart, PosSubEnd)
    return SectionMain[:PosStart] + SectionReplace + SectionMain[PosEnd + len(f"</{Id}>"):]

def get_value(Id, Data):
    Pos = Data.find(Id)

    if Pos != -1:
        Value = Data[Pos:]
        Value = Value[Value.find(">") + 1:]
        return Value[:Value.find("<")]

    return ""

def _matches_source(source, pair):
    paths = source.findall("path")
    name, url = pair
    if source.findtext("name") != name or len(paths) != 1:
        return False
    if pair in (LegacyRepository, ProfileSources["files"]):
        return (paths[0].text or "").rstrip("/") == url.rstrip("/")
    return paths[0].text == url


def _ensure_repository(files):
    name, url = ProfileSources["files"]
    entries = files.findall("source")
    current = [item for item in entries if _matches_source(item, ProfileSources["files"])]
    legacy = [item for item in entries if _matches_source(item, LegacyRepository)]
    if current:
        for item in legacy + current[1:]:
            files.remove(item)
        return bool(legacy) or len(current) > 1

    # Do not rename a custom source or duplicate an existing alias.
    if any(item.findtext("name") == name for item in entries) or any(
            (path.text or "").rstrip("/") == url.rstrip("/") for path in files.findall("source/path")):
        return False

    if legacy:
        legacy[0].find("name").text = name
        legacy[0].find("path").text = url
        for item in legacy[1:]:
            files.remove(item)
    else:
        _add_source(files, name, url)
    return True


def _add_source(parent, name, url):
    source = ElementTree.SubElement(parent, "source")
    ElementTree.SubElement(source, "name").text = name
    ElementTree.SubElement(source, "path", pathversion="1").text = url
    ElementTree.SubElement(source, "allowsharing").text = "false"


def sources():
    """Set up Kodi sources on first install and after a reset only."""
    profile = "special://profile/sources.xml"
    try:
        path = xbmcvfs.translatePath(profile)
        virtual = "://" in path
        if virtual:
            source = StringIO(utils.readFileString(profile)) if xbmcvfs.exists(profile) else None
        else:
            source = Path(path) if os.path.isfile(path) and os.path.getsize(path) else None
        root = _read_config(source or InitialSettings / "sources.xml", "sources").getroot()
        changed = source is None
        for section, (name, url) in ProfileSources.items():
            parent = root.find(section)
            if parent is None:
                parent = ElementTree.SubElement(root, section)
            if section == "files":
                changed |= _ensure_repository(parent)
            elif not any(item.findtext("name") == name for item in parent.findall("source")):
                _add_source(parent, name, url)
                changed = True

        if changed:
            write = utils.writeFile if virtual else utils.writeFileAtomic
            write(profile, ElementTree.tostring(root, encoding="utf-8", xml_declaration=True))
    except (OSError, ElementTree.ParseError, ValueError) as error:
        xbmc.log(f"EMBY.helper.xmls: Cannot update {profile}: {error}", xbmc.LOGERROR)


# Settings table for audio and subtitle tracks.
def load_defaultvideosettings():
    FileData = utils.readFileString('special://profile/guisettings.xml')

    if FileData:
        SubtitlesLanguage = get_value("subtitles.languages", FileData)
        LocalSubtitlesLanguage = get_value("locale.subtitlelanguage", FileData)
        ShowSubtitles = bool(get_Section(FileData, "showsubtitles") == 'true')

        if LocalSubtitlesLanguage == "default":
            SubtitlesLanguage = xbmc.getLanguage(xbmc.ISO_639_2)
        elif LocalSubtitlesLanguage != "original":
            SubtitlesLanguage = LocalSubtitlesLanguage

        return {'SubtitlesLanguage': SubtitlesLanguage, 'ShowSubtitles': ShowSubtitles}

    return {}

def load_video_resume_limits():
    IgnoreStartSeconds = 180
    IgnoreEndPercent = 8.0
    ProfileSettings = AdvancedSettingsPath
    if not xbmcvfs.exists(ProfileSettings):
        ProfileSettings = "special://masterprofile/advancedsettings.xml"

    for Filepath in ("special://xbmc/system/advancedsettings.xml", ProfileSettings):
        FileData = utils.readFileString(Filepath)
        if not FileData:
            continue

        try:
            Video = ElementTree.fromstring(FileData).find("video")
        except ElementTree.ParseError:
            continue

        if Video is None:
            continue

        try:
            IgnoreStartSeconds = min(900, max(0, int(Video.findtext("ignoresecondsatstart", IgnoreStartSeconds))))
        except ValueError:
            pass

        try:
            IgnoreEndPercent = min(100.0, max(0.0, float(Video.findtext("ignorepercentatend", IgnoreEndPercent))))
        except ValueError:
            pass

    return IgnoreStartSeconds, IgnoreEndPercent


def advanced_settings(CurlTimeout=None):
    if CurlTimeout is None:
        CurlTimeout = utils.curltimeouts

    Filepath = AdvancedSettingsPath
    FileData = utils.readFileString(Filepath)
    Changed = not FileData
    SectionMain = get_Section(
        FileData or utils.readFileString(str(InitialSettings / "advancedsettings.xml")), "advancedsettings"
    )
    SectionData = get_Section(SectionMain, "network")

    if not SectionData:
        SectionMain += '\n    <network>'
        SectionMain += f'\n        <curlclienttimeout>{CurlTimeout}</curlclienttimeout>'
        SectionMain += '\n    </network>'
        Changed = True
    else:
        SectionData = get_Section(SectionData, "curlclienttimeout")

        if str(CurlTimeout) != SectionData:
            SectionMain = add_replace_Section("curlclienttimeout", "network", f"<curlclienttimeout>{CurlTimeout}</curlclienttimeout>", SectionMain)
            Changed = True

    SectionData = get_Section(SectionMain, "videolibrary")

    if not SectionData:
        SectionMain += '\n  <videolibrary>'
        SectionMain += '\n      <dateadded>0</dateadded>' # Disable read dateadded from files, this results in blocking stat/HEAD request in webservice.py
        SectionMain += '\n  </videolibrary>'
        Changed = True
    else:
        SectionData = get_Section(SectionData, "dateadded")

        if "0" != SectionData:
            SectionMain = add_replace_Section("dateadded", "videolibrary", "<dateadded>0</dateadded>", SectionMain)
            Changed = True

    SectionData = get_Section(SectionMain, "musiclibrary")

    if not SectionData:
        SectionMain += '\n  <musiclibrary>'
        SectionMain += '\n      <dateadded>0</dateadded>'
        SectionMain += '\n  </musiclibrary>'
        Changed = True
    else:
        SectionData = get_Section(SectionData, "dateadded")

        if "0" != SectionData:
            SectionMain = add_replace_Section("dateadded", "musiclibrary", "<dateadded>0</dateadded>", SectionMain)
            Changed = True

    SectionData = get_Section(SectionMain, "video")

    if not SectionData:
        SectionMain += '\n    <video>'
        SectionMain += '\n        <excludefromlisting>'
        SectionMain += '\n            <regexp>^http:\\/\\/127.0.0.1:57342(?!.*(dynamic|musicvideo|tvshows|video|movies))</regexp>'
        SectionMain += '\n        </excludefromlisting>'
        SectionMain += '\n        <excludefromscan>'
        SectionMain += '\n            <regexp>http://127.0.0.1:57342/</regexp>'
        SectionMain += '\n        </excludefromscan>'
        SectionMain += '\n        <excludetvshowsfromscan>'
        SectionMain += '\n            <regexp>http://127.0.0.1:57342/</regexp>'
        SectionMain += '\n        </excludetvshowsfromscan>'
        SectionMain += '\n    </video>'
        Changed = True
    elif "<regexp>http://127.0.0.1:57342/</regexp>" not in SectionData:
        SectionData += '\n        <excludefromlisting>'
        SectionData += '\n            <regexp>^http:\\/\\/127.0.0.1:57342(?!.*(dynamic|musicvideo|tvshows|video|movies))</regexp>'
        SectionData += '\n        </excludefromlisting>'
        SectionData += '\n        <excludefromscan>'
        SectionData += '\n            <regexp>http://127.0.0.1:57342/</regexp>'
        SectionData += '\n        </excludefromscan>'
        SectionData += '\n        <excludetvshowsfromscan>'
        SectionData += '\n            <regexp>http://127.0.0.1:57342/</regexp>'
        SectionData += '\n        </excludetvshowsfromscan>'
        SectionMain = replace_Section("video", SectionData, SectionMain)
        Changed = True

    SectionData = get_Section(SectionMain, "audio")

    if not SectionData:
        SectionMain += '\n    <audio>'
        SectionMain += '\n        <excludefromlisting>'
        SectionMain += '\n            <regexp>^http:\\/\\/127.0.0.1:57342(?!.*(dynamic|audio))</regexp>'
        SectionMain += '\n        </excludefromlisting>'
        SectionMain += '\n        <excludefromscan>'
        SectionMain += '\n            <regexp>http://127.0.0.1:57342/</regexp>'
        SectionMain += '\n        </excludefromscan>'
        SectionMain += '\n    </audio>'
        Changed = True
    elif "<regexp>http://127.0.0.1:57342/</regexp>" not in SectionData:
        SectionData += '\n        <excludefromlisting>'
        SectionData += '\n            <regexp>^http:\\/\\/127.0.0.1:57342(?!.*(dynamic|audio))</regexp>'
        SectionData += '\n        </excludefromlisting>'
        SectionData += '\n        <excludefromscan>'
        SectionData += '\n            <regexp>http://127.0.0.1:57342/</regexp>'
        SectionData += '\n        </excludefromscan>'
        SectionMain = replace_Section("audio", SectionData, SectionMain)
        Changed = True

    if Changed:
        SectionMain = f'<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n<advancedsettings>\n{SectionMain}\n</advancedsettings>'
        utils.writeFile(Filepath, SectionMain.encode("utf-8"))

    return Changed


def _read_config(path, name):
    parser = ElementTree.XMLParser(target=ElementTree.TreeBuilder(insert_comments=True, insert_pis=True))
    tree = ElementTree.parse(path, parser=parser)
    if tree.getroot().tag != name:
        raise ValueError(f"Unexpected root in {path}")
    return tree


def _restore_artwork_limits(root):
    changed = False
    for name, limit in ArtworkLimits.items():
        for entry in root.findall(f"{name}[@emby-gen-previous]"):
            previous = entry.attrib.pop("emby-gen-previous")
            changed = True
            # A later manual edit takes precedence over the saved value.
            if (entry.text or "").strip() == str(limit):
                if previous == "absent":
                    root.remove(entry)
                else:
                    entry.text = previous
    return changed


def artwork_settings(enabled):
    """Update the current profile and report whether Kodi needs a restart."""
    path = Path(xbmcvfs.translatePath(AdvancedSettingsPath))
    if not path.is_file():
        if not enabled:
            return False
        path = Path(xbmcvfs.translatePath("special://masterprofile/advancedsettings.xml"))

    root = _read_config(path, "advancedsettings").getroot() if path.is_file() else ElementTree.Element("advancedsettings")
    if enabled:
        system = utils.readFileString("special://xbmc/system/advancedsettings.xml")
        defaults = ElementTree.fromstring(system) if system else ElementTree.Element("advancedsettings")
        changed = False
        for name, limit in ArtworkLimits.items():
            entry = root.find(name)
            current = root.findtext(name) or defaults.findtext(name) or "0"
            if int(current) >= limit:
                continue

            # Kodi reads the element text. Keep its original value in the same
            # atomic write, without a separate backup of the user's profile.
            if entry is None:
                entry = ElementTree.SubElement(root, name, {"emby-gen-previous": "absent"})
                entry.tail = "\n"
            else:
                entry.set("emby-gen-previous", entry.text or "")
            entry.text = str(limit)
            changed = True
    else:
        changed = _restore_artwork_limits(root)

    if changed:
        utils.writeFileAtomic(AdvancedSettingsPath, ElementTree.tostring(root, encoding="utf-8", xml_declaration=True))
    return changed


def reset_configuration():
    rules = {
        "network/curlclienttimeout": str(utils.curltimeouts),
        "videolibrary/dateadded": "0",
        "musiclibrary/dateadded": "0",
        "video/excludefromlisting/regexp": r"^http:\/\/127.0.0.1:57342(?!.*(dynamic|musicvideo|tvshows|video|movies))",
        "audio/excludefromlisting/regexp": r"^http:\/\/127.0.0.1:57342(?!.*(dynamic|audio))",
        "video/excludefromscan/regexp": utils.ProxyBaseUrl,
        "video/excludetvshowsfromscan/regexp": utils.ProxyBaseUrl,
        "audio/excludefromscan/regexp": utils.ProxyBaseUrl,
    }

    changes = []
    for name in ("sources", "advancedsettings"):
        path = Path(xbmcvfs.translatePath(f"special://profile/{name}.xml"))
        if not path.is_file():
            continue

        tree = _read_config(path, name)
        root = tree.getroot()

        changed_sections = set()
        if name == "sources":
            for section, pair in ProfileSources.items():
                for parent in root.findall(section):
                    for source in parent.findall("source"):
                        if _matches_source(source, pair) or (section == "files" and _matches_source(source, LegacyRepository)):
                            parent.remove(source)
                            changed_sections.add(parent)
        else:
            if _restore_artwork_limits(root):
                changed_sections.add(root)
            for key, value in rules.items():
                section, tag = key.rsplit("/", 1)
                for parent in root.findall(section):
                    for entry in parent.findall(tag):
                        if (entry.text or "").strip() == value:
                            parent.remove(entry)
                            changed_sections.add(parent)

        if changed_sections:
            parents = {child: parent for parent in root.iter() for child in parent}
            for section in changed_sections:
                while section is not root and not len(section) and not section.attrib and not (section.text or "").strip():
                    parent = parents[section]
                    parent.remove(section)
                    section = parent
            changes.append((path, tree))

    for path, tree in changes:
        with NamedTemporaryFile(dir=path.parent, delete=False) as output:
            temporary = Path(output.name)

        try:
            tree.write(temporary, encoding="utf-8", xml_declaration=True)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
