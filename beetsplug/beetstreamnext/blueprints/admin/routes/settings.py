from __future__ import annotations

from typing import Any
import flask

from .. import admin_bp, admin_required, back_to

from beetsplug.beetstreamnext.blueprints.admin.routes.security import IP_LIST_META
from beetsplug.beetstreamnext.application import with_app_context
from beetsplug.beetstreamnext.core.library.health import get_server_info
from beetsplug.beetstreamnext.core.library.browse import LibraryView
from beetsplug.beetstreamnext.utils.text import format_bytes
from beetsplug.beetstreamnext.core.runtime.logging import bsn_logger, mem_log
from beetsplug.beetstreamnext.core.library.maintenance import cache_breakdown
from beetsplug.beetstreamnext.core.library.beets.interaction import BEETS_COMMANDS, ALBUM_COMMANDS, config_plugins, read_config, is_import_safe
from beetsplug.beetstreamnext.core.accounts.users_crud import list_users
from beetsplug.beetstreamnext.core.services.radio import list_radios
from beetsplug.beetstreamnext.core.services.external.lastfm import lastfm_service
from beetsplug.beetstreamnext.core.services.external import audiomuse
from beetsplug.beetstreamnext.core.services.external.podcastindex import test_podcastindex_connection
from beetsplug.beetstreamnext.utils.system import is_writable
from beetsplug.beetstreamnext.constants import ALBUM_SOURCE_URLS, APPRISE, RADIO_BROWSER
from beetsplug.beetstreamnext.core.config.settings_schema import SETTINGS_SCHEMA, SETTINGS_CATEGORIES
from beetsplug.beetstreamnext.core.accounts.user_schema import PUBLIC_USER_FIELDS
from beetsplug.beetstreamnext.blueprints.forms import UserForm, RadioStationForm, AppPasswordForm
from beetsplug.beetstreamnext.blueprints.views import radio_endpoints
from beetsplug.beetstreamnext.core.services.external import radio_paradise
from beetsplug.beetstreamnext.core.config.store import settings_store


_CAN_MULTISELECT = {'external_playlists_editors'}

_COMMA_LISTS = {'public_hosts', 'admin_hosts', 'local_services'}      # List settings edited as comma-separated text

# Settings rendered together in a single row: {primary key: secondary key}
_PAIRED_WITH = {
    'audiomuse_url': 'audiomuse_api_token',
    'podcastindex_api_key': 'podcastindex_api_secret',
}

##
# Beets library specific splitting / regex
# TODO: Maybe the library-related stuff need to move outside of route_settings()


_UUID = r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
_MUSICBRAINZ = {
    'mb_trackid': 'recording',
    'mb_releasetrackid': 'track',
    'mb_albumid': 'release',
    'mb_releasegroupid': 'release-group',
    'mb_artistid': 'artist',
    'mb_artistids': 'artist',
    'mb_albumartistid': 'artist',
    'mb_albumartistids': 'artist',
    'lyricists_ids': 'artist',
    'composers_ids': 'artist',
    'mb_workid': 'work',
}
# Spotify/Deezer/Tidal plugins have IDs in flexible attributes, Discogs in normal cols
_NUMERIC_ID = r'\d+'
_SPOTIFY_ID = r'[0-9A-Za-z]{22}'
_ISRC = {
    'pattern': r'[A-Z]{2}[A-Z0-9]{3}\d{7}',
    'url': 'https://isrcsearch.ifpi.org/?tab=%22code%22&isrcCode=%22{}%22'
}
_LIBRARY_LINKS = {
    **{name: {'pattern': _UUID, 'url': f'https://musicbrainz.org/{kind}/{{}}'} for name, kind in _MUSICBRAINZ.items()},
    'attr.deezer_album_id': {'pattern': _NUMERIC_ID, 'url': ALBUM_SOURCE_URLS['Deezer']},
    'attr.deezer_track_id': {'pattern': _NUMERIC_ID, 'url': 'https://www.deezer.com/track/{}'},
    'attr.spotify_album_id': {'pattern': _SPOTIFY_ID, 'url': ALBUM_SOURCE_URLS['Spotify']},
    'attr.spotify_track_id': {'pattern': _SPOTIFY_ID, 'url': 'https://open.spotify.com/track/{}'},
    'attr.tidal_album_id': {'pattern': _NUMERIC_ID, 'url': ALBUM_SOURCE_URLS['Tidal']},
    'attr.tidal_track_id': {'pattern': _NUMERIC_ID, 'url': 'https://tidal.com/browse/track/{}'},
    'attr.beatport_album_id': {'pattern': _NUMERIC_ID, 'url': ALBUM_SOURCE_URLS['Beatport']},
    'discogs_albumid': {'pattern': _NUMERIC_ID, 'url': ALBUM_SOURCE_URLS['Discogs']},
    'discogs_artistid': {'pattern': _NUMERIC_ID, 'url': 'https://www.discogs.com/artist/{}'},
    'discogs_labelid': {'pattern': _NUMERIC_ID, 'url': 'https://www.discogs.com/label/{}'},
    'isrc': _ISRC,
    'isrcs': _ISRC,
    'barcode': {'pattern': r'\d{8,14}', 'url': 'https://www.barcodelookup.com/{}'},
    'catalognum': {'pattern': r'\S(?:.*\S)?', 'url': 'https://www.discogs.com/search?catno={}'},
    'asin': {'pattern': r'[0-9A-Z]{10}', 'url': 'https://www.amazon.com/dp/{}'},
}


##
# Settings-updating routes

@admin_bp.route('/settings/<category>', methods=['POST'])
@admin_required
def route_update_settings(category: str) -> flask.Response:

    if category not in SETTINGS_CATEGORIES:
        flask.abort(404)

    submitted = flask.request.form
    errors: list[str] = []
    updated: list[str] = []
    restart_needed = False

    for key, spec in SETTINGS_SCHEMA.items():
        if spec.get('category') != category:
            continue
        if not spec.get('web_editable', True):
            continue   # Not settable from the panel
        if spec['type'] == 'list[str]' and key not in _CAN_MULTISELECT | _COMMA_LISTS:
            continue   # Handled by dedicated endpoints
        if settings_store.locked(key):
            continue   # set explicitly (via CLI/env/config) so not editable here
        if key == 'allow_disk_writes' and is_import_safe():
            continue   # beets config already never writes/copies/moves files, so this is a no-op

        if spec['type'] == 'bool':
            value: Any = key in submitted
        elif key in _CAN_MULTISELECT:
            value = submitted.getlist(key)
        elif key in submitted:
            value = submitted[key]
            if spec.get('sensitive') and value == '':
                continue   # leave unchanged
        else:
            continue

        if not settings_store.would_change(key, value):
            continue   # field unchanged

        try:
            settings_store.set(key, value)
            updated.append(key)
            if spec.get('requires_restart'):
                restart_needed = True
        except (ValueError, TypeError) as e:
            errors.append(f"{key}: {e}")
            bsn_logger.warning(f"Invalid value submitted for '{key}': {e}")
        except PermissionError as e:
            errors.append(str(e))
        except Exception as e:
            # .set() re-raises applicable failures after persisting
            errors.append(f'{key}: saved, but failed to apply: {e}')
            bsn_logger.error(f"Live-apply failed for '{key}': {e}")

    for err in errors:
        flask.flash(err, 'error')

    if updated and not errors:
        plur = 's' if len(updated) > 1 else ''
        msg = f'Updated {len(updated)} setting{plur}.'
        if restart_needed:
            msg += ' Some changes require a server restart to take effect.'
        flask.flash(msg, 'info' if restart_needed else 'success')
    elif not updated and not errors:
        flask.flash('No changes.', 'info')

    return back_to(category)


##
# Reset a setting to its default (deletes the stored db row)

@admin_bp.route('/settings/<category>/clear/<key>', methods=['POST'])
@admin_required
def route_clear_setting(category: str, key: str) -> str:
    if category not in SETTINGS_CATEGORIES:
        flask.abort(404)
    spec = SETTINGS_SCHEMA.get(key)
    if not spec or spec.get('category') != category or not spec.get('web_editable', True):
        flask.abort(404)

    try:
        settings_store.reset(key)
        message, ok = f"'{key}' reset.", True
    except PermissionError as e:
        message, ok = str(e), False


    row_key = next((primary for primary, secondary in _PAIRED_WITH.items() if secondary == key), key)

    settings, setting_pills = _settings_ui(category)
    return flask.render_template(
        'partials/setting_row.html',
        category=category,
        key=row_key,
        settings=settings[category],
        paired_with=_PAIRED_WITH,
        users=list_users(fields=['username']),
        host_suggestions=flask.current_app.config.get('HOST_LIST', []),
        setting_pills=setting_pills,
        message=message,
        ok=ok,
    )


##
# Library integrations: test connection

def test_result(result_id: str, ok: bool, message: str) -> str:
    return flask.render_template('partials/test_result.html', result_id=result_id, ok=ok, message=message)


@admin_bp.route('/settings/test/lastfm', methods=['GET'])
@admin_required
def route_test_lastfm() -> flask.Response:
    ok, message = lastfm_service.test_connection()
    return test_result('test-result-lastfm', ok, message)


@admin_bp.route('/settings/test/audiomuse', methods=['GET'])
@admin_required
def route_test_audiomuse() -> flask.Response:
    ok, message = audiomuse.test_connection()
    return test_result('test-result-audiomuse', ok, message)


@admin_bp.route('/settings/test/podcastindex', methods=['GET'])
@admin_required
def route_test_podcastindex() -> flask.Response:
    ok, message = test_podcastindex_connection()
    return test_result('test-result-podcastindex', ok, message)


def _settings_ui(only: str | None = None) -> tuple[dict[str, dict[str, dict]], dict[str, tuple[str, str]]]:
    """
    Settings for rendering in the UI with the contextual pills.
    """
    categories = [only] if only else SETTINGS_CATEGORIES
    settings_by_category = {cat: settings_store.get_for_ui(cat) for cat in categories}
    # Small contextual pills next to a setting
    setting_pills: dict[str, tuple[str, str]] = {}

    music_root = flask.current_app.config.get('music_root')
    music_ro = bool(music_root) and not is_writable(music_root)

    library_db_path = flask.current_app.config.get('BEETS_DB_PATH')
    library_ro = bool(library_db_path) and not is_writable(library_db_path)

    if music_ro:
        setting_pills['save_album_art'] = ('music folder is read-only', 'danger')

    if library_ro:
        for key in ('save_lyrics', 'save_album_version', 'ratings_writeback_user'):
            setting_pills[key] = ('beets library is read-only', 'danger')

    if is_import_safe():
        setting_pills['allow_disk_writes'] = ('beets imports are safe', 'success')

        if 'allow_disk_writes' in settings_by_category.get('library', {}):
            settings_by_category['library']['allow_disk_writes']['locked'] = True
            settings_by_category['library']['allow_disk_writes']['lock_reason'] = (
                "This setting has no effect, Beets already avoids modifying files."
            )
    elif music_ro and library_ro:
        setting_pills['allow_disk_writes'] = ('music folder & library are read-only', 'danger')
    elif music_ro:
        setting_pills['allow_disk_writes'] = ('music folder is read-only', 'danger')
    elif library_ro:
        setting_pills['allow_disk_writes'] = ('beets library is read-only', 'danger')

    return settings_by_category, setting_pills


@admin_bp.route('/')
@admin_required
@with_app_context
def route_settings() -> flask.Response:
    settings_by_category, setting_pills = _settings_ui()
    host_suggestions = flask.current_app.config.get('HOST_LIST', [])

    cache_bytes = cache_breakdown(
        flask.current_app.config['THUMBNAIL_CACHE_PATH'],
        flask.current_app.config['HTTP_CACHE_PATH']
    )
    cache_sizes = {label: format_bytes(n) for label, n in cache_bytes.items() if n > 0}
    cache_size = format_bytes(sum(cache_bytes.values()))

    users = list_users(fields=list(PUBLIC_USER_FIELDS) + ['avatarLastChanged'])

    library = LibraryView()

    default_cols = ('title', 'artist', 'album', 'year', 'format', 'bitrate', 'length', 'path')

    library_types = library.columns
    library_columns = [
        {
            'title': name,
            'field': name,
            'visible': name in default_cols,
            'default': name in default_cols,
            'populated': name in library.non_empty,
            'filter': True,
            'maxInitialWidth': 320,
            **({'link': _LIBRARY_LINKS[name.removeprefix('albums.')]} if name.removeprefix('albums.') in _LIBRARY_LINKS else {}),
            **({'type': 'track', 'width': 260, 'formatterParams': {'art': flask.url_for('admin.route_art', album_id=0)}} if name == 'title'
               else {'type': 'length'} if name == 'length'
               else {'type': 'number'} if library_types[name] in ('INTEGER', 'REAL')
               else {})
        }
        for name in (*default_cols, *(n for n in library_types if n not in default_cols))
    ]

    # Only commands allowed by beets config
    plugins = config_plugins() or []

    album_commands = []
    for name in ALBUM_COMMANDS:
        command = BEETS_COMMANDS[name]
        if not command.requires or command.requires in plugins:
            album_commands.append({'name': name, 'label': command.label, 'icon': command.icon})

    resp = flask.make_response(
        flask.render_template(
            'settings.html',
            users=users,
            library_columns=library_columns,
            album_commands=album_commands,
            cache_size=cache_size,
            cache_sizes=cache_sizes,
            radios=list_radios(flask.session['username']),
            radio_ep=radio_endpoints('admin'),
            radio_paradise_qualities=radio_paradise.get_qualities(),
            radio_paradise_channels=radio_paradise.get_channels(),
            IP_LIST_META=IP_LIST_META,
            radio_discovery_enabled=flask.current_app.config.get('enable_radio_discovery', False) and RADIO_BROWSER,
            podcast_discovery_enabled=flask.current_app.config['podcast_manager'].discovery_enabled,
            beets_schema_drift=flask.current_app.config.get('BEETS_SCHEMA_DRIFT', {}),
            beets_config=read_config(),
            create_form=UserForm(formdata=None),
            app_password_form=AppPasswordForm(formdata=None),
            radio_form=RadioStationForm(formdata=None),
            server_info=get_server_info(extended=True),
            current_username=flask.session.get('username'),
            apprise_available=APPRISE,
            settings_by_category=settings_by_category,
            paired_with=_PAIRED_WITH,
            setting_pills=setting_pills,
            host_suggestions=host_suggestions,
            log_lines=mem_log.recents,
        )
    )
    return resp