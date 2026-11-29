from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlparse
import beets
import beets.util
import confuse
import yaml

from beetsplug.beetstreamnext.application import app
from beetsplug.beetstreamnext.constants import (
    ALBUM_SOURCE_URLS, BEETS_IMPORT_LOG_PATH, BEETS_IMPORT_RESULTS_PATH, ALPHANUM_CHARS, DEFAULT_CONFIG_PATH, MBID_VALIDATOR
)
from beetsplug.beetstreamnext.core.storage.connection import dual_database
from beetsplug.beetstreamnext.utils.db import library_cache
from beetsplug.beetstreamnext.core.services.events import admin_events
from beetsplug.beetstreamnext.core.library.beets import import_results
from beetsplug.beetstreamnext.core.library import import_history
from beetsplug.beetstreamnext.core.library.import_paths import mark_pinned_triggered, validate_pinned_path
from beetsplug.beetstreamnext.core.runtime.logging import bsn_logger
from beetsplug.beetstreamnext.core.notifications import notify
from beetsplug.beetstreamnext.core.config.settings_schema import SETTINGS_SCHEMA
from beetsplug.beetstreamnext.core.config.store import settings_store
from beetsplug.beetstreamnext.core.library.beets.config_policy import (
    CODE_EXECUTION_PLUGINS, CODE_EXECUTION_KEYS, COMMAND_OPTIONS, DISK_WRITING_PLUGINS,
)
from beetsplug.beetstreamnext.utils.ansi import log_line
from beetsplug.beetstreamnext.utils.general import subprocess_env
from beetsplug.beetstreamnext.utils.text import format_elapsed
from beetsplug.beetstreamnext.utils.system import is_writable, read_log
from beetsplug.beetstreamnext_events import EVENTS_ENV_VAR, INTERACTIVE_ENV_VAR, RETRY_ENV_VAR

IS_WINDOWS = sys.platform == 'win32'

if IS_WINDOWS:
    from winpty import PtyProcess
else:
    import pty


# A release ID or URL as beets' --search-id takes it (never an option)
RELEASE_ID = re.compile(r'[A-Za-z0-9][\w.:/?=&%#+~-]{0,199}')


class BeetsCommand(NamedTuple):
    verb: str                           # Import console status ("Refreshing /music/...")
    noun: str                           # Notifications ("Refresh of /music/... is waiting for your input")
    args: tuple[str, ...] = ()          # Arguments to run the command on one album
    label: str = ''                     # Library table menu
    icon: str = ''
    loads: str | None = None            # Plugin loaded for the run
    requires: str | None = None         # Plugin that must be installed/enabled (otherwise menu doesn't offer it)


BEETS_COMMANDS = {
    'import': BeetsCommand('Importing', 'Import'),

    'mbsync': BeetsCommand('Refreshing', 'Refresh', ('id:{id}', 'album_id:{id}'),
                           'Refresh from source', 'cloud_download', loads='mbsync'),
    'update': BeetsCommand('Re-reading', 'Re-read', ('-a', 'id:{id}'),
                           'Re-read files', 'cached'),
    'lastgenre': BeetsCommand('Fetching genres for', 'Genre fetch', ('-f', '-a', 'id:{id}'),     # -f: replace existing genres
                              'Refresh genres', 'genres', requires='lastgenre'),
    'lyrics': BeetsCommand('Fetching lyrics for', 'Lyrics fetch', ('album_id:{id}',),    # missing lyrics only
                           'Fetch missing lyrics', 'lyrics', requires='lyrics'),
}

ALBUM_COMMANDS = tuple(name for name, command in BEETS_COMMANDS.items() if command.args)

IMPORT_PUSH_INTERVAL = 0.5     # max seconds between live import log updates
PROMPT_IDLE_SECONDS = 0.6

_NEEDS_INPUT_SNIPPETS = (
    '[A]pply', 'kip new', 'ter search', 'it, edit ',
    '# selection (default', 'ore candidates',
    'nter search, enter', 'This album is already in the library!',
)


def is_import_safe() -> bool:
    """
    Returns True if the resolved beets config has no disk-affecting side effects
    (no file modification, moving or copying)
    """
    try:
        if any(beets.config['import'][key].get(bool) for key in ('move', 'copy', 'write')):
            return False

        loaded = beets.config['plugins'].as_str_seq()

        for name, option in DISK_WRITING_PLUGINS.items():
            if name not in loaded:
                continue
            if option is None or beets.config[name][option].get(bool):
                return False

    except confuse.ConfigError:
        return False

    return True


def htmlify_log() -> list[str]:
    """Import log as HTML lines (escaped, ANSI converted)."""
    return [log_line(line) for line in read_log(BEETS_IMPORT_LOG_PATH, drop_python=True)]


class ImportSession:
    """
    Manages the `beet import` subprocess, the queue of pinned paths
    and the status pushes to admin sessions.
    """

    def __init__(self) -> None:

        self._lock = threading.RLock()
        self._push_lock = threading.Lock()

        self._last_push = 0.0
        self._push_timer: threading.Timer | None = None

        self._proc: Any | None = None         # subprocess.Popen or winpty.PtyProcess
        self._master_fd: int | None = None    # POSIX only, Windows pty process reads/writes itself

        self._state: str = 'idle'                # idle, running, needs_input, completed, failed
        self._current_path: str | None = None
        self._album_id: int | None = None        # album being reimported
        self._command: str = 'import'            # beets command running
        self._output_tail: str = ''              # recent output since the last prompt?
        self._output_seq: int = 0

        self._exit_code: int | None = None
        self._started_at: float | None = None
        self._finished_at: float | None = None

        self._queue: list[dict] = []             # pinned paths waiting to be scanned

    def status(self) -> dict:
        """Snapshot of current import state."""
        with self._lock:
            verb = BEETS_COMMANDS[self._command].verb
            return {'state': self._state, 'path': self._current_path, 'exit_code': self._exit_code, 'action': verb}

    def last_finished_at(self) -> float | None:
        with self._lock:
            return self._finished_at

    def is_running(self) -> bool:
        """Import session is running or waiting on input."""
        return self.status()['state'] in ('running', 'needs_input')

    def _push_status(self, throttle: float = 0.0) -> None:
        """
        Publish import status and recent log to connected admin sessions.
        """
        with self._push_lock:
            wait = self._last_push + throttle - time.monotonic()
            if throttle and wait > 0:
                if self._push_timer is None:
                    self._push_timer = threading.Timer(wait, self._push_status)
                    self._push_timer.daemon = True
                    self._push_timer.start()
                return

            self._last_push = time.monotonic()
            self._push_timer = None

        admin_events.publish('beets-import', {**self.status(), 'lines': htmlify_log()})

    def start(self,
            path: str | None = None,
            quiet: bool = False,
            incremental: bool = False,
            reset_log: bool = True,
            timid: bool = False,
            album_id: int | None = None,
            search_id: str | None = None
        ) -> tuple[bool, str]:
        """
        Start a `beet import` against `path`, or an interactive reimport of album `album_id`.
        (matched against release `search_id` if passed, ontherwise every match needs confirmation)
        """
        with self._lock:
            if self.is_running():
                return False, 'An import is already running.'

            if album_id is not None:
                album = app.config['lib'].get_album(album_id)

                if album is None:
                    return False, 'That album is no longer in the library.'
                if search_id is not None:

                    if not RELEASE_ID.fullmatch(search_id):
                        return False, 'Not a release ID or URL.'

                    # A UUID is MusicBrainz, a URL is checked by its domain
                    source = 'MusicBrainz' if MBID_VALIDATOR.match(search_id) else None

                    for name, url in ALBUM_SOURCE_URLS.items():
                        domain = '.'.join(urlparse(url).netloc.split('.')[-2:])     # www.deezer.com -> deezer.com

                        if domain in search_id.lower():
                            source = name

                    plugins = config_plugins()

                    if source and plugins is not None and source.lower() not in plugins:
                        return False, f"The {source} plugin isn't enabled in your beets config."

                path = os.fsdecode(album.item_dir())
                quiet = False
                timid = search_id is None      # a chosen release only asks if it's a weak match

            candidate = Path(path).expanduser() if path else None
            if not candidate or not candidate.is_dir():
                return False, f"'{path}' is not a directory."

            if not candidate.is_absolute():
                return False, 'Use an absolute path.'

            # Pins are validated when added, but the library root or a symlink may have changed since
            if quiet:
                error = validate_pinned_path(candidate)
                if error:
                    return False, error

            if not is_import_safe() and not settings_store.get('allow_disk_writes'):
                return False, ("Refusing to import: beets config is set to allow writing tags or copying/moving files. "
                                "Enable 'allow_disk_writes' in BeetstreamNext to allow this.")

            reporting = import_results.reset(BEETS_IMPORT_RESULTS_PATH) and config_plugins() is not None

            args = ['import']
            if quiet:
                args.append('-q')
            elif timid:
                args.append('-t')     # also confirm strong matches

            if album_id is not None:
                args += ['-L', f'id:{album_id}']     # beets never runs -L imports incrementally
                if search_id:
                    args += ['--search-id', search_id]
            else:
                if quiet and not incremental:
                    args.append('--noincremental')
                else:
                    # skipped folders too (no matter what `incremental_skip_later` says)
                    args += ['--incremental', '--noincremental-skip-later']
                args.append(str(candidate))

            env = {}
            if reporting:
                env[EVENTS_ENV_VAR] = str(BEETS_IMPORT_RESULTS_PATH)
            if not quiet:     # Manual imports: force no skip (companion plugin makes beets forget it)
                env[RETRY_ENV_VAR] = '1'
            if not quiet and (timid or album_id is not None):
                env[INTERACTIVE_ENV_VAR] = '1'

            command = _beet_command(args, [import_results.EVENTS_PLUGIN] if reporting else [])
            note = None if reset_log else f'Next pinned path: {candidate}'
            if not self._spawn(command, env, str(candidate), 'import', album_id, note):
                return False, 'Failed to start the import process.'

            notify('import_started', path=self._current_path)
            return True, 'Import started.'

    def run_on_album(self, name: str, album_id: int) -> tuple[bool, str]:
        """Run one of ALBUM_COMMANDS on a library album, in the import console."""

        spec = BEETS_COMMANDS[name]

        with self._lock:
            if self.is_running():
                return False, 'An import is already running.'

            album = app.config['lib'].get_album(album_id)
            if album is None:
                return False, 'That album is no longer in the library.'

            if not is_import_safe() and not settings_store.get('allow_disk_writes'):
                return False, ("Refusing to run: beets config is set to allow writing tags or moving files. "
                               "Enable 'allow_disk_writes' in BeetstreamNext to allow this.")

            plugins = config_plugins() or []
            if spec.requires and spec.requires not in plugins:
                return False, f"The {spec.requires} plugin isn't enabled in your beets config."

            if name == 'mbsync':
                source = album.get('data_source') or 'MusicBrainz'
                if source.lower() not in plugins:
                    return False, f"The {source} plugin isn't enabled in your beets config."

            args = [name, *(arg.format(id=album_id) for arg in spec.args)]
            command = _beet_command(args, [spec.loads] if spec.loads else [])

            if not self._spawn(command, {}, os.fsdecode(album.item_dir()), name, album_id):
                return False, f'Failed to start beets {name}.'

            return True, f'beets {name} started.'

    def _spawn(self, command: list[str], env_extra: dict[str, str], path: str, name: str,
               album_id: int | None, note: str | None = None) -> bool:
        """Start a beets process in a pty, its output going to the import console. Called with the lock held."""

        env = subprocess_env('NO_COLOR')
        env.setdefault('TERM', 'xterm-256color')
        env.setdefault('OPENBLAS_NUM_THREADS', '1')
        env.setdefault('OMP_NUM_THREADS', '1')
        env.update(env_extra)

        if note is None:
            try:
                open(BEETS_IMPORT_LOG_PATH, 'wb').close()
            except OSError as e:
                bsn_logger.warning(f'Could not reset import log file: {e}')
        else:
            try:
                with open(BEETS_IMPORT_LOG_PATH, 'a', encoding='utf-8') as f:
                    f.write(f"\n[beetstreamnext] {note}\n")
            except OSError:
                pass

        if IS_WINDOWS:
            try:
                proc = PtyProcess.spawn(command, env=env)
            except Exception as e:
                bsn_logger.error(f'Failed to start beets {name}: {e}')
                return False

            self._proc = proc
            self._master_fd = None
            pump_thread = threading.Thread(target=self._pump_output_windows, args=(proc,), daemon=True)

        else:
            master_fd, slave_fd = pty.openpty()
            try:
                proc = subprocess.Popen(  # noqa: S603 argument list, no shell  # nosec B603 (argument list, no shell)
                    command, stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
                    close_fds=True, start_new_session=True, env=env,
                )

            except Exception as e:
                os.close(master_fd)
                bsn_logger.error(f'Failed to start beets {name}: {e}')
                return False

            finally:
                os.close(slave_fd)

            self._proc = proc
            self._master_fd = master_fd
            pump_thread = threading.Thread(target=self._pump_output_posix, args=(proc, master_fd), daemon=True)

        self._current_path = path
        self._album_id = album_id
        self._command = name
        self._state = 'running'
        self._output_tail = ''
        self._exit_code = None
        self._started_at = time.monotonic()

        pump_thread.start()

        bsn_logger.info(f"Started beets {name} (pid {proc.pid}) on '{path}': {' '.join(shlex.quote(c) for c in command)}")
        self._push_status()
        return True

    def start_pinned(self, entries: list[dict]) -> tuple[bool, str]:
        """
        Import pinned paths manually.
        """
        if not entries:
            return False, 'No pinned import paths are configured.'

        with self._lock:
            if self.is_running():
                return False, 'An import is already running.'

            ok, message = self.start(entries[0]['path'], quiet=True, incremental=entries[0]['incremental'])
            if ok:
                self._queue = list(entries[1:])
                for entry in entries:
                    if entry.get('watch'):
                        mark_pinned_triggered(entry['id'])
                admin_events.publish('pinned-paths', '')
            return ok, message

    def enqueue_pinned(self, entry: dict) -> tuple[bool, str]:
        """
        Add a pinned path to the non-interactive queue.
        (starts immediately if no other is in the queue)
        """
        with self._lock:
            if self.is_running():
                if not any(q['path'] == entry['path'] for q in self._queue):
                    self._queue.append({**entry, 'incremental': True})
                return True, 'Queued.'

            return self.start(entry['path'], quiet=True, incremental=True)

    def enqueue(self, path: str, quiet: bool = True, incremental: bool = True) -> tuple[bool, str]:
        """
        Queue `path` (or start import immediately if queue empty).
        """
        with self._lock:
            if self.is_running():
                if path != self._current_path and not any(q['path'] == path for q in self._queue):
                    self._queue.append({'path': path, 'incremental': incremental, 'quiet': quiet})
                return True, 'Queued.'

            return self.start(path, quiet=quiet, incremental=incremental)

    def _start_next_queued(self) -> None:
        with self._lock:
            if not self._queue:
                return
            entry = self._queue.pop(0)
            ok, message = self.start(
                entry['path'],
                quiet=entry.get('quiet', True),
                incremental=entry['incremental'],
                reset_log=False
            )

            if not ok:
                bsn_logger.warning(f"Pinned scan stopped at '{entry['path']}': {message}")
                self._queue = []
                notify('import_queue_aborted', path=entry['path'], exit_code='', duration='')

    def _handle_output_chunk(self, log_file, text: str) -> None:
        log_file.write(text)
        log_file.flush()

        prompted = False
        with self._lock:
            self._output_seq += 1
            self._output_tail = (self._output_tail + text)[-256:]

            if self._state == 'running':
                if any(s in self._output_tail for s in _NEEDS_INPUT_SNIPPETS):
                    prompted = self._enter_needs_input()

                # Any other prompt (release ID, search, plugins...) ends without a newline and waits
                elif not self._output_tail.endswith('\n'):
                    timer = threading.Timer(PROMPT_IDLE_SECONDS, self._prompt_if_idle, args=(self._output_seq,))
                    timer.daemon = True
                    timer.start()

        if prompted:
            self._announce_prompt()
        else:
            self._push_status(throttle=IMPORT_PUSH_INTERVAL)

    def _enter_needs_input(self) -> bool:
        self._state = 'needs_input'
        self._output_tail = ''
        return True

    def _announce_prompt(self) -> None:
        notify('import_needs_input', path=self._current_path, command=BEETS_COMMANDS[self._command].noun)
        self._push_status()

    def _prompt_if_idle(self, seq: int) -> None:
        with self._lock:
            if seq != self._output_seq or self._state != 'running':
                return
            self._enter_needs_input()
        self._announce_prompt()

    def _finish(self, log_file, exit_code: int) -> None:
        with self._lock:
            self._exit_code = exit_code
            self._finished_at = time.time()
            self._state = 'completed' if exit_code == 0 else 'failed'
            path = self._current_path
            name = self._command
            reimport = self._album_id is not None
            duration = format_elapsed(time.monotonic() - self._started_at) if self._started_at is not None else ''

        log_file.write(f'\n[beetstreamnext] Beets {name} finished (exit code {exit_code}).\n')
        log_file.flush()

        self._push_status()

        bsn_logger.info(f'Beets {name} finished (exit {exit_code})')

        # Only imports report results (history, notifications)
        if name == 'import':
            event = 'import_completed' if exit_code == 0 else 'import_failed'

            results = import_results.read_results(BEETS_IMPORT_RESULTS_PATH)
            if reimport:
                results['skipped'] = []     # skipping a reimport keeps the album unchanged
            results_summary = import_results.summarize(results)

            if import_history.record_run(path, results):
                admin_events.publish('import-history', '')

            notify(event, path=path, exit_code=exit_code, duration=duration, **results_summary)

        # A reimport using MusicBrainz could have replaced Spotify/Deezer IDs
        try:
            from beetsplug.beetstreamnext.core.library.maintenance import remap_source_ids

            if remapped := remap_source_ids():
                bsn_logger.info(f'Remapped {remapped} stored reference(s) to IDs changed by the import')
        except Exception as e:
            bsn_logger.error(f'ID remapping after import failed: {e}')

        self._start_next_queued()

    def _pump_output_posix(self, proc: subprocess.Popen, master_fd: int) -> None:

        with open(BEETS_IMPORT_LOG_PATH, 'a', encoding='utf-8') as log_file:
            try:
                while True:
                    try:
                        chunk = os.read(master_fd, 65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    self._handle_output_chunk(log_file, chunk.decode('utf-8', errors='replace'))
            finally:
                with self._lock:
                    if self._master_fd == master_fd:
                        self._master_fd = None
                    with suppress(OSError):
                        os.close(master_fd)
                self._finish(log_file, proc.wait())

    def _pump_output_windows(self, proc) -> None:

        with open(BEETS_IMPORT_LOG_PATH, 'a', encoding='utf-8') as log_file:
            try:
                while True:
                    try:
                        text = proc.read(65536)
                    except EOFError:
                        break
                    if not text:
                        break
                    self._handle_output_chunk(log_file, text)
            finally:
                try:
                    exit_code = proc.wait()
                except Exception:
                    exit_code = None

                if exit_code is None:
                    bsn_logger.warning('Could not get the beets import exit status.')
                    exit_code = 1
                self._finish(log_file, exit_code)

    def remove_album(self, album_id: int, folder: str, delete_files: bool = False) -> tuple[bool, str]:
        """
        Remove an album from the library (and optionally its files inside `folder`).
        The folder stays in beets incremental history (so watched and incremental scans skip it).
        """
        with self._lock:
            if self.is_running():
                return False, 'An import is already running.'

            files, error = album_files(album_id, folder)
            if error:
                return False, error

            lib = app.config['lib']
            with lib.transaction():
                lib.get_album(album_id).remove(delete=False)

            failed = 0
            if delete_files:
                for path in files:
                    try:
                        os.remove(path)
                    except FileNotFoundError:
                        pass
                    except OSError as e:
                        failed += 1
                        bsn_logger.warning(f'Could not delete {os.fsdecode(path)}: {e}')

                # Empty subfolders, then the folder, then empty parents inside the library folder
                # (i.e. just like `beet remove -d`)
                clutter = beets.config['clutter'].as_str_seq()
                for path in files:
                    beets.util.prune_dirs(os.path.dirname(path), os.fsencode(folder), clutter=clutter)

                in_library = Path(folder).is_relative_to(os.fsdecode(lib.directory))
                beets.util.prune_dirs(os.fsencode(folder), lib.directory if in_library else None, clutter=clutter)

        bsn_logger.info(
            f"Removed beets album {album_id} ('{folder}') from the library{' with its files' if delete_files else ''}"
        )

        return True, f'Removed from the library, but {failed} file(s) could not be deleted.' if failed else ''

    def stop(self) -> tuple[bool, str]:
        """Terminate the running import and drop queued scans."""
        with self._lock:
            self._queue = []
            if self._proc is None or self._state not in ('running', 'needs_input'):
                return False, 'No import is running.'
            try:
                self._proc.terminate()
            except Exception as e:  # noqa: BLE001  Popen or winpty both fails their own way
                bsn_logger.warning(f'Could not stop the beets import: {e}')
                return False, 'Could not stop the import.'
        return True, 'Stopping.'

    def send_input(self, text: str) -> tuple[bool, str]:

        with self._lock:
            if self._proc is None or self._state != 'needs_input' or (not IS_WINDOWS and self._master_fd is None):
                return False, 'Beets is not waiting for input.'

            try:
                if IS_WINDOWS:
                    self._proc.write(text + '\r\n')
                else:
                    os.write(self._master_fd, (text + '\n').encode('utf-8'))

            except (OSError, EOFError) as e:
                bsn_logger.warning(f'Failed to write to beets import stdin: {e}')
                return False, 'Failed to send input.'

            self._state = 'running'   # Assume this answers whatever prompt was up
            self._output_tail = ''

        self._push_status()
        return True, 'Sent.'


import_session = ImportSession()


def commit_likes(subsonic_id: str, key: str, value: Any) -> None:
    """
    Apply one user's Likes/Rating value to Beets's db
    (only one user can be applied because Beets is single-user)

    Note: non-song and non-album (artists, playlists, radios, podcasts)
     have no row in to attach a value to, so they are silently skipped.
    """

    from beetsplug.beetstreamnext.core.library.resolve import Resolve

    entry_type, obj = Resolve.any(subsonic_id)

    if entry_type == 'song':
        entity_type, beets_id = 'item', (obj.id if obj else None)
    elif entry_type == 'album':
        entity_type, beets_id = 'album', (obj.id if obj else None)
    else:
        return

    if beets_id is None:
        return

    try:
        # No index reads starred/rating, but the library view lists the flex keys
        with library_cache.silent_write('library_view'):
            write_beets_field(entity_type, beets_id, key, value, allow_flex=True)
    except Exception as e:
        bsn_logger.warning(f"Failed to mirror '{key}' to beets {entity_type} {beets_id}: {e}")


def config_plugins() -> list[str] | None:
    """Plugins the beets config loads (BeetstreamNext itself left out), None if it can't be read."""
    try:
        return [p for p in beets.config['plugins'].as_str_seq() if p != 'beetstreamnext']
    except confuse.ConfigError:
        return None


def _beet_command(args: list[str], extra_plugins: list[str]) -> list[str]:
    """A `beet` command line on the served library, with the config's plugins and extra ones."""

    command = [sys.executable, '-m', 'beets', '-P', 'beetstreamnext']

    # -p replaces the config's list: without it readable, leave beets to load the config's own
    plugins = config_plugins()
    if plugins is not None:
        command += ['-p', ','.join(dict.fromkeys([*plugins, *extra_plugins]))]

    config_path = app.config.get('BEETS_CONFIG_PATH')
    if config_path:
        command += ['-c', str(config_path)]

    return [*command, '-l', str(app.config['BEETS_DB_PATH']), *args]


def album_files(album_id: int, folder: str) -> tuple[list[bytes], str]:
    """Files of a library album (tracks and art) if all are inside the folder."""

    album = app.config['lib'].get_album(album_id)
    if album is None:
        return [], 'That album is no longer in the library.'

    files = [item.path for item in album.items()]
    if album.artpath:
        files.append(album.artpath)

    # Moved or copied by beets, or ID now belongs to another album
    if not all(Path(os.fsdecode(path)).is_relative_to(folder) for path in files):
        return [], 'The album is no longer in that folder.'

    return files, ''


##
# Beets config load/save

def config_path() -> Path:
    """Path to the beets config that's currently loaded."""
    configured = app.config.get('BEETS_CONFIG_PATH')
    return Path(configured) if configured else Path(beets.config.user_config_path())


def read_config() -> dict:
    path = config_path()
    try:
        content = path.read_text(encoding='utf-8')
    except OSError:
        content = ''

    edit_allowed = bool(settings_store.get('allow_beets_config_edit'))

    try:
        entries = _exec_entries(content) if edit_allowed else {}
    except yaml.YAMLError:
        entries = {}

    # (name, line) of dangerous entries
    locked = []

    for name, (_, line) in entries.items():
        locked.append((name, line))

    locked.sort(key=lambda entry: (entry[1] is None, entry[1] or 0, entry[0]))

    return {
        'path': str(path),
        'content': content,
        'locked': locked,
        'read_only': not edit_allowed or not is_writable(path),
        'edit_disabled': not edit_allowed,
        'settings_file': str(app.config.get('BSN_CONFIG_PATH') or DEFAULT_CONFIG_PATH) if app.config.get('STANDALONE_MODE') else str(path),
        'edit_env_var': SETTINGS_SCHEMA['allow_beets_config_edit']['env_var'],
        'loaded_at': time.time(),
    }


def _line_of(root: yaml.Node | None, *path: str) -> int | None:
    """line of the deepest entry in `path` in the YAML."""

    line = None
    node = root

    for name in path:
        if not isinstance(node, yaml.MappingNode):
            break

        # Last one wins, like in the loaded data
        match = None
        for key, value in node.value:
            if key.value == name:
                match = (key, value)

        if match is None:
            break

        key, node = match
        line = key.start_mark.line + 1

    return line


def _exec_entries(content: str) -> dict[str, tuple[Any, int | None]]:
    """
    Config entries in `content` that would let beets run code or commands, as {name: (value, line)}.
    Raises yaml.YAMLError on invalid YAML.
    """

    loader = yaml.SafeLoader(content)

    try:
        root = loader.get_single_node()
        data = loader.construct_document(root) if root is not None else None
    finally:
        loader.dispose()

    if data is None:
        return {}

    if not isinstance(data, dict):
        return {'<top-level is not a mapping>': (None, 1)}

    # name: (value, path to it in the YAML)
    found: dict[str, tuple[Any, tuple[str, ...]]] = {}

    for key in CODE_EXECUTION_KEYS:
        if key in data:
            found[key] = (data[key], (key,))

    plugins = data.get('plugins')

    if isinstance(plugins, str):
        plugins = plugins.split()

    if isinstance(plugins, list):
        for plugin in plugins:
            if isinstance(plugin, str) and plugin in CODE_EXECUTION_PLUGINS:
                found[f'plugins: {plugin}'] = (True, ('plugins',))

    for plugin, options in COMMAND_OPTIONS.items():
        section = data.get(plugin)

        if not isinstance(section, dict):
            continue

        for option in options:
            if option in section:
                found[f'{plugin}.{option}'] = (section[option], (plugin, option))

    entries = {}

    for name, (value, path) in found.items():
        entries[name] = (value, _line_of(root, *path))

    return entries


def _entries_by_trust(content: str) -> tuple[dict, dict]:
    """
    The dangerous entries of `content` as (new or changed, unchanged), the latter being what the config file
    already has. Those are trusted as long as they are left as they are (and can still be deleted).
    """

    found = _exec_entries(content)
    try:
        existing = _exec_entries(config_path().read_text(encoding='utf-8'))
    except (OSError, yaml.YAMLError):
        existing = {}

    unchanged = {name: entry for name, entry in found.items() if name in existing and existing[name][0] == entry[0]}
    return {name: entry for name, entry in found.items() if name not in unchanged}, unchanged


def locked_lines(content: str) -> list[int]:
    """Lines of the dangerous entries that are left unchanged (they can only be deleted)."""

    try:
        return sorted(line for _, line in _entries_by_trust(content)[1].values() if line)
    except yaml.YAMLError:
        return []


def validate_config(content: str) -> tuple[str, int | None] | None:
    """
    Why `content` can't be saved as the beets config, as (message, line).
    None when it's fine.
    """

    try:
        refused = _entries_by_trust(content)[0]
    except yaml.YAMLError as e:
        mark = getattr(e, 'problem_mark', None)
        if mark is None:
            return f'Invalid YAML: {e}', None
        return f'Invalid YAML at line {mark.line + 1}, column {mark.column + 1}: {e.problem}', mark.line + 1

    if refused:
        return ('Refused: these settings can execute code, so they cannot be modified '
                f'from the admin panel: {", ".join(sorted(refused))}'), min((line for _, line in refused.values() if line), default=None)

    return None


def write_config(content: str) -> tuple[bool, str]:

    edit_allowed = bool(settings_store.get('allow_beets_config_edit'))

    if not edit_allowed:
        return False, 'Editing the beets config from the admin panel is disabled (setting `allow_beets_config_edit`).'

    path = config_path()

    if not is_writable(path):
        return False, 'Config file is read-only.'

    issue = validate_config(content)
    if issue:
        return False, issue[0]

    target = path.resolve()

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd, tmp_path = tempfile.mkstemp(dir=target.parent)
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as tf:
                    tf.write(content)

                if target.exists():
                    shutil.copymode(target, tmp_path)

                    if hasattr(os, 'chown'):
                        stat = target.stat()
                        with suppress(OSError):
                            os.chown(tmp_path, stat.st_uid, stat.st_gid)

                os.replace(tmp_path, target)
            except OSError:
                with suppress(OSError):
                    os.unlink(tmp_path)
                raise
        except OSError:
            # No atomic swap possible
            target.write_text(content, encoding='utf-8')

    except OSError as e:
        bsn_logger.error(f"Failed to write beets config '{path}': {e}")
        return False, f'Failed to write file: {e}'

    return True, 'Saved.'


def write_beets_field(
    entity_type: str,
    entity_id: int,
    key: str,
    value: Any,
    allow_flex: bool = False,
) -> None:
    """
    Writes a field in the beets database.
    """

    if entity_type not in ('item', 'album'):
        raise ValueError("entity_type must be 'item' or 'album'")

    if not isinstance(key, str) or not ALPHANUM_CHARS.match(key):
        raise ValueError(f'Invalid field name: {key!r}')

    entity_id = int(entity_id)

    core_table = 'items' if entity_type == 'item' else 'albums'
    attr_table = f'{entity_type}_attributes'

    db = dual_database()

    if key in library_cache.schema(core_table):
        cur = db.execute(
            f"""
            UPDATE beets.{core_table} 
            SET {key} = ? 
            WHERE id = ?
            """, (value, entity_id),  # nosec B608  # noqa: S608 vars are constants
        )
        db.commit()

        # If that worked but changed 0 rows (wrong ID), user should know
        if cur.rowcount == 0:
            bsn_logger.warning(f'No beets {entity_type} found with ID {entity_id}')
        return

    if not allow_flex:
        raise ValueError(
            f"'{key}' is not a column of beets.{core_table}. "
            f"Pass allow_flex=True to write it as a flexible attribute."
        )

    db.execute(
        f"""
        INSERT INTO beets.{attr_table} (entity_id, key, value)
        VALUES (?, ?, ?)
        ON CONFLICT(entity_id, key) DO UPDATE SET value = excluded.value
        """,  # nosec B608  # noqa: S608 vars are constants
        (entity_id, key, str(value)),
    )
    db.commit()
