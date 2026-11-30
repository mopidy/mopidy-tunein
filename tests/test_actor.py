from unittest.mock import Mock

import pytest
from mopidy.media import MediaInfo, MediaReader, PlaybackTarget
from mopidy.models import Track
from mopidy.types import DurationMs, Uri

from mopidy_tunein import actor, tunein

STATION_URI = Uri("tunein:station:s1")
STREAM_URI = Uri("http://example.com/stream.pls")
PLAY_URI = Uri("http://example.com/stream.mp3")


@pytest.fixture
def media_reader() -> Mock:
    return Mock(spec=MediaReader)


@pytest.fixture
def tunein_api() -> Mock:
    api = Mock(spec=tunein.TuneIn)
    api.station.return_value = {"guide_id": "s1"}
    api.tune.return_value = [STREAM_URI]
    return api


@pytest.fixture
def playback(media_reader: Mock, tunein_api: Mock) -> actor.TuneInPlayback:
    backend = Mock(spec=actor.TuneInBackend)
    backend.media_reader = media_reader
    backend.tunein = tunein_api
    return actor.TuneInPlayback(audio=Mock(), backend=backend)


def test_translate_uri_gives_the_playback_target(
    playback: actor.TuneInPlayback, media_reader: Mock
) -> None:
    media_reader.find_playback_target.return_value = PlaybackTarget(
        uri=PLAY_URI, info=None, entry=None
    )

    assert playback.translate_uri(STATION_URI) == PLAY_URI
    media_reader.find_playback_target.assert_called_once_with(STREAM_URI)


def test_translate_uri_tries_the_tuned_uris_in_order(
    playback: actor.TuneInPlayback, media_reader: Mock, tunein_api: Mock
) -> None:
    other_stream_uri = Uri("http://example.com/other.m3u")
    tunein_api.tune.return_value = [STREAM_URI, other_stream_uri]
    media_reader.find_playback_target.side_effect = [
        None,
        PlaybackTarget(uri=PLAY_URI, info=None, entry=None),
    ]

    assert playback.translate_uri(STATION_URI) == PLAY_URI
    assert [c.args for c in media_reader.find_playback_target.call_args_list] == [
        (STREAM_URI,),
        (other_stream_uri,),
    ]


def test_translate_uri_gives_none_without_a_playback_target(
    playback: actor.TuneInPlayback, media_reader: Mock
) -> None:
    media_reader.find_playback_target.return_value = None

    assert playback.translate_uri(STATION_URI) is None


@pytest.mark.parametrize(
    ("playable", "seekable", "expected"),
    [
        pytest.param(True, False, True, id="live-stream"),
        pytest.param(True, True, False, id="seekable"),
        pytest.param(False, False, False, id="not-playable"),
    ],
)
def test_is_live_uses_the_media_info_of_the_playback_target(
    playback: actor.TuneInPlayback,
    media_reader: Mock,
    playable: bool,  # noqa: FBT001
    seekable: bool,  # noqa: FBT001
    expected: bool,  # noqa: FBT001
) -> None:
    info = MediaInfo(track=Track(uri=PLAY_URI), playable=playable, seekable=seekable)
    media_reader.find_playback_target.return_value = PlaybackTarget(
        uri=PLAY_URI, info=info, entry=None
    )
    playback.translate_uri(STATION_URI)

    assert playback.is_live(PLAY_URI) is expected


def test_is_live_is_false_for_an_unverified_playback_target(
    playback: actor.TuneInPlayback, media_reader: Mock
) -> None:
    media_reader.find_playback_target.return_value = PlaybackTarget(
        uri=PLAY_URI, info=None, entry=None
    )
    playback.translate_uri(STATION_URI)

    assert not playback.is_live(PLAY_URI)


def test_is_live_is_false_for_another_uri(
    playback: actor.TuneInPlayback, media_reader: Mock
) -> None:
    info = MediaInfo(track=Track(uri=PLAY_URI), playable=True, seekable=False)
    media_reader.find_playback_target.return_value = PlaybackTarget(
        uri=PLAY_URI, info=info, entry=None
    )
    playback.translate_uri(STATION_URI)

    assert not playback.is_live(Uri("http://example.com/other.mp3"))


def test_is_live_is_false_for_a_playback_target_with_a_duration(
    playback: actor.TuneInPlayback, media_reader: Mock
) -> None:
    info = MediaInfo(
        track=Track(uri=PLAY_URI, length=DurationMs(60_000)),
        playable=True,
        seekable=False,
    )
    media_reader.find_playback_target.return_value = PlaybackTarget(
        uri=PLAY_URI, info=info, entry=None
    )
    playback.translate_uri(STATION_URI)

    assert not playback.is_live(PLAY_URI)


def test_is_live_is_false_after_a_failed_lookup(
    playback: actor.TuneInPlayback, media_reader: Mock, tunein_api: Mock
) -> None:
    info = MediaInfo(track=Track(uri=PLAY_URI), playable=True, seekable=False)
    media_reader.find_playback_target.return_value = PlaybackTarget(
        uri=PLAY_URI, info=info, entry=None
    )
    playback.translate_uri(STATION_URI)
    tunein_api.station.return_value = None

    assert playback.translate_uri(STATION_URI) is None
    assert not playback.is_live(PLAY_URI)
