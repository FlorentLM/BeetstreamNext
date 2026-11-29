from __future__ import annotations

import time
from enum import IntEnum
import os
import re
import mediafile
from pathlib import Path
from typing import Any, NamedTuple
from collections.abc import Callable
from importlib.metadata import version, PackageNotFoundError

from beetsplug.beetstreamnext.utils.system import is_installed, cache_location, config_location, data_location


START_TIME = time.time()    # not a constant but...yeah


## Versions

SERVER_NAME: str = 'BeetstreamNext'

REPO_URL: str = 'https://github.com/FlorentLM/BeetstreamNext'
SUBSONIC_API_VER: str = '1.16.1'

try:
    SERVER_VERSION: str = version('beetstreamnext')
except PackageNotFoundError:
    SERVER_VERSION: str = '0.0.0+unknown'

USER_AGENT: str = f'{SERVER_NAME}/{SERVER_VERSION} ( {REPO_URL} )'


## Paths and deps

WIKI_API: bool = is_installed('wikipedia-api')
RADIO_BROWSER: bool = is_installed('radios')
FEEDPARSER: bool = is_installed('feedparser')
PODCASTINDEX: bool = is_installed('python-podcastindex')
SOCO: bool = is_installed('soco')
PYCHROMECAST: bool = is_installed('pychromecast')
APPRISE: bool = is_installed('apprise')

PROJECT_ROOT: Path = Path(os.path.abspath(__file__)).parent
CACHE_LOCATION: Path = cache_location()    # safe to lose (regenerable/disposable)
DATA_LOCATION: Path = data_location()      # should persist across restarts

DB_FILE_NAME: str = 'beetstreamnext.db'
DEFAULT_CONFIG_PATH: Path = config_location() / 'beetstreamnext.yaml'     # standalone mode only

CACHE_DATA_DIR: Path = CACHE_LOCATION / 'data'
CACHE_DATA_DIR.mkdir(parents=True, exist_ok=True)

CACHE_TMP_DIR: Path = CACHE_LOCATION / 'tmp'
CACHE_TMP_DIR.mkdir(parents=True, exist_ok=True)

HLS_CACHE_DIR: Path = CACHE_TMP_DIR / 'hls'
HLS_CACHE_DIR.mkdir(parents=True, exist_ok=True)

ZIP_CACHE_DIR: Path = CACHE_TMP_DIR / 'zips'
ZIP_CACHE_DIR.mkdir(parents=True, exist_ok=True)

TRANSCODE_TMP_DIR: Path = CACHE_TMP_DIR / 'transcode_tmp'
TRANSCODE_TMP_DIR.mkdir(parents=True, exist_ok=True)

JUKEBOX_SOCK_DIR: Path = CACHE_TMP_DIR / 'jukebox'
JUKEBOX_SOCK_DIR.mkdir(parents=True, exist_ok=True)

BEETS_IMPORT_LOG_PATH: Path = CACHE_LOCATION / 'last_import.log'
BEETS_IMPORT_RESULTS_PATH: Path = CACHE_LOCATION / 'last_import_results.jsonl'


## Text constants

BEETS_MULTI_DELIM: str = '\\\u2400'  # what's used in beets' db to separate multiple artists, multiple genres etc
GENRES_DELIM: re.Pattern = re.compile('|'.join(re.escape(d) for d in [';', ',', '/', '|', '\u2400', '\\', '\x00']))

ASCII_TRANSLATE_TABLE: dict[int, str] = {
    ord('\u2010'): '-', ord('\u2011'): '-', ord('\u2012'): '-',
    ord('\u2013'): '-', ord('\u2014'): '-', ord('\u2015'): '-',
    ord('\u2212'): '-', ord('\u2018'): "'", ord('\u2019'): "'",
    ord('\u201a'): "'", ord('\u201b'): "'", ord('\u201c'): '"',
    ord('\u201d'): '"', ord('\u201e'): '"', ord('\u201f'): '"',
    ord('\u00a0'): ' ', ord('\u2000'): ' ', ord('\u2001'): ' ',
    ord('\u2002'): ' ', ord('\u2003'): ' ', ord('\u2004'): ' ',
    ord('\u2005'): ' ', ord('\u2006'): ' ', ord('\u2007'): ' ',
    ord('\u2008'): ' ', ord('\u2009'): ' ', ord('\u200a'): ' ',
    ord('\u202f'): ' ', ord('\u2026'): '...',
}

ALPHANUM_CHARS: re.Pattern = re.compile(r'^[a-zA-Z0-9_]+$')

MBID_VALIDATOR = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')

# Flexible fields where non-MusicBrainz source plugins keep their IDs
SOURCE_TRACK_ID_FIELDS = ('spotify_track_id', 'deezer_track_id', 'tidal_track_id')
SOURCE_ALBUM_ID_FIELDS = ('spotify_album_id', 'deezer_album_id', 'tidal_album_id', 'beatport_album_id')

ALBUM_SOURCE_URLS = {
    'MusicBrainz': 'https://musicbrainz.org/release/{}',
    'Deezer': 'https://www.deezer.com/album/{}',
    'Spotify': 'https://open.spotify.com/album/{}',
    'Tidal': 'https://tidal.com/browse/album/{}',
    'Discogs': 'https://www.discogs.com/release/{}',
    'Beatport': 'https://www.beatport.com/release/-/{}',
}

GENRE_MAP = {
    "rnb": "R&B",
    "r'n'b": "R&B",
    "r & b": "R&B",
    "r and b": "R&B",
    "rhythm and blues": "R&B",
    "rhythm & blues": "R&B",
    "pbr&b": "Alternative R&B",
    "pbrnb": "Alternative R&B",
    "pb r&b": "Alternative R&B",
    "pb rnb": "Alternative R&B",
    "pb-r&b": "Alternative R&B",
    "dnb": "Drum and Bass",
    "d&b": "Drum and Bass",
    "drum & bass": "Drum and Bass",
    "drum 'n' bass": "Drum and Bass",
    "drum n bass": "Drum and Bass",
    "hip hop": "Hip Hop",
    "hip-hop": "Hip Hop",
    "hiphop": "Hip Hop",
    "lofi": "Lo-Fi",
    "lo fi": "Lo-Fi",
    "lo-fi": "Lo-Fi",
    "synthpop": "Synthpop",
    "synth-pop": "Synthpop",
    "synth pop": "Synthpop",
    "kpop": "K-Pop",
    "k pop": "K-Pop",
    "k-pop": "K-Pop",
    "jpop": "J-Pop",
    "j pop": "J-Pop",
    "j-pop": "J-Pop",
    "post rock": "Post-Rock",
    "post-rock": "Post-Rock",
    "post punk": "Post-Punk",
    "post-punk": "Post-Punk",
}

GENRE_RE_TOKENS = {
    r"\bProg\b": "Progressive",
    r"\bAlt\b": "Alternative",
    r"\bUk\b": "UK",
    r"\bUs\b": "US",
    r"\bEdm\b": "EDM",
    r"\bIdm\b": "IDM",
    r"\bOst\b": "OST",
    r"\bRock\s*&\s*Roll\b": "Rock and Roll",
    r"\bRock\s*['’]?[Nn]['’]?\s*Roll\b": "Rock and Roll",
    r"\bRock\s*&\b": "Rock and",
}

GENRES_REGEX = re.compile(
    "|".join(f"(?P<t{i}>{pattern})" for i, pattern in enumerate(GENRE_RE_TOKENS.keys())),
    flags=re.IGNORECASE
)

GENRE_TOKEN_MAP = {f"t{i}": repl for i, repl in enumerate(GENRE_RE_TOKENS.values())}

DOT_TRANS = str.maketrans({'.': ' '})

COLLAPSE_SPACES = re.compile(r'\s+')

DECADE_APOSTROPHE = re.compile(r"(\d)'([A-Za-z])\b")

AUDIO_EXTENSIONS = frozenset(f'.{ext}' for ext in mediafile.TYPES)


## Security

FFMPEG_INPUT_ARGS: tuple = (
    # Protocols are restricted to plain files
    '-protocol_whitelist', 'file,pipe',

    # Only demuxers of audio containers are allowed (one alias is enough: 'mov' also covers mp4/m4a)
    '-format_whitelist', 'mp3,flac,ogg,mov,aac,ape,wv,mpc,mpc8,asf,aiff,wav,w64,rf64,dsf,matroska,webm,tta,caf,ac3,eac3,dts',
)

USERNAME_MIN_LEN = 2
USERNAME_MAX_LEN = 64

LOOPBACK_IPS: frozenset[str] = frozenset({'127.0.0.1', 'localhost', '::1'})

UNIX_SOCKET_PREFIX: str = 'unix:'
UNIX_SOCKET_PERMS: str = '660'

RATE_LIMIT_MAX_FAILURES: int = 5
RATE_LIMIT_BLOCK_WINDOW: int = 300

# Second limiter keyed on IP alone (for repeat offenders
# spraying multiple usernames from the same address)
RATE_LIMIT_IP_MAX_FAILURES: int = 20
RATE_LIMIT_IP_BLOCK_WINDOW: int = 3600

TOTP_DIGITS: int = 6
TOTP_PERIOD: int = 30           # Seconds per time step (RFC 6238)
TOTP_DRIFT_STEPS: int = 1       # Accept codes even this many periods outside of current
TOTP_RECOVERY_CODES: int = 10
TOTP_LOGIN_TIMEOUT: int = 300   # seconds between password step and code step

MAX_APP_PASSWORDS = 20    # per user
MAX_UNLOCKED_SHARES = 10  # password-protected shares remembered per visitor session (keeps cookie small)


## Server defaults

DEFAULT_HOST: str = '0.0.0.0'  # nosec B104  # noqa: S104

DEFAULT_PORT: int = 8080

DB_BUSY_TIMEOUT_MS: int = 5000
DEFAULT_DB_TIMEOUT: float = DB_BUSY_TIMEOUT_MS / 1000   # beets' 'timeout' kept in sync with the busy_timeout PRAGMA in BSN's db

EVENT_BUS_INTERVAL: int = 15     # seconds (also how long a dead connection can hang around before cleanup)
IMPORTWATCH_POLL_TIME: int = 30  # seconds
INDEXWATCH_POLL_TIME: int = 5    # seconds
INDEXWATCH_SETTLE: int = 10      # seconds with no library writes before rebuilding the indexes


## Blueprints and scopes

class Scope(IntEnum):
    """What a listener serves."""
    PUBLIC = 0      # public routes only
    USERS = 1       # + Subsonic API, login, account pages
    ADMIN = 2       # + admin panel and control API

class BlueprintPolicy(NamedTuple):
    scope: Scope
    self_authenticated: bool = False
    restricted_by: str = ''     # bool setting: when off, the blueprint is served at the `users` scope too

    def effective_scope(self, get_setting: Callable[[str], Any]) -> Scope:
        if self.restricted_by and not get_setting(self.restricted_by):
            return min(self.scope, Scope.USERS)
        return self.scope

BLUEPRINTS = {
    'static': BlueprintPolicy(Scope.PUBLIC, self_authenticated=True),
    'public': BlueprintPolicy(Scope.PUBLIC, self_authenticated=True),
    'subsonic': BlueprintPolicy(Scope.USERS, self_authenticated=True),
    'auth': BlueprintPolicy(Scope.USERS, self_authenticated=True),
    'account': BlueprintPolicy(Scope.USERS),
    'admin': BlueprintPolicy(Scope.ADMIN),
    'control_api': BlueprintPolicy(Scope.ADMIN, restricted_by='restrict_control_api'),
}


## Maintenance timings

NOW_PLAYING_TIMEOUT_SEC: int = 300   # stale after 5 min
CLEANUP_INTERVAL_SEC: int = 86400    # clean once per day
MAX_CACHE_AGE_DAYS: int = 30
SESSION_KEY_ROTATION_DAYS: int = 30

WEB_SESSION_MAX_AGE_SEC: int = 24 * 3600     # Web UI login never lasts longer than that
WEB_SESSION_LASTSEEN_SEC: int = 60           # How often to check if a session is active

# Max age for leftover tmp/session files
TRANSCODE_MAX_AGE_SEC: int = 3600           # leaked transcode tempfiles (should be seconds/minutes old, not this)
HLS_MAX_AGE_SEC: int = 6 * 3600             # abandoned HLS session directories
ZIP_MAX_AGE_SEC: int = 86400                # album zip downloads
STREAM_TOKEN_TTL_SEC: int = 12 * 3600       # Tokenised stream URLs since last use
IMAGE_TOKEN_TTL_SEC: int = 24 * 3600        # Tokenised image URLs since last use
STREAM_TOKEN_MAX: int = 5000                # Most live tokens kept (oldest dropped first)
IMAGE_TOKEN_MAX: int = 20000
HLS_MAX_VARIANTS: int = 4                   # bitrate variants per HLS session
HLS_MAX_CONCURRENT: int = 2                 # HLS sessions being encoded at once
HLS_MAX_CACHE_BYTES: int = 2 * 1024 ** 3    # Total size of all HLS sessions on disk
ZIP_MAX_CONCURRENT: int = 2                 # album zips being built at once
TRANSCODE_MAX_CONCURRENT: int = 16          # max ffmpeg transcodes at once
TRANSCODE_MAX_PER_USER: int = 4
SHARE_STREAM_MAX_BITRATE: int = 192         # kbps cap for playback in public shares
PUBLIC_LISTENER_MAX_THREADS: int = 8        # dedicated worker pool so that public-only listeners can't starve the full one
COVER_EXTRACT_MAX_CONCURRENT: int = 8       # max ffmpeg cover art extractions at once
PODCAST_MAX_CONCURRENT_DOWNLOADS: int = 3   # episode downloads running at once
PART_MAX_AGE_SEC: int = 86400               # interrupted podcast '.part' downloads


## Images

MAX_DECODE_PIXELS: int = 64 * 1024 * 1024       # 64 megapixels decode cap (~8000x8000 px)
MAX_REMOTE_IMAGE_BYTES: int = 15 * 1024 * 1024
MAX_RADIO_HOMEPAGE_BYTES: int = 512 * 1024      # Only the start of the homepage is read to find the icon <link>
RAW_ART_MAX_BYTES: int = 2 * 1024 * 1024        # local images above 2 MB are re-encoded even with no 'size' param

MAX_AVATAR_DIM: int = 512
MAX_AVATAR_BYTES: int = 1 * 1024 * 1024      # 1 MB

MAX_PODCAST_IMAGE_DIM: int = 1024


## Podcasts

MAX_PODCAST_FEED_BYTES: int = 30 * 1024 * 1024   # 30 MB cap on a fetched podcast rss feed body
MAX_OPML_BYTES: int = 2 * 1024 * 1024            # 2 MB cap on an uploaded OPML subscriptions export
MAX_OPML_FEEDS: int = 500                        # most feeds in one OPML import
MAX_REQUEST_BYTES: int = 4 * 1024 * 1024         # Request body above this are denied
MAX_PAGE_SIZE: int = 1000                        # most items one API call returns
MAX_REST_IDS: int = 500                          # most ids one API call can carry (scrobble, star, share, playlist...)


## Scrobbling

SCROBBLE_MIN_TRACK_SEC: int = 30                 # Tracks shorter than this are not scrobbled
SCROBBLE_MAX_AGE_SEC: int = 14 * 86400           # Last.fm refuses listens older than that, queued ones are dropped
SCROBBLE_BATCH_SIZE: int = 100                   # Max listens sent to a service in one request
SCROBBLE_HTTP_TIMEOUT_SEC: int = 15
SCROBBLE_RETRY_INTERVAL_SEC: int = 60            # How often queued listens that failed are retried
HISTORY_DUPLICATE_WINDOW_SEC: int = 30           # Imported listens whithin this of a known play are duplicates

PLAYLIST_SYNC_INTERVAL_SEC: int = 5              # Time between 2 scans of beets playlist dirs
PLAYLIST_EXPORT_DELAY_SEC: int = 1               # Debounce time for auto m3u export


## Other stuff

CHAT_MAX_CHARS: int = 1000
CHAT_RATE_MAX: int = 10                     # messages one user can post per CHAT_RATE_WINDOW_SEC
CHAT_RATE_WINDOW_SEC: int = 60
CHAT_RETENTION_SEC: int = 30 * 86400        # Messages deleted after 30 days
CHAT_MAX_STORED: int = 2000                 # Most messages kept

MAX_ITEM_ID_CHAR: int = 256                 # longest id string stored from a client
MAX_CLIENT_NAME_CHAR: int = 64              # longest client name (`c`) stored from a client
PLAYBACK_STATES = ('starting', 'playing', 'paused', 'stopped')

HTTP_ERROR_LABELS = {
    400: 'bad request',
    401: 'login required',
    403: 'forbidden',
    404: 'not found',
    405: 'not allowed',
    406: 'not acceptable',
    410: 'permanently removed',
    429: 'rate limited',
    451: 'unavailable (legal)',
    500: 'server error',
    502: 'bad gateway',
    503: 'unavailable',
    504: 'gateway timeout',
}


## Allowed image formats

IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.tiff', '.tif', '.webp', '.bmp'}


## Allowed bitrates and sizes

ALLOWED_BITRATES = frozenset({0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320})
DEEZER_IMAGE_SIZES = [56, 120, 250, 500, 1000]
ALLOWED_THUMBNAIL_SIZES = DEEZER_IMAGE_SIZES + [1200]

BITRATE_CHOICES_STR = [(0, 'No limit')] + [(b, f'{b} kbps') for b in sorted(ALLOWED_BITRATES) if b > 0]