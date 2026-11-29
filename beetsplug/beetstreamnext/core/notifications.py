from __future__ import annotations

import threading
import time
from cryptography.fernet import InvalidToken
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import re
from typing import Any
from collections.abc import Callable

from beetsplug.beetstreamnext.application import app
from beetsplug.beetstreamnext.constants import APPRISE
from beetsplug.beetstreamnext.core.runtime.logging import bsn_logger
from beetsplug.beetstreamnext.core.storage.connection import database
from beetsplug.beetstreamnext.core.storage.encryption import decrypt_json, encrypt_json
from beetsplug.beetstreamnext.utils.general import api_bool


@dataclass(frozen=True)
class EventOption:
    """Event-specific setting."""

    key: str
    label: str
    kind: type = bool
    default: Any = False
    help: str = ''
    min: int | None = None
    max: int | None = None
    choices: tuple[str, ...] = ()

    def coerce(self, raw: Any) -> Any:

        if self.kind is bool:
            return api_bool(raw)

        if self.kind is int:
            try:
                value = int(raw)
            except (TypeError, ValueError):
                return self.default
            if self.min is not None:
                value = max(self.min, value)
            if self.max is not None:
                value = min(self.max, value)
            return value

        if self.choices:
            return str(raw) if str(raw) in self.choices else self.default

        return str(raw)

    @property
    def widget(self) -> str:
        """Which input the Web UI form shows."""
        if self.kind is bool:
            return 'checkbox'
        if self.kind is int:
            return 'number'
        return 'select' if self.choices else 'text'


@dataclass(frozen=True)
class Event:
    """A kind of event to send as a notification."""

    label: str                      # Label hown in the UI (and default title)
    status: str                     # fills the {status} variable
    body: str                       # Default notification body
    variables: tuple[str, ...]      # Names of the VARIABLES available for this event
    notify_type: str = 'info'       # Apprise type: info, success, warning or failure
    options: tuple[EventOption, ...] = ()
    should_send: Callable[[dict[str, Any], dict[str, Any]], bool] | None = None

    def examples(self) -> dict[str, str]:
        """Example values for current event's variables."""
        values = {k: '' if VARIABLES[k][1] is None else str(VARIABLES[k][1]) for k in self.variables}
        values['status'] = self.status
        return values

    def default_options(self) -> dict[str, Any]:
        return {o.key: o.default for o in self.options}

    def clean_options(self, raw: dict[str, Any] | None) -> dict[str, Any]:
        raw = raw or {}
        return {
            o.key: o.coerce(raw[o.key])
            if o.key in raw else o.default
            for o in self.options
        }


## Variables and Events instantiation


VARIABLES = {
    'path': ('Folder beets is working on', '/music/Example Album'),
    'command': ('What beets is running: Import, Refresh or Re-read', 'Import'),
    'status': ('Started, Completed, Failed, Needs input, Aborted, Blocked or Running', None),
    'exit_code': ('Exit code of the beets import', 0),
    'duration': ('How long the import ran for', '1m 23s'),
    'albums_imported': ('Albums added to the library', 2),
    'albums_skipped': ('Albums skipped: no match, duplicates, or skipped by you', 1),
    'imported_list': ('Names of the imported albums', 'Example Artist - First Album\nExample Artist - Second Album'),
    'skipped_list': ('Names of the skipped albums', 'Unknown Artist - Mystery Album'),
    'ip': ('IP address the failed logins came from', '203.0.113.7'),
    'username': ('Username that was being tried (empty when the whole IP was blocked)', 'alice'),
    'failures': ('Failed login attempts that triggered the block', 5),
    'songs_checked': ('Songs checked by the health scan', 1200),
    'songs_flagged': ('Songs flagged as unhealthy in the library', 3),
    'songs_unchanged': ('Songs skipped by the health scan because they were unchanged', 800),
    'quality_issues': ('Library quality issues found in the library', 12),
    'new_issues': ('New flagged songs and quality issues since last scan', 2),
    'task': ('Name of the maintenance task', 'Database cleanup'),
    'details': ('What the task did, or why it failed', 'Purged stale references: 3 bookmarks.'),
    'share_owner': ('User who created the share', 'alice'),
    'share_description': ('Description of the share', 'Holiday playlist'),
    'share_url': ('Public link to the share', 'https://music.example.com/share/AbC123'),
    'share_entries': ('Number of songs or albums in the share', 4),
    'visit_count': ('How many times the share has been opened, including this one', 1),
    'music_root': ('The music folder', '/music'),
    'songs_sampled': ('Library songs whose files were checked', 20),
    'songs_missing': ('Sampled songs whose files were not found', 20),
    'time': ('When the notification was sent', None),
}

IMPORT_RESULT_VARIABLES = (
    'path', 'status', 'exit_code', 'duration', 'albums_imported', 'albums_skipped',
    'imported_list', 'skipped_list', 'time'
)


EVENTS = {
    'import_started': Event(
        label='Import started',
        status='started',
        body='Importing {path}',
        variables=('path', 'status', 'time')),

    'import_completed': Event(
        label='Import completed',
        status='completed',
        body='Imported {path} in {duration}: {albums_imported} imported, {albums_skipped} skipped',
        variables=IMPORT_RESULT_VARIABLES,
        notify_type='success',
        options=(
            EventOption(
                key='skip_if_unchanged',
                label="Don't send if nothing changed",
                default=True,
                help='Skips the notification if the import added no albums to the library'),
        ),
        should_send=lambda options, v: not (options['skip_if_unchanged'] and not v.get('albums_imported'))),

    'import_failed': Event(
        label='Import failed',
        status='failed',
        body='Importing {path} failed (exit code {exit_code}) after {duration}',
        variables=IMPORT_RESULT_VARIABLES,
        notify_type='failure'),

    'import_needs_input': Event(
        label='Beets needs input',
        status='needs input',
        body='{command} of {path} is waiting for your input',
        variables=('command', 'path', 'status', 'time'),
        notify_type='warning'),

    'import_queue_aborted': Event(
        label='Pinned scan aborted',
        status='aborted',
        body='The pinned scan stopped at {path}',
        variables=('path', 'status', 'time'),
        notify_type='failure'),

    'login_blocked': Event(
        label='Login blocked',
        status='blocked',
        body='Too many failed logins from {ip} (user: {username}), blocked after {failures} attempts',
        variables=('ip', 'username', 'failures', 'status', 'time'),
        notify_type='warning'),

    'health_scan_completed': Event(
        label='Health scan completed',
        status='completed',
        body='Health scan checked {songs_checked} songs: {songs_flagged} flagged, '
             '{quality_issues} quality issues ({new_issues} new) in the library',
        variables=('songs_checked', 'songs_flagged', 'songs_unchanged', 'quality_issues', 'new_issues', 'status', 'time'),
        notify_type='success',
        options=(
            EventOption(
                key='only_if_flagged',
                label='Only send if songs are flagged',
                default=False,
                help='Skips the notification when no song in the library is flagged'),
            EventOption(
                key='only_if_new',
                label='Only send if there are new issues',
                default=False,
                help='Skips the notification if all found issues were already known'),
        ),
        should_send=lambda options, v: not (options['only_if_flagged'] and not v.get('songs_flagged'))
                                       and not (options['only_if_new'] and not v.get('new_issues'))),

    'health_scan_failed': Event(
        label='Health scan failed',
        status='failed',
        body='The health scan failed: {details}',
        variables=('details', 'status', 'time'),
        notify_type='failure'),

    'maintenance_completed': Event(
        label='Maintenance task completed',
        status='completed',
        body='{task} completed: {details}',
        variables=('task', 'details', 'status', 'time'),
        notify_type='success'),

    'maintenance_failed': Event(
        label='Maintenance task failed',
        status='failed',
        body='{task} failed: {details}',
        variables=('task', 'details', 'status', 'time'),
        notify_type='failure'),

    'share_created': Event(
        label='Share created',
        status='created',
        body='{share_owner} shared {share_entries} item(s): {share_url}',
        variables=('share_owner', 'share_description', 'share_url', 'share_entries', 'status', 'time')),

    'share_accessed': Event(
        label='Share accessed',
        status='accessed',
        body="{share_owner}'s share was opened ({visit_count} visit(s) so far): {share_url}",
        variables=('share_owner', 'share_description', 'share_url', 'visit_count', 'status', 'time'),
        options=(
            EventOption(
                key='first_visit_only',
                label='Only the first visit',
                default=True,
                help='Skips the notification when the share has already been opened before'),
        ),
        should_send=lambda options, v: not (options['first_visit_only'] and v.get('visit_count') != 1)),

    'storage_problem': Event(
        label='Storage problem',
        status='problem',
        body='{songs_missing} of {songs_sampled} sampled songs were not found under {music_root}. Is the drive mounted?',
        variables=('music_root', 'songs_sampled', 'songs_missing', 'status', 'time'),
        notify_type='failure',
        options=(
            EventOption(
                key='min_missing_percent',
                label='Minimum % of sampled songs missing',
                kind=int,
                default=50,
                min=1,
                max=100,
                help='Only send when at least this share of the checked files is missing'),
        ),
        should_send=lambda options, v: v.get('songs_sampled') and (
            100 * v.get('songs_missing', 0) / v['songs_sampled'] >= options['min_missing_percent'])),

    'server_started': Event(
        label='Server started',
        status='running',
        body='BeetstreamNext is running',
        variables=('status', 'time')),
}


## Read-only notifications (defined in config yaml)

CONFIG_NOTIFICATIONS = []


def load_config(raw: Any) -> None:
    """
    Load the yaml config `notifications:` block.
    """

    CONFIG_NOTIFICATIONS.clear()

    if not raw:
        return

    if not isinstance(raw, list):
        bsn_logger.warning("'notifications' in the config should be a list: ignoring it.")
        return

    for position, entry in enumerate(raw, start=1):
        if not isinstance(entry, dict):
            bsn_logger.warning(f'Config notification #{position} is not a mapping: skipped.')
            continue

        kind = EVENTS.get(str(entry.get('event', '')))
        urls = entry.get('urls', entry.get('url', []))

        try:
            _, title, body, urls = _validate(
                entry.get('event', ''),
                entry.get('title') or (kind.label if kind else ''),
                entry.get('body', kind.body if kind else ''),
                [urls] if isinstance(urls, str) else list(urls or []))
        except ValueError as e:
            bsn_logger.warning(f'Config notification #{position} skipped: {e}')
            continue

        CONFIG_NOTIFICATIONS.append({
            'id': -position,
            'source': 'config',
            'key': hashlib.sha256('\n'.join([entry['event'], *urls]).encode()).hexdigest(),
            'event': entry['event'],
            'title': title,
            'body': body,
            'urls': urls,
            'enabled': api_bool(entry.get('enabled', True)),
            'options': kind.clean_options(entry.get('options')),
        })


## Storage

def _encode_urls(urls: list[str]) -> tuple[str, int]:
    return encrypt_json(urls).decode(), 1


def _decode_urls(stored: str, encrypted: int) -> list[str]:
    try:
        urls = decrypt_json(stored) if encrypted else json.loads(stored)
    except InvalidToken:
        bsn_logger.warning('Could not decrypt notification URLs (BEETSTREAMNEXT_KEY changed?)')
        return []
    except ValueError:
        return []
    return [str(u) for u in urls]


def _decode_options(event: str, stored: str | None) -> dict[str, bool]:

    kind = EVENTS.get(event)
    if kind is None:
        return {}
    try:
        raw = json.loads(stored or '{}')
    except ValueError:
        raw = {}
    return kind.clean_options(raw if isinstance(raw, dict) else {})


def _row_to_notification(row) -> dict[str, Any]:
    return {
        'id': row['id'],
        'event': row['event'],
        'title': row['title'],
        'body': row['body'],
        'urls': _decode_urls(row['urls'], row['encrypted']),
        'enabled': bool(row['enabled']),
        'options': _decode_options(row['event'], row['options']),
        'source': 'db',
    }


def list_notifications(event: str | None = None) -> list[dict[str, Any]]:

    with database() as db:
        if event is None:
            rows = db.execute(
                """
                SELECT * FROM notifications 
                ORDER BY id
                """
            ).fetchall()

        else:
            rows = db.execute(
                """
                SELECT * FROM notifications 
                WHERE event = ? 
                ORDER BY id
                """, (event,)
            ).fetchall()

        overrides = dict(db.execute(
            """
            SELECT key, enabled FROM notification_overrides
            """
        ).fetchall())

    # UI toggle takes precedence over the `enabled` field in config
    config_items = [
        {**n, 'enabled': bool(overrides.get(n['key'], n['enabled']))}
        for n in CONFIG_NOTIFICATIONS if event in (None, n['event'])
    ]

    return [_row_to_notification(r) for r in rows] + config_items


def get_notification(notification_id: int) -> dict[str, Any] | None:

    with database() as db:
        row = db.execute(
            """
            SELECT * FROM notifications 
            WHERE id = ?
            """, (notification_id,)
        ).fetchone()

    return _row_to_notification(row) if row else None


def _validate(event: str, title: str, body: str, urls: list[str]) -> tuple[Event, str, str, list[str]]:

    kind = EVENTS.get(event)

    if kind is None:
        raise ValueError('Pick a notification type.')

    title = ' '.join((title or '').split())
    body = (body or '').strip()
    urls = [u.strip() for u in urls or [] if u and u.strip()]

    if not title:
        raise ValueError('A title is required.')

    if not urls:
        raise ValueError('Add at least one URL.')

    for url in urls:
        if '://' not in url:
            raise ValueError(f'"{url}" is not a full Apprise URL (should look like "json://host/path" or "discord://id/token").')

        if APPRISE:
            import apprise
            if not apprise.Apprise().add(url):
                raise ValueError(f'Apprise does not recognise "{url}".')

    return kind, title, body, urls


def add_notification(event: str, title: str, body: str, urls: list[str],
                     options: dict[str, Any] | None = None, enabled: bool = True) -> int:

    kind, title, body, urls = _validate(event, title, body, urls)
    stored, encrypted = _encode_urls(urls)

    with database() as db:
        cursor = db.execute(
            """
            INSERT INTO notifications (event, title, body, urls, encrypted, enabled, options)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (event, title, body, stored, encrypted, int(enabled), json.dumps(kind.clean_options(options)))
        )

    return cursor.lastrowid


def update_notification(notification_id: int, event: str, title: str, body: str, urls: list[str],
                        options: dict[str, Any] | None = None) -> bool:

    kind, title, body, urls = _validate(event, title, body, urls)
    stored, encrypted = _encode_urls(urls)

    with database() as db:
        cursor = db.execute(
            """
            UPDATE notifications SET event = ?, title = ?, body = ?, urls = ?, encrypted = ?, options = ?
            WHERE id = ?
            """, (event, title, body, stored, encrypted, json.dumps(kind.clean_options(options)), notification_id)
        )

    return cursor.rowcount > 0


def toggle_enabled(notification_id: int, enabled: bool) -> bool:

    if notification_id < 0:     # remembered in db, config file untouched
        config_item = next((n for n in CONFIG_NOTIFICATIONS if n['id'] == notification_id), None)

        if config_item is None:
            return False
        with database() as db:
            db.execute(
                """
                INSERT OR REPLACE INTO notification_overrides (key, enabled) VALUES (?, ?)
                """, (config_item['key'], int(enabled))
            )
        return True

    with database() as db:
        cursor = db.execute(
            """
            UPDATE notifications 
            SET enabled = ? 
            WHERE id = ?
            """, (int(enabled), notification_id)
        )

    return cursor.rowcount > 0


def delete_notification(notification_id: int) -> bool:

    with database() as db:
        cursor = db.execute(
            """
            DELETE FROM notifications 
            WHERE id = ?
            """, (notification_id,)
        )

    return cursor.rowcount > 0


## Services

@lru_cache(maxsize=1)
def list_services() -> list[dict[str, Any]]:
    """Services Apprise supports for the UI picker."""

    if not APPRISE:
        return []

    import apprise

    services = []
    for schema in apprise.Apprise().details()['schemas']:
        schemes = list(schema.get('secure_protocols') or ()) + list(schema.get('protocols') or ())
        if not schemes:
            continue
        templates = schema.get('details', {}).get('templates') or ()
        services.append({
            'name': str(schema['service_name']),
            'scheme': schemes[0],
            'schemes': schemes,
            'template': templates[0].replace('{schema}', schemes[0]) if templates else f'{schemes[0]}://',
            'docs': str(schema.get('setup_url') or schema.get('service_url') or ''),
        })

    return sorted(services, key=lambda s: s['name'].lower())


def service_names(urls: list[str]) -> list[str]:
    """Readable service name per URL scheme."""

    by_scheme = {scheme: s['name'] for s in list_services() for scheme in s['schemes']}
    schemes = dict.fromkeys(u.split('://', 1)[0].lower() for u in urls)

    return [by_scheme.get(scheme, scheme) for scheme in schemes]


## Sending

RE_VARIABLE = re.compile(r'\{(\w+)\}')


def render(notification: dict[str, Any], **variables: Any) -> tuple[str, str]:
    """
    Title and body from the notification's templates (unknown {variables} are kept as-is).
    """

    kind = EVENTS[notification['event']]
    values = {**dict.fromkeys(kind.variables, ''), 'status': kind.status}
    values.update({k: '' if v is None else v for k, v in variables.items() if k in kind.variables})

    def expand(template: str) -> str:
        return RE_VARIABLE.sub(lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), template)

    return expand(notification['title']), expand(notification['body'])


LOGO_URL = 'https://raw.githubusercontent.com/FlorentLM/BeetstreamNext/main/beetsplug/beetstreamnext/web/static/images/logo.png'


def _asset():
    """Apprise asset using the BSN logo."""

    import apprise
    return apprise.AppriseAsset(
        image_path_mask=str(app.config['IMAGES_PATH'] / 'logo.png'),    # for services that embed the image
        image_url_mask=LOGO_URL,                                        # for services that fetch it by URL
        image_url_logo=LOGO_URL
    )


def _send(url: str, title: str, body: str, notify_type: str) -> bool:

    import apprise
    client = apprise.Apprise(asset=_asset())
    if not client.add(url):
        return False

    return bool(client.notify(title=title, body=body, notify_type=notify_type))


def _send_all(urls: list[str], title: str, body: str, notify_type: str) -> int:
    """Send to every URL. Returns how many failed."""

    failed = 0
    for url in urls:
        try:
            if not _send(url, title, body, notify_type):
                failed += 1
        except Exception as e:
            bsn_logger.warning(f'Notification delivery errored: {e}')
            failed += 1

    return failed


def _dispatch(event: str, variables: dict[str, Any]) -> None:
    """Pipeline per saved notification: filter -> render -> send."""

    kind = EVENTS[event]

    try:
        with app.app_context():
            variables = {'time': time.strftime('%Y-%m-%d %H:%M:%S'), **variables}
            for item in list_notifications(event):
                if not item['enabled']:
                    continue

                if kind.should_send and not kind.should_send(item['options'], variables):
                    continue

                title, body = render(item, **variables)

                failed = _send_all(item['urls'], title, body, kind.notify_type)
                if failed:
                    bsn_logger.warning(f"Notification #{item['id']} ('{item['title']}'): "
                                       f"{failed} of {len(item['urls'])} URL(s) failed to deliver.")

    except Exception as e:
        bsn_logger.error(f"Notification dispatch for '{event}' failed: {e}")


def notify(event: str, **variables: Any) -> None:
    """
    Fire-and-forget: delivery happens on its own thread.
    No-op when apprise not installed.
    """
    if not APPRISE:
        return
    threading.Thread(target=_dispatch, args=(event, variables), name='notify', daemon=True).start()


def send_test(event: str, title: str, body: str, urls: list[str],
              options: dict[str, Any] | None = None) -> tuple[bool, str]:
    """
    Test send what's currently in the form (saved or not) with sample values, synchronously.
    Options are accepted but ignored: a test is never suppressed.
    """

    if not APPRISE:
        return False, 'Apprise is not installed.'

    try:
        kind, title, body, urls = _validate(event, title, body, urls)
        samples = kind.examples()
        samples['time'] = time.strftime('%Y-%m-%d %H:%M:%S')
        title, body = render({'event': event, 'title': title, 'body': body}, **samples)
    except ValueError as e:
        return False, str(e)

    failed = _send_all(urls, title, body, kind.notify_type)
    if not failed:
        return True, 'Test notification sent.' if len(urls) == 1 else f'Test notification sent to {len(urls)} URLs.'

    if failed == len(urls):
        return False, 'The service rejected the notification.' if len(urls) == 1 else 'No URL accepted the notification.'

    return False, f'{failed} of {len(urls)} URLs failed.'