from __future__ import annotations

import logging
from typing import TYPE_CHECKING, ClassVar, override

import pykka
from mopidy import backend
from mopidy.media import MediaReader
from mopidy.models import Ref, SearchResult
from mopidy.types import DurationMs, Uri, UriScheme

from mopidy_tunein import Extension, http, translator, tunein

if TYPE_CHECKING:
    from collections.abc import Iterable

    import httpx
    from mopidy.audio import AudioProxy
    from mopidy.config import Config, ProxyConfig
    from mopidy.models import Image, Track
    from mopidy.types import Query, SearchField

logger = logging.getLogger(__name__)


def get_httpx_client(proxy_config: ProxyConfig) -> httpx.Client:
    user_agent = f"{Extension.dist_name}/{Extension.version}"
    return http.get_httpx_client(proxy_config=proxy_config, user_agent=user_agent)


class TuneInBackend(pykka.ThreadingActor, backend.Backend):
    uri_schemes: ClassVar[list[UriScheme]] = [UriScheme("tunein")]

    def __init__(self, config: Config, audio: AudioProxy) -> None:
        super().__init__()

        self._client = get_httpx_client(config["proxy"])

        self.media_reader = MediaReader.create(
            config=config, timeout=DurationMs(config["tunein"]["timeout"])
        )
        self.tunein = tunein.TuneIn(
            timeout=config["tunein"]["timeout"],
            filter_=config["tunein"]["filter"],
            formats=config["tunein"]["formats"],
            location=config["tunein"]["location"],
            client=self._client,
        )
        self.library = TuneInLibrary(self)
        self.playback = TuneInPlayback(audio=audio, backend=self)

    @override
    def on_stop(self) -> None:
        self._client.close()
        self.media_reader.close()


class TuneInLibrary(backend.LibraryProvider):
    backend: TuneInBackend
    root_directory = Ref.directory(uri=Uri("tunein:root"), name="TuneIn")

    @override
    def browse(self, uri: Uri) -> list[Ref]:
        variant, identifier = translator.parse_uri(uri)
        logger.debug(f"Browsing {uri!r}")
        if variant == "root":
            return self._browse_root()
        if variant is None or variant == "station" or identifier is None:
            # A station is a track, so there is nothing to browse.
            logger.debug(f"Cannot browse URI: {uri!r}")
            return []
        # pyright checks that every variant has a case here, because it
        # reports refs as possibly unbound when one is missing.
        match variant:
            case "category":
                refs = self._browse_category(identifier)
            case "location":
                refs = self._browse_location(identifier)
            case "section":
                refs = self._browse_section(identifier)
            case "stations":
                refs = self._browse_stations(identifier)
            case "related":
                refs = self._browse_related(identifier)
            case "shows":
                refs = self._browse_shows(identifier)
            case "episodes":
                refs = self._browse_episodes(identifier)
        return refs

    def _browse_root(self) -> list[Ref]:
        return [
            translator.category_to_ref(category)
            for category in self.backend.tunein.categories()
        ]

    def _browse_category(self, identifier: str) -> list[Ref]:
        return [
            translator.section_to_ref(section, identifier)
            for section in self.backend.tunein.categories(identifier)
        ]

    def _browse_location(self, identifier: str) -> list[Ref]:
        result = [
            translator.section_to_ref(location, "local")
            for location in self.backend.tunein.locations(identifier)
        ]
        result.extend(
            translator.station_to_ref(station)
            for station in self.backend.tunein.stations(identifier)
        )
        return result

    def _browse_section(self, identifier: str) -> list[Ref]:
        result: list[Ref] = []
        if self.backend.tunein.related(identifier):
            result.append(
                Ref.directory(uri=Uri(f"tunein:related:{identifier}"), name="Related")
            )
        if self.backend.tunein.shows(identifier):
            result.append(
                Ref.directory(uri=Uri(f"tunein:shows:{identifier}"), name="Shows")
            )
        result.extend(
            translator.section_to_ref(station)
            for station in self.backend.tunein.featured(identifier)
        )
        result.extend(
            translator.station_to_ref(station)
            for station in self.backend.tunein.local(identifier)
        )
        result.extend(
            translator.station_to_ref(station)
            for station in self.backend.tunein.stations(identifier)
        )
        result.extend(self._more_stations_ref(identifier))
        return result

    def _browse_stations(self, identifier: str) -> list[Ref]:
        guide_id, offset = translator.parse_page(identifier)
        result = [
            translator.station_to_ref(station)
            for station in self.backend.tunein.stations(guide_id, offset)
        ]
        result.extend(self._more_stations_ref(guide_id, offset))
        return result

    def _more_stations_ref(self, guide_id: str, offset: int = 0) -> list[Ref]:
        next_offset = self.backend.tunein.next_stations_offset(guide_id, offset)
        if next_offset is None:
            return []
        return [
            Ref.directory(
                uri=translator.unparse_page_uri(guide_id, next_offset),
                name="More stations",
            )
        ]

    def _browse_related(self, identifier: str) -> list[Ref]:
        return [
            translator.section_to_ref(section)
            for section in self.backend.tunein.related(identifier)
        ]

    def _browse_shows(self, identifier: str) -> list[Ref]:
        return [
            translator.show_to_ref(show)
            for show in self.backend.tunein.shows(identifier)
        ]

    def _browse_episodes(self, identifier: str) -> list[Ref]:
        return [
            translator.station_to_ref(episode)
            for episode in self.backend.tunein.episodes(identifier)
        ]

    @override
    def refresh(self, uri: Uri | None = None) -> None:
        self.backend.tunein.reload()

    @override
    def lookup(self, uri: Uri) -> list[Track]:
        variant, identifier = translator.parse_uri(uri)
        if variant != "station" or identifier is None:
            return []
        station = self.backend.tunein.station(identifier)
        if not station:
            return []

        track = translator.station_to_track(station)
        return [track]

    @override
    def get_images(self, uris: Iterable[Uri]) -> dict[Uri, list[Image]]:
        results: dict[Uri, list[Image]] = {}
        for uri in uris:
            variant, identifier = translator.parse_uri(uri)
            if variant != "station" or identifier is None:
                continue
            station = self.backend.tunein.station(identifier)
            image = translator.station_to_image(station)
            if image is not None:
                results[uri] = [image]
        return results

    @override
    def search(
        self,
        query: Query[SearchField] | None = None,
        uris: Iterable[Uri] | None = None,
        exact: bool = False,
    ) -> SearchResult | None:
        if query is None or not query:
            return None
        tunein_query = translator.mopidy_to_tunein_query(query)
        tracks = [
            translator.station_to_track(station)
            for station in self.backend.tunein.search(tunein_query)
        ]
        return SearchResult(uri=Uri("tunein:search"), tracks=tuple(tracks))


class TuneInPlayback(backend.PlaybackProvider):
    backend: TuneInBackend
    _live_uri: Uri | None = None

    @override
    def translate_uri(self, uri: Uri) -> Uri | None:
        self._live_uri = None
        _variant, identifier = translator.parse_uri(uri)
        if identifier is None:
            return None
        station = self.backend.tunein.station(identifier)
        if not station:
            return None
        stream_uris = self.backend.tunein.tune(station)
        while stream_uris:
            stream_uri = stream_uris.pop(0)
            logger.debug(f"Looking up URI: {stream_uri!r}")
            new_uri = self._find_playback_target(stream_uri)
            if new_uri:
                return new_uri
            logger.debug("Mopidy translate_uri failed.")
            new_uris = self.backend.tunein.parse_stream_url(stream_uri)
            if new_uris == [stream_uri]:
                logger.debug(f"Last attempt, play stream anyway: {stream_uri!r}")
                return stream_uri
            stream_uris.extend(new_uris)
        logger.debug("TuneIn lookup failed.")
        return None

    def _find_playback_target(self, uri: Uri) -> Uri | None:
        target = self.backend.media_reader.find_playback_target(uri)
        if target is None:
            return None

        # A radio stream cannot seek and has no duration.
        info = target.info
        if (
            info is not None
            and info.playable
            and not info.seekable
            and info.track.length is None
        ):
            self._live_uri = target.uri

        return target.uri

    @override
    def is_live(self, uri: Uri) -> bool:
        return uri == self._live_uri
