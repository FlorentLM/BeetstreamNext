from __future__ import annotations

import os
from pathlib import Path
import flask

from .. import admin_bp, admin_required

from beetsplug.beetstreamnext.core.library.beets.interaction import (
    ALBUM_COMMANDS, IS_WINDOWS, album_files, htmlify_log, import_session, is_import_safe, read_config
)
from beetsplug.beetstreamnext.core.library import import_history
from beetsplug.beetstreamnext.core.library.beets.import_results import album_label
from beetsplug.beetstreamnext.utils.system import is_writable
from beetsplug.beetstreamnext.core.library.import_paths import list_pinned_paths, add_pinned_path, remove_pinned_path, set_pinned_incremental, set_pinned_watch


@admin_bp.route('/beets/import-log', methods=['GET'])
@admin_required
def route_beets_import_log() -> flask.Response:
    return flask.jsonify({'lines': htmlify_log()})


@admin_bp.route('/beets/config', methods=['GET'])
@admin_required
def route_read_beets_config() -> str:
    return flask.render_template('partials/beets_config.html', beets_config=read_config())


@admin_bp.route('/beets/import/start', methods=['POST'])
@admin_required
def route_beets_import_start() -> flask.Response:
    path = (flask.request.form.get('path') or '').strip()
    ok, message = import_session.start(path, timid=flask.request.form.get('timid') == '1')
    status = import_session.status()
    return flask.jsonify({'ok': ok, 'message': message, **status})


@admin_bp.route('/beets/import/status', methods=['GET'])
@admin_required
def route_beets_import_status() -> flask.Response:
    return flask.jsonify(import_session.status())


@admin_bp.route('/beets/import/stop', methods=['POST'])
@admin_required
def route_beets_import_stop() -> flask.Response:
    ok, message = import_session.stop()
    return flask.jsonify({'ok': ok, 'message': message, **import_session.status()})


@admin_bp.route('/beets/import/input', methods=['POST'])
@admin_required
def route_beets_import_input() -> flask.Response:
    text = flask.request.form.get('text', '')
    ok, message = import_session.send_input(text)
    return flask.jsonify({'ok': ok, 'message': message, **import_session.status()})


@admin_bp.route('/beets/library/retag', methods=['POST'])
@admin_required
def route_library_retag() -> flask.Response:
    """
    Retag an album against an ID
    (asks in the import console when it's a weak match)
    """
    ok, message = import_session.start(
        album_id=flask.request.form.get('album_id', type=int) or 0,
        search_id=(flask.request.form.get('search_id') or '').strip(),
    )
    return flask.jsonify({'ok': ok, 'message': message, **import_session.status()})


@admin_bp.route('/beets/library/run', methods=['POST'])
@admin_required
def route_library_run() -> flask.Response:
    """Run command on a library album."""

    command = flask.request.form.get('command', '')
    if command not in ALBUM_COMMANDS:
        return flask.jsonify({'ok': False, 'message': 'Unknown command.', **import_session.status()})

    ok, message = import_session.run_on_album(command, flask.request.form.get('album_id', type=int) or 0)
    return flask.jsonify({'ok': ok, 'message': message, **import_session.status()})


@admin_bp.route('/beets/browse', methods=['GET'])
@admin_required
def route_beets_import_browse() -> str:

    raw = (flask.request.args.get('path') or '').strip()

    if not raw:
        return flask.render_template('partials/path_suggestions.html', entries=[])

    typed = Path(raw).expanduser()
    if raw.endswith(os.sep) and typed.is_dir():
        base, prefix = typed, ''
    else:
        base, prefix = typed.parent, typed.name

    try:
        entries = sorted(
            e for e in base.iterdir()
            if e.is_dir() and not e.name.startswith('.') and e.name.lower().startswith(prefix.lower())
        )[:20]
    except OSError:
        entries = []

    return flask.render_template('partials/path_suggestions.html', entries=entries)



def _pinned_paths_partial(message: str = '', ok: bool = True) -> str:
    return flask.render_template(
        'partials/pinned_paths.html', pinned=list_pinned_paths(), message=message, ok=ok, running=import_session.is_running()
    )


@admin_bp.route('/beets/pinned', methods=['GET'])
@admin_required
def route_pinned_paths() -> str:
    return _pinned_paths_partial()


@admin_bp.route('/beets/pinned/add', methods=['POST'])
@admin_required
def route_pinned_paths_add() -> str:
    path = (flask.request.form.get('path') or '').strip()
    ok, message = add_pinned_path(path, incremental=flask.request.form.get('incremental') == '1')
    return _pinned_paths_partial(message, ok)


@admin_bp.route('/beets/pinned/<int:path_id>/remove', methods=['POST'])
@admin_required
def route_pinned_paths_remove(path_id: int) -> str:
    remove_pinned_path(path_id)
    return _pinned_paths_partial()


@admin_bp.route('/beets/pinned/<int:path_id>/incremental', methods=['POST'])
@admin_required
def route_pinned_paths_incremental(path_id: int) -> str:
    set_pinned_incremental(path_id, flask.request.form.get('incremental') == '1')
    return _pinned_paths_partial()


@admin_bp.route('/beets/pinned/<int:path_id>/watch', methods=['POST'])
@admin_required
def route_pinned_paths_watch(path_id: int) -> str:
    set_pinned_watch(path_id, flask.request.form.get('watch') == '1')
    return _pinned_paths_partial()


@admin_bp.route('/beets/pinned/scan', methods=['POST'])
@admin_required
def route_pinned_paths_scan() -> str:
    ok, message = import_session.start_pinned(list_pinned_paths())
    return _pinned_paths_partial(message, ok)


def _history_partial(message: str = '', ok: bool = True) -> str:
    rows = import_history.group_rows(import_history.list_history())
    return flask.render_template(
        'partials/import_history.html',
        rows=rows, extra_groups=import_history.visible_groups(rows),
        message=message, ok=ok, running=import_session.is_running(),
    )


@admin_bp.route('/beets/history', methods=['GET'])
@admin_required
def route_import_history() -> str:
    return _history_partial()


@admin_bp.route('/beets/history/<int:entry_id>/reimport', methods=['POST'])
@admin_required
def route_import_history_reimport(entry_id: int) -> str:
    """Interactive, non-incremental import of one album folder (or its parent, for multi-disc sets)."""

    entry = import_history.get_entry(entry_id)
    if entry is None:
        return _history_partial('That entry no longer exists.', False)

    if entry['outcome'] == 'imported':

        if entry['album_id'] is None:
            return _history_partial('This import predates reimporting.', False)

        ok, message = import_session.start(album_id=entry['album_id'])
        return _history_partial('' if ok else message, ok)

    path = entry['path']
    if flask.request.values.get('parent') == '1':
        path = import_history.reimport_parent(entry)
        if path is None:
            return _history_partial('There is no parent folder to import.', False)

    ok, message = import_session.start(path)

    return _history_partial('' if ok else message, ok)


def _removal_form(files: list[bytes], error: str, **context) -> str:
    """
    Modal for removing an album from the library
    (with what deleting its files would do)
    """

    only_copies = 0
    deletable = True
    for path in files:
        if not is_writable(os.path.dirname(path)) or (IS_WINDOWS and not is_writable(path)):
            deletable = False

        # A symlink or other hard links keep the data
        try:
            if not os.path.islink(path) and os.stat(path).st_nlink == 1:
                only_copies += 1
        except OSError:
            pass

    return flask.render_template(
        'partials/remove_album_form.html',
        error=error, files=len(files), only_copies=only_copies, deletable=deletable, **context,
    )


@admin_bp.route('/beets/history/<int:entry_id>/revert', methods=['GET', 'POST'])
@admin_required
def route_import_history_revert(entry_id: int) -> str:
    """
    GET: revert modal with what deleting the files would do
    POST: do the removal
    """
    entry = import_history.get_entry(entry_id)
    revertable = entry is not None and entry['outcome'] == 'imported' and entry['album_id'] is not None
    folder = entry['dest_path'] or entry['path'] if revertable else None

    if flask.request.method == 'POST':
        if not revertable:
            return _history_partial('That import cannot be reverted.', False)

        removed, message = import_session.remove_album(entry['album_id'], folder, delete_files=flask.request.form.get('delete_files') == '1')
        if removed:
            import_history.mark_reverted(entry_id)

        return _history_partial(message, not message)

    title = 'Revert import'
    if not revertable:
        return flask.render_template('partials/remove_album_form.html', title=title, error='That import cannot be reverted.')

    files, error = album_files(entry['album_id'], folder)
    return _removal_form(
        files, error, title=title, submit='Revert', label=album_label(entry), entry=entry,
        action=flask.url_for('admin.route_import_history_revert', entry_id=entry_id), target='#importHistory',
        safe=is_import_safe() if entry['dest_path'] is None else True,
    )


@admin_bp.route('/beets/library/remove', methods=['GET', 'POST'])
@admin_required
def route_library_remove() -> flask.Response | str:
    """
    GET: modal removing a library album, with what deleting its files would do
    POST: do the removal (the library table reloads)
    """
    title = 'Remove from library'
    album_id = flask.request.values.get('album_id', type=int) or 0
    album = flask.current_app.config['lib'].get_album(album_id)
    items = list(album.items()) if album else []
    if not items:
        return flask.render_template('partials/remove_album_form.html', title=title, error='That album is no longer in the library.')

    # tracks folder (above the discs for multi-disc albums)
    folder = os.path.commonpath([os.path.dirname(os.fsdecode(item.path)) for item in items])

    if flask.request.method == 'POST':
        removed, message = import_session.remove_album(album_id, folder, delete_files=flask.request.form.get('delete_files') == '1')
        if not removed or message:
            return flask.render_template('partials/remove_album_form.html', title=title, error=message)

        response = flask.make_response('')
        response.headers['HX-Trigger'] = 'library-changed'
        return response

    files, error = album_files(album_id, folder)
    return _removal_form(
        files, error, title=title, submit='Remove', label=f'{album.albumartist} - {album.album}',
        action=flask.url_for('admin.route_library_remove'), target='#albumModalBody', album_id=album_id, safe=True,
    )


@admin_bp.route('/beets/history/<int:entry_id>/remove', methods=['POST'])
@admin_required
def route_import_history_remove(entry_id: int) -> str:
    import_history.delete_entry(entry_id)
    return _history_partial()


@admin_bp.route('/beets/history/clear', methods=['POST'])
@admin_required
def route_import_history_clear() -> str:
    import_history.clear_history()
    return _history_partial()
