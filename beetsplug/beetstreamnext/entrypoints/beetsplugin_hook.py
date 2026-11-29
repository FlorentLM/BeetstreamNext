# This file is part of beets.
# Copyright 2016, Adrian Sampson.
#
# Permission is hereby granted, free of charge, to any person obtaining
# a copy of this software and associated documentation files (the
# "Software"), to deal in the Software without restriction, including
# without limitation the rights to use, copy, modify, merge, publish,
# distribute, sublicense, and/or sell copies of the Software, and to
# permit persons to whom the Software is furnished to do so, subject to
# the following conditions:
#
# The above copyright notice and this permission notice shall be
# included in all copies or substantial portions of the Software.
from __future__ import annotations

import os
import sys
import optparse
from pathlib import Path
from typing import Any

import beets
import confuse
from beets.plugins import BeetsPlugin

from beetsplug.beetstreamnext.constants import DB_FILE_NAME
from beetsplug.beetstreamnext.core.config.settings_schema import SETTINGS_SCHEMA
from beetsplug.beetstreamnext.core import notifications
from beetsplug.beetstreamnext.core.config.store import coerce_setting, settings_store
from beetsplug.beetstreamnext.application import app
from beetsplug.beetstreamnext.core.runtime.logging import bsn_logger
from beetsplug.beetstreamnext.core.runtime.startup import run_server, prestartup_config
from beetsplug.beetstreamnext.core.storage.schema import initialise_db
from beetsplug.beetstreamnext.core.accounts.commands import (
    cmd_clear_cache, cmd_create_user, cmd_update_user, cmd_delete_user, cmd_list_users, cmd_change_passwd,
    cmd_create_app_password, cmd_reset_2fa, cmd_backup, cmd_restore, cmd_rekey
)
from beetsplug.beetstreamnext.utils.system import get_env


def _detect_config_override(argv: list[str]) -> str | None:
    """
    Look for an eventual explicit -c/--config arg that beets could have been launched with.
    """
    parser = optparse.OptionParser(add_help_option=False)
    parser.disable_interspersed_args()
    parser.add_option('--format-item')
    parser.add_option('--format-album')
    parser.add_option('-l', '--library')
    parser.add_option('-d', '--directory')
    parser.add_option('-v', '--verbose', action='count')
    parser.add_option('-c', '--config')
    parser.add_option('-p', '--plugins')
    parser.add_option('-P', '--disable-plugins')

    def _raise(msg):
        raise optparse.OptParseError(msg)
    parser.error = _raise

    try:
        options, _ = parser.parse_args(list(argv))
    except optparse.OptParseError as e:
        bsn_logger.warning(
            f"Could not read beets' command line to find a -c/--config ({e}). "
            "Assuming default beets config file."
        )
        return None

    return options.config


##
# Plugin mode entrypoint

class BeetstreamNextPlugin(BeetsPlugin):

    def __init__(self):
        super().__init__('beetstreamnext')

        _defaults = {key: spec['default'] for key, spec in SETTINGS_SCHEMA.items() if not spec.get('standalone_only')}
        _defaults.update({'debug': False, 'force_trust_host': False})

        self.config.root().add(confuse.ConfigSource({'beetstreamnext': _defaults}, default=True))

        for key, spec in SETTINGS_SCHEMA.items():
            if spec.get('sensitive'):
                self.config[key].redact = True

    item_types = {}

    def commands(self):
        cmd = beets.ui.Subcommand('beetstreamnext', help='run BeetstreamNext server, exposing OpenSubsonic API')

        # Server options
        cmd.parser.add_option('--debug', dest='debug', action='store_true', default=False, help='Run server in debug mode')
        cmd.parser.add_option('--force-trust-host', dest='force_trust_host', action='store_true', default=False, help='Force debug mode on non-localhost')
        cmd.parser.add_option('--port', dest='port', type='int', help='Port to listen on')
        cmd.parser.add_option('--host', dest='host', help='Host(s) to listen on, comma-separated (e.g. 192.168.1.10,100.64.0.5)')
        cmd.parser.add_option('--threads', dest='threads', type='int', help='Waitress worker threads')

        # User management
        cmd.parser.add_option('-c', '--create-user', action='store_true', default=False, help='Create a new user')
        cmd.parser.add_option('--noinput', action='store_true', default=False, help="With --create-user: non-interactive one-time setup, requires BSN_ADMIN_USER/BSN_ADMIN_PASSWORD")
        cmd.parser.add_option('-u', '--update-user', dest='update_user', metavar='USERNAME', help='Update roles for a user')
        cmd.parser.add_option('-d', '--delete-user', dest='delete_user', metavar='USERNAME', help='Delete a user')
        cmd.parser.add_option('-p', '--password', dest='passwd_user', metavar='USERNAME', help='Change password for a user')
        cmd.parser.add_option('--reset-2fa', dest='reset_2fa_user', metavar='USERNAME', help='Turn off two-factor authentication for a user')
        cmd.parser.add_option('--create-app-password', dest='app_password_user', metavar='USERNAME', help='Create an app password for a user (prints the secret only)')
        cmd.parser.add_option('--name', dest='app_password_name', metavar='NAME', help='With --create-app-password: name of the app password')
        cmd.parser.add_option('--access', dest='app_password_access', choices=['full', 'readonly'], default='full', help='With --create-app-password: access level (default: full)')
        cmd.parser.add_option('--expires', dest='app_password_expires', type='int', metavar='DAYS', help='With --create-app-password: expire after this many days (default: never)')
        cmd.parser.add_option('--as-password', dest='app_password_as_password', action='store_true', default=False, help='With --create-app-password: also allow it as a password for legacy clients (stores a reversible copy)')
        cmd.parser.add_option('--list-users', action='store_true',  default=False, help='List all registered users')

        # Maintenance
        cmd.parser.add_option('--clear-cache', action='store_true', help="Clear thumbnail and HTTP cache")
        cmd.parser.add_option('--backup', dest='backup_file', metavar='FILE', help='Back up BeetstreamNext settings and data to FILE (.tar.gz), or into a directory')
        cmd.parser.add_option('--restore', dest='restore_file', metavar='FILE', help='Restore BeetstreamNext settings and data from a backup FILE (server must be stopped)')
        cmd.parser.add_option('--rekey', action='store_true', default=False, help='Re-encrypt the database from the old key (BEETSTREAMNEXT_OLD_KEY) to the current BEETSTREAMNEXT_KEY (server must be stopped)')
        cmd.parser.add_option('--yes', action='store_true', default=False, help='With --restore/--rekey: skip the confirmation prompt')

        def func(lib, opts, args):

            if opts.yes and not (opts.restore_file or opts.rekey):
                cmd.parser.error('--yes is only valid with --restore or --rekey.')

            if opts.noinput and not opts.create_user:
                cmd.parser.error('--noinput is only valid with --create-user.')

            beets_db_path = Path(beets.config['library'].get())

            if not beets_db_path.is_file():
                raise RuntimeError(f'Beets database not found at `{beets_db_path}`.')

            prestartup_config(
                beets_db_path=beets_db_path,
                bsn_db_path=beets_db_path.parent / DB_FILE_NAME,
                beets_config_path=_detect_config_override(sys.argv[1:]),
                ip_whitelist=self.config['ip_whitelist'].as_str_seq(),
                ip_blacklist=self.config['ip_blacklist'].as_str_seq(),
                music_root=beets.config['directory'].get(),
            )

            # Cache clearing
            if opts.clear_cache:
                cmd_clear_cache()
                return

            if opts.backup_file:
                cmd_backup(opts.backup_file)
                return

            if opts.restore_file:
                cmd_restore(opts.restore_file, assume_yes=opts.yes)
                return

            if opts.rekey:
                cmd_rekey(assume_yes=opts.yes)
                return

            # Create a new user
            if opts.create_user:
                with app.app_context():
                    initialise_db()
                    cmd_create_user(noinput=opts.noinput)
                return

            # Update a user's roles
            if opts.update_user:
                with app.app_context():
                    cmd_update_user(opts.update_user)
                return

            # Delete a user
            if opts.delete_user:
                with app.app_context():
                    cmd_delete_user(opts.delete_user)
                return

            # Create an app password
            if opts.app_password_user:

                if not opts.app_password_name:
                    cmd.parser.error('--create-app-password requires --name')

                with app.app_context():
                    cmd_create_app_password(
                        username=opts.app_password_user,
                        name=opts.app_password_name,
                        access=opts.app_password_access,
                        expires_days=opts.app_password_expires,
                        as_password=opts.app_password_as_password
                    )

                return

            # List all users
            if opts.list_users:
                with app.app_context():
                    cmd_list_users()
                return

            # Change a user's password
            if opts.passwd_user:
                with app.app_context():
                    cmd_change_passwd(opts.passwd_user)
                return

            if opts.reset_2fa_user:
                with app.app_context():
                    cmd_reset_2fa(opts.reset_2fa_user)
                return

            def _explicitly_set(view: confuse.ConfigView) -> bool:
                return any(not getattr(source, 'default', False) for _, source in view.resolve())

            def _beets_yaml_get(key: str, cli_value: Any = None) -> Any:
                """
                Get a setting value: CLI flag > env var (if this setting has one) > beets' config key
                ('beetstreamnext:' block, if set in there).
                Coerced to the settings schema's type. None if unset anywhere but the registered default.
                """
                stypes_map = {'bool': bool, 'int': int, 'str': str}

                spec = SETTINGS_SCHEMA[key]
                env_value = get_env(spec['env_var']) if 'env_var' in spec else None

                if cli_value:
                    raw = cli_value

                elif env_value is not None:
                    raw = env_value

                elif _explicitly_set(self.config[key]):
                    raw = self.config[key].as_str_seq() if spec['type'] == 'list[str]' \
                        else self.config[key].get(stypes_map[spec['type']])

                else:
                    return None

                return coerce_setting(raw, spec['type'])

            debug = opts.debug or self.config['debug'].get(bool)
            force_trust_host = opts.force_trust_host or self.config['force_trust_host'].get(bool)

            _cli_flags = {'host': opts.host, 'port': opts.port, 'threads': opts.threads}

            yaml_defaults = {}
            for key, spec in SETTINGS_SCHEMA.items():
                if spec.get('standalone_only'):
                    continue

                value = _beets_yaml_get(key, cli_value=_cli_flags.get(key))
                if value is not None:
                    yaml_defaults[key] = value

            with app.app_context():
                initialise_db()
                settings_store.initialise(yaml_defaults)
                if _explicitly_set(self.config['notifications']):
                    notifications.load_config(self.config['notifications'].get(list))

            host = settings_store.get('host')
            port = settings_store.get('port')

            possible_paths = [
                (0, settings_store.get('playlist_dir')),  # BeetstreamNext's own
                (1, beets.config['playlist']['playlist_dir'].get(None)),  # Playlist plugin
                (2, beets.config['smartplaylist']['playlist_dir'].get(None))  # Smartplaylist plugin
            ]

            playlist_dirs = {k: Path(os.fsdecode(path)) if path else None for k, path in possible_paths}

            run_server(
                lib,
                host=host,
                port=port,
                debug=debug,
                force_trust_host=force_trust_host,
                music_root=app.config['music_root'],
                playlist_dirs=playlist_dirs,
            )

        cmd.func = func

        return [cmd]