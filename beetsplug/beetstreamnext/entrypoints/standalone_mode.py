from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import beets
import confuse
import yaml
from beets.library import Library

from beetsplug.beetstreamnext.core.runtime.console import print_box, drift_lines
from beetsplug.beetstreamnext.utils.ansi import TermColors
from beetsplug.beetstreamnext.constants import DB_FILE_NAME, DEFAULT_CONFIG_PATH, DEFAULT_DB_TIMEOUT
from beetsplug.beetstreamnext.application import app
from beetsplug.beetstreamnext.core.library.health import detect_beets_drift
from beetsplug.beetstreamnext.core.config.settings_schema import SETTINGS_SCHEMA
from beetsplug.beetstreamnext.core import notifications
from beetsplug.beetstreamnext.core.config.store import coerce_setting, settings_store
from beetsplug.beetstreamnext.core.runtime.startup import prestartup_config, run_server
from beetsplug.beetstreamnext.core.accounts.commands import (
    cmd_clear_cache, cmd_create_user, cmd_update_user, cmd_delete_user, cmd_list_users, cmd_change_passwd,
    cmd_create_app_password, cmd_reset_2fa, cmd_backup, cmd_restore, cmd_rekey
)
from beetsplug.beetstreamnext.core.accounts.app_passwords import AppPasswordRole
from beetsplug.beetstreamnext.core.storage.schema import initialise_db
from beetsplug.beetstreamnext.core.runtime.logging import bsn_logger
from beetsplug.beetstreamnext.utils.general import api_bool
from beetsplug.beetstreamnext.utils.system import get_env, is_docker


_USER_ARG_COMMANDS = {'update-user', 'delete-user', 'passwd', 'reset-2fa', 'create-app-password'}
_FILE_ARG_COMMANDS = {'backup', 'restore'}


def _cascade_value(*values: Any, default: Any = None) -> Any:
    for v in values:
        if v is not None:
            return v
    return default


def _beets_version_healthcheck(beets_db_path: str | Path) -> bool:
    """False = abort startup (drift detected and 'strict_beets_version_check' is enabled)."""

    drift = detect_beets_drift(beets_db_path)
    app.config['BEETS_SCHEMA_DRIFT'] = drift

    if not drift:
        return True

    detail = '; '.join(
        f"{table}: {', '.join(info.get('unknown_migrations') or info.get('unknown_columns') or info.get('missing_columns') or [])}"
        for table, info in drift.items()
    )
    bsn_logger.warning(f'Beets schema drift detected against library.db: {detail}')

    if settings_store.get('strict_beets_version_check'):
        print_box([
            "This library.db shows signs of having been modified by a different beets version:",
            '',
            *drift_lines(drift),
            '',
            "Disable 'strict_beets_version_check' to start anyway (with a warning) instead.",
        ], title='STARTUP ABORTED:', color=TermColors.FAIL)
        return False

    print_box([
        "This library.db shows signs of having been ",
        "modified by a different beets version:",
        '',
        *drift_lines(drift),
        '',
        "This is probably fine.",
        '',
        "But if you have another beets install using this library, ",
        "(e.g. in another container or on your host machine), ",
        "it would be safer to make sure the versions match. "
    ], title='WARNING:', color=TermColors.WARNING)

    return True



##
# Standalone entrypoint

def main(argv: list[str] | None = None) -> None:

    parser = argparse.ArgumentParser(
        prog='beetstreamnext',
        description='Standalone OpenSubsonic API server for a beets music library.',
    )
    parser.add_argument(
        'command', nargs='?', default='run',
        choices=['run', 'create-user', 'update-user', 'delete-user', 'passwd', 'reset-2fa', 'create-app-password', 'list-users', 'clear-cache', 'backup', 'restore', 'rekey'],
        help='Action to perform (default: run)',
    )
    parser.add_argument('username', nargs='?',
                        help='Username, for update-user/delete-user/passwd/reset-2fa/create-app-password. '
                             'Backup file (or destination directory), for backup/restore')
    parser.add_argument('--config', metavar='PATH',
                        help=f'YAML config file (default: {DEFAULT_CONFIG_PATH} if present)')
    parser.add_argument('--library-db', metavar='PATH',
                        help='Path to the beets library.db')            # env: BEETS_LIBRARY_DB
    parser.add_argument('--music-root', metavar='PATH',
                        help='Music root directory (where songs paths are relative to)')   # env: MUSIC_ROOT
    parser.add_argument('--bsn-db', metavar='PATH',
                        help="Path to BeetstreamNext's database (default: alongside library.db, or /config in Docker)")     # env: BSN_DB_PATH
    parser.add_argument('--beets-config', metavar='PATH',
                        help='Optional beets config file, for path formats/plugins only (default: $BEETSDIR/config.yaml, if set and present)')   # env: BSN_BEETS_CONFIG
    parser.add_argument('--host', metavar='HOST[,HOST...]',
                        help='Host(s) to listen on, comma-separated')   # env: BSN_HOST
    parser.add_argument('--port', type=int,
                        help='Port to listen on')           # env: BSN_PORT
    parser.add_argument('--threads', type=int,
                        help='Waitress worker threads')     # env: BSN_THREADS
    parser.add_argument('--debug', action='store_true', default=None,
                        help='Run server in debug mode')
    parser.add_argument('--force-trust-host', action='store_true', default=None,
                        help='Force debug mode on non-localhost')
    parser.add_argument('--noinput', action='store_true', default=False,
                        help="With create-user: non-interactive one-time setup, requires BSN_ADMIN_USER/BSN_ADMIN_PASSWORD")

    parser.add_argument('--yes', action='store_true', default=False,
                        help='With restore/rekey: skip the confirmation prompt')

    parser.add_argument('--name', metavar='NAME',
                        help='With create-app-password: a name for the app password')
    parser.add_argument('--access', choices=[r.value for r in AppPasswordRole], default=AppPasswordRole.FULL.value,
                        help='With create-app-password: access level (default: full)')
    parser.add_argument('--expires', type=int, metavar='DAYS',
                        help='With create-app-password: expire after this many days (default: never)')

    parser.add_argument('--as-password', action='store_true', default=False,
                        help='With create-app-password: also allow it as a password for legacy clients (stores a reversible copy)')

    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    if args.command in _USER_ARG_COMMANDS and not args.username:
        parser.error(f"'{args.command}' requires a USERNAME argument.")

    if args.command in _FILE_ARG_COMMANDS and not args.username:
        parser.error(f"'{args.command}' requires a FILE argument.")

    if args.yes and args.command not in ('restore', 'rekey'):
        parser.error("--yes is only valid with the 'restore' and 'rekey' commands")

    if args.command == 'create-app-password' and not args.name:
        parser.error("'create-app-password' requires --name.")

    if args.noinput and args.command != 'create-user':
        parser.error("--noinput is only valid with the 'create-user' command")

    config_path = Path(args.config) if args.config else (DEFAULT_CONFIG_PATH if DEFAULT_CONFIG_PATH.is_file() else None)

    if config_path and config_path.is_file():
        with config_path.open('r', encoding='utf-8') as f:
            yaml_cfg = yaml.safe_load(f) or {}
    else:
        yaml_cfg = {}

    # Loaded first (if passed) so its 'library' / 'directory' keys can be used as a last resort fallback
    # (BSN's own flags/env/yaml still take priority)
    beets_config_path = _cascade_value(args.beets_config, get_env('BSN_BEETS_CONFIG'), yaml_cfg.get('beets_config'))

    if not beets_config_path:
        # Fallback to wherever `beet` itself would look (respects BEETSDIR, same as beets does)
        beetsdir = get_env('BEETSDIR')
        if beetsdir and (Path(beetsdir) / 'config.yaml').is_file():
            beets_config_path = Path(beetsdir) / 'config.yaml'

    if beets_config_path:
        beets.config.set_file(str(beets_config_path))

        if beets.config['beetstreamnext'].exists():
            bsn_logger.warning(
                f"'{beets_config_path}' has a 'beetstreamnext:' section. "
                "When running BeetstreamNext in standalone mode, this block is ignored. "
                "Move those values to --config's YAML file, BSN_* env vars, or the WebUI instead."
            )

    def _beets_cfg(key: str) -> str | None:
        if not beets_config_path:
            return None
        try:
            return beets.config[key].get(str)
        except confuse.NotFoundError:
            return None

    _cli_flags = {'threads': args.threads, 'host': args.host, 'port': args.port}

    def _yaml_get(key: str) -> Any:
        """
        Get a setting value: CLI flag > env var (if this setting has one) > YAML key
        Coerced to the settings schema's type. None if unset anywhere.
        """
        spec = SETTINGS_SCHEMA[key]
        env_val = get_env(spec['env_var']) if 'env_var' in spec else None
        raw = _cascade_value(_cli_flags.get(key), env_val, yaml_cfg.get(key))
        return coerce_setting(raw, spec['type']) if raw is not None else None

    library_db = _cascade_value(args.library_db, get_env('BEETS_LIBRARY_DB'), yaml_cfg.get('library_db'), _beets_cfg('library'))
    if not library_db:
        parser.error("Beets library.db path is required (--library-db, BEETS_LIBRARY_DB, 'library_db' in --config, or 'library' in --beets-config).")

    library_db = Path(library_db)
    if not library_db.is_file():
        parser.error(f'Beets database not found at `{library_db}`.')

    music_root = _cascade_value(args.music_root, get_env('MUSIC_ROOT'), yaml_cfg.get('music_root'), _beets_cfg('directory'))

    bsn_db = _cascade_value(args.bsn_db, get_env('BSN_DB_PATH'), yaml_cfg.get('bsn_db'))
    if bsn_db:
        bsn_db_path = Path(bsn_db)
    elif is_docker():
        bsn_db_path = DEFAULT_CONFIG_PATH.parent / DB_FILE_NAME
    else:
        bsn_db_path = library_db.parent / DB_FILE_NAME

    ip_whitelist = _yaml_get('ip_whitelist') or []
    ip_blacklist = _yaml_get('ip_blacklist') or []

    prestartup_config(
        beets_db_path=library_db,
        bsn_db_path=bsn_db_path,
        beets_config_path=beets_config_path,
        ip_whitelist=ip_whitelist,
        ip_blacklist=ip_blacklist,
        standalone=True,
        music_root=music_root,
        bsn_config_path=config_path or DEFAULT_CONFIG_PATH,
    )

    if args.command == 'clear-cache':
        cmd_clear_cache()
        return

    if args.command == 'backup':
        cmd_backup(args.username)
        return

    if args.command == 'restore':
        cmd_restore(args.username, assume_yes=args.yes)
        return

    if args.command == 'rekey':
        cmd_rekey(assume_yes=args.yes)
        return

    if args.command in ('create-user', 'update-user', 'delete-user', 'passwd', 'reset-2fa', 'create-app-password', 'list-users'):

        with app.app_context():
            initialise_db()

            if args.command == 'create-user':
                cmd_create_user(noinput=args.noinput)

            elif args.command == 'update-user':
                cmd_update_user(args.username)

            elif args.command == 'delete-user':
                cmd_delete_user(args.username)

            elif args.command == 'passwd':
                cmd_change_passwd(args.username)

            elif args.command == 'reset-2fa':
                cmd_reset_2fa(args.username)

            elif args.command == 'create-app-password':
                cmd_create_app_password(args.username, args.name, args.access, args.expires, args.as_password)

            else:
                cmd_list_users()
        return

    # TODO: 'library_path' always comes from the library_db cascade above: it's needed to locate BSN's db, so it can never be set via WebUI... Change this maybe?
    yaml_defaults: dict[str, Any] = {'library_path': str(library_db)}
    if music_root:
        yaml_defaults['music_root'] = music_root

    for key in SETTINGS_SCHEMA:
        if key in ('ip_whitelist', 'ip_blacklist', 'library_path', 'music_root'):
            continue  # these are resolved differently
        value = _yaml_get(key)
        if value is not None:
            yaml_defaults[key] = value

    if ip_whitelist:
        yaml_defaults['ip_whitelist'] = ip_whitelist

    if ip_blacklist:
        yaml_defaults['ip_blacklist'] = ip_blacklist

    # Read db, merge with yaml_defaults, populate the cache, and trigger all LIVE_APPLY_SETTING
    with app.app_context():
        initialise_db()
        settings_store.initialise(yaml_defaults)
        notifications.load_config(yaml_cfg.get('notifications'))

    final_library_db = Path(settings_store.get('library_path'))
    final_music_root = settings_store.get('music_root')

    if not final_music_root:
        parser.error("Music root directory is required (--music-root, MUSIC_ROOT, 'music_root' in --config, 'directory' in --beets-config, or the 'music_root' setting).")

    if not final_library_db.is_file():
        parser.error(f'Beets database not found at `{final_library_db}`.')

    if final_library_db != library_db:
        app.config['BEETS_DB_PATH'] = final_library_db

    beets.config['timeout'] = DEFAULT_DB_TIMEOUT   # beets.library.Library() has no timeout kwarg?

    if not _beets_version_healthcheck(final_library_db):
        sys.exit(1)

    lib = Library(str(final_library_db), str(final_music_root))

    host = settings_store.get('host')
    port = settings_store.get('port')
    debug = api_bool(_cascade_value(args.debug, get_env('BSN_DEBUG'), yaml_cfg.get('debug'), default=False))
    force_trust_host = api_bool(_cascade_value(args.force_trust_host, get_env('BSN_FORCE_TRUST_HOST'), yaml_cfg.get('force_trust_host'), default=False))

    playlist_dir = settings_store.get('playlist_dir')
    playlist_dirs = {0: Path(playlist_dir) if playlist_dir else None, 1: None, 2: None}

    run_server(
        lib,
        host=host,
        port=port,
        debug=debug,
        force_trust_host=force_trust_host,
        music_root=Path(final_music_root),
        playlist_dirs=playlist_dirs,
    )


if __name__ == '__main__':
    main()
