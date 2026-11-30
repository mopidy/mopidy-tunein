from __future__ import annotations

import logging
import time
from collections import OrderedDict
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

import httpx
from mopidy.types import Uri

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

logger = logging.getLogger(__name__)

type TuneInItem = dict[str, Any]
"""One category, section, show, or station from the TuneIn API."""

FORMAT_ARG_VARIANTS = ("Browse.ashx", "Search.ashx", "Tune.ashx")
"""The API requests that honour the formats argument."""

FORMAT_PRIORITY = ("mp3", "aac")
"""Stream formats, best first. Anything else goes last."""

PLACEHOLDER_STREAM = "notcompatible"
"""TuneIn answers with this recording for a station it cannot serve."""


class cache:  # noqa: N801
    # TODO: merge this to util library (copied from mopidy-spotify)

    def __init__(self, ctl: int = 0, ttl: int = 3600) -> None:
        self.cache: dict[Any, tuple[Any, float]] = {}
        self.ctl = ctl
        self.ttl = ttl
        self._call_count = 0

    def __call__[**P, R](self, func: Callable[P, R]) -> Callable[P, R]:
        def _memoized(*args: P.args, **kwargs: P.kwargs) -> R:
            now = time.time()
            key = (args, tuple(sorted(kwargs.items())))
            try:
                value, last_update = self.cache[key]
                age = now - last_update
                if self._call_count > self.ctl or age > self.ttl:
                    self._call_count = 0
                    raise AttributeError  # noqa: TRY301
                if self.ctl:
                    self._call_count += 1
            except (KeyError, AttributeError):
                value = func(*args, **kwargs)
                if value:
                    self.cache[key] = (value, now)
                return value
            except TypeError:
                return func(*args, **kwargs)
            else:
                return value

        return _memoized

    def clear(self) -> None:
        self.cache.clear()


def stream_priority(stream: TuneInItem) -> tuple[int, int]:
    """Order a station's streams, best first.

    Prefer the format over the bitrate. Mopidy keeps the first stream that
    it can open, so it cannot go back to another one, and MP3 plays with the
    GStreamer plugins that Mopidy already asks for, while AAC does not. MP3
    is also the higher bitrate for most stations that give both.
    """
    try:
        rank = FORMAT_PRIORITY.index(stream.get("media_type", ""))
    except ValueError:
        rank = len(FORMAT_PRIORITY)
    try:
        bitrate = int(stream.get("bitrate") or 0)
    except (TypeError, ValueError):
        bitrate = 0
    return (rank, -bitrate)


def page_offset(uri: str) -> int | None:
    values = parse_qs(urlparse(uri).query).get("offset", [])
    try:
        return int(values[0])
    except (IndexError, ValueError):
        return None


class TuneIn:
    """Wrapper for the TuneIn API."""

    ID_PROGRAM = "program"
    ID_STATION = "station"
    ID_GROUP = "group"
    ID_TOPIC = "topic"
    ID_CATEGORY = "category"
    ID_REGION = "region"
    ID_PODCAST = "podcast_category"
    ID_AFFILIATE = "affiliate"
    ID_STREAM = "stream"
    ID_UNKNOWN = "unknown"

    _tunein_cache = cache()

    def __init__(
        self,
        timeout: int,
        filter_: str | None = None,
        formats: Iterable[str] | None = None,
        location: str | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self._base_uri = "https://opml.radiotime.com/%s"
        self._client = client or httpx.Client(follow_redirects=True)
        self._timeout = timeout / 1000.0
        if filter_ in [TuneIn.ID_PROGRAM, TuneIn.ID_STATION]:
            self._filter = filter_[0]
        else:
            self._filter = None
        self._formats = ",".join(formats) if formats else None
        self._location = location or None
        self._stations: dict[str, TuneInItem] = {}

    def reload(self) -> None:
        self._stations.clear()
        self._tunein_cache.clear()

    def _flatten(self, data: Iterable[TuneInItem]) -> list[TuneInItem]:
        results = []
        for item in data:
            if "children" in item:
                results.extend(item["children"])
            else:
                results.append(item)
        return results

    def _filter_results(
        self,
        data: Iterable[TuneInItem],
        section_name: str | None = None,
        map_func: Callable[[TuneInItem], TuneInItem] | None = None,
    ) -> list[TuneInItem]:
        results: list[TuneInItem] = []

        def grab_item(item: TuneInItem) -> None:
            if "guide_id" not in item:
                return
            if map_func:
                station = map_func(item)
            elif item.get("type", "link") == "link":
                results.append(item)
                return
            else:
                station = item
            self._stations[station["guide_id"]] = station
            results.append(station)

        for item in data:
            if section_name is not None:
                section_key = item.get("key", "").lower()
                if section_key.startswith(section_name.lower()):
                    for child in item["children"]:
                        grab_item(child)
            else:
                grab_item(item)
        return results

    def categories(self, category: str = "") -> list[TuneInItem]:
        params: dict[str, str]
        if category == "location":
            params = {"id": "r0"}  # Annoying special case
        elif category == "language":
            return []  # TuneIn's API is a mess here, cba
        else:
            params = {"c": category}
        if category == "local" and self._location:
            params["latlon"] = self._location

        # Take a copy so we don't modify the cached data
        results = list(self._tunein("Browse.ashx", **params))
        if category in ("podcast", "local"):
            # Flatten the results!
            results = self._filter_results(self._flatten(results))
        elif category == "":
            trending: TuneInItem = {
                "text": "Trending",
                "key": "trending",
                "type": "link",
                "URL": self._base_uri % "Browse.ashx?c=trending",
            }
            # Filter out the language root category for now
            results = [x for x in results if x["key"] != "language"]
            results.append(trending)
        else:
            results = self._filter_results(results)
        return results

    def locations(self, location: str) -> list[TuneInItem]:
        results = self._tunein("Browse.ashx", id=location)
        # TODO: Support filters here
        return [x for x in results if x.get("type", "") == "link"]

    def _browse_page(self, guide_id: str, offset: int = 0) -> list[TuneInItem]:
        if offset:
            return self._tunein("Browse.ashx", id=guide_id, offset=str(offset))
        return self._tunein("Browse.ashx", id=guide_id)

    def _browse(self, section_name: str, guide_id: str) -> list[TuneInItem]:
        return self._filter_results(self._browse_page(guide_id), section_name)

    def next_stations_offset(self, guide_id: str, offset: int = 0) -> int | None:
        for item in self._browse_page(guide_id, offset):
            if not item.get("key", "").lower().startswith("station"):
                continue
            for child in item.get("children", []):
                if child.get("key") == "nextStations":
                    return page_offset(child.get("URL", ""))
        return None

    def featured(self, guide_id: str) -> list[TuneInItem]:
        return self._browse("Featured", guide_id)

    def local(self, guide_id: str) -> list[TuneInItem]:
        return self._browse("Local", guide_id)

    def stations(self, guide_id: str, offset: int = 0) -> list[TuneInItem]:
        return self._filter_results(self._browse_page(guide_id, offset), "Station")

    def related(self, guide_id: str) -> list[TuneInItem]:
        return self._browse("Related", guide_id)

    def shows(self, guide_id: str) -> list[TuneInItem]:
        return self._browse("Show", guide_id)

    def episodes(self, guide_id: str) -> list[TuneInItem]:
        results = self._tunein("Tune.ashx", c="pbrowse", id=guide_id)
        return self._filter_results(results, "Topic")

    def _map_listing(self, listing: TuneInItem) -> TuneInItem:
        # We've already checked 'guide_id' exists
        url_args = f"Tune.ashx?id={listing['guide_id']}"
        return {
            "text": listing.get("name", "???"),
            "guide_id": listing["guide_id"],
            "type": "audio",
            "image": listing.get("logo", ""),
            "subtext": listing.get("slogan", ""),
            "URL": self._base_uri % url_args,
        }

    def _station_info(self, station_id: str) -> TuneInItem | None:
        logger.debug(f"Fetching info for station {station_id}")
        results = self._tunein(
            "Describe.ashx", c="composite", detail="listing", id=station_id
        )
        listings = self._filter_results(results, "Listing", self._map_listing)
        if listings:
            return listings[0]
        return None

    def tune(self, station: TuneInItem) -> list[Uri]:
        logger.debug(f"Tuning station id {station['guide_id']}")
        streams = [
            stream
            for stream in self._tunein("Tune.ashx", id=station["guide_id"])
            if "url" in stream and PLACEHOLDER_STREAM not in stream["url"]
        ]
        streams.sort(key=stream_priority)
        stream_uris = [Uri(stream["url"]) for stream in streams]
        if not stream_uris:
            logger.error(f"Failed to tune station id {station['guide_id']}")
        return list(OrderedDict.fromkeys(stream_uris))

    def station(self, station_id: str) -> TuneInItem | None:
        if station_id in self._stations:
            return self._stations[station_id]
        station = self._station_info(station_id)
        if station:
            self._stations[station_id] = station
        return station

    def search(self, query: str) -> list[TuneInItem]:
        if not query:
            logger.debug("Empty search query")
            return []
        logger.debug(f"Searching TuneIn for '{query}'")
        params = {"query": query}
        if self._filter:
            params["filter"] = self._filter
        search_results = self._tunein("Search.ashx", **params)
        # Only return stations
        results = [
            item
            for item in self._flatten(search_results)
            if item.get("type", "") == "audio"
        ]
        for item in results:
            self._stations[item["guide_id"]] = item
        return results

    @_tunein_cache
    def _tunein(self, variant: str, **params: str) -> list[TuneInItem]:
        if variant in FORMAT_ARG_VARIANTS and self._formats:
            params["formats"] = self._formats
        uri = self._base_uri % variant
        logger.debug(f"TuneIn request: {uri!r} {params!r}")
        try:
            r = self._client.get(
                uri, params={"render": "json", **params}, timeout=self._timeout
            )
            r.raise_for_status()
            return r.json()["body"]
        except Exception as e:
            logger.info(f"TuneIn API request for {variant} failed: {e}")
        return []
