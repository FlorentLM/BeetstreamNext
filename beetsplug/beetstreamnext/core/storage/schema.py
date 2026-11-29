from __future__ import annotations

import sqlite3
import flask

from beetsplug.beetstreamnext.constants import DB_BUSY_TIMEOUT_MS
from beetsplug.beetstreamnext.core.storage.encryption import get_key_hash
from beetsplug.beetstreamnext.core.storage.migrations import apply_db_migrations
from beetsplug.beetstreamnext.core.accounts.user_schema import users_table_sql


# Columns containing Fernet ciphertext
ENCRYPTED_COLUMNS = (
    # (table, column, flag)
    ('settings', 'value', 'encrypted'),
    ('notifications', 'urls', 'encrypted'),
    ('app_passwords', 'secret_encrypted', None),    # every non-NULL value is encrypted
    ('user_connections', 'credentials_encrypted', None),
    ('user_totp', 'secret_encrypted', None),
)


def initialise_db() -> None:
    conn = sqlite3.connect(flask.current_app.config['BSN_DB_PATH'])
    cur = conn.cursor()

    cur.execute(f"PRAGMA busy_timeout = {int(DB_BUSY_TIMEOUT_MS)};")
    cur.execute("PRAGMA journal_mode = WAL;")
    cur.execute("PRAGMA synchronous = NORMAL;")
    cur.execute("PRAGMA foreign_keys = ON;")

    # Metadata table for version tracking
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS db_metadata (key TEXT PRIMARY KEY, value TEXT)
        """
    )

    apply_db_migrations(cur)

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS encryption (
            key TEXT PRIMARY KEY,
            value TEXT
        )
        """
    )

    existing = cur.execute(
        """
        SELECT value FROM encryption WHERE key = 'key_hash'
        """
    ).fetchone()

    if existing is None:
        cur.execute(
            """
            INSERT INTO encryption (key, value) VALUES ('key_hash', ?)
            """, (get_key_hash(),),
        )

    elif existing[0] != get_key_hash():
        conn.close()
        raise RuntimeError(
            'BEETSTREAMNEXT_KEY has changed since the database was initialised. '
            'Stored secrets are unrecoverable with the current key.\n'
            f'Restore the original key, or delete the database '
            f"(`{flask.current_app.config['BSN_DB_PATH']}`) and run initial setup again."
        )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS settings
        (
            key        TEXT PRIMARY KEY,
            value      TEXT,
            encrypted  INTEGER NOT NULL DEFAULT 0,
            updated_at REAL    NOT NULL DEFAULT (unixepoch())
        )
        """
    )

    cur.execute(users_table_sql())

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS app_passwords
        (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            username         TEXT NOT NULL,
            name             TEXT NOT NULL,
            secret_encrypted BLOB,             -- migrated rows that were apiKey-only can be NULL
            api_key_hash     TEXT UNIQUE,      -- sha256 of the secret
            role             TEXT NOT NULL DEFAULT 'readonly' CHECK (role IN ('full', 'readonly')),
            created          REAL NOT NULL DEFAULT (unixepoch()),
            last_used        REAL,
            last_ip          TEXT,
            expires_at       REAL,
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE
        )
        """
    )
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_app_passwords_username ON app_passwords (username)""")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS web_sessions
        (
            id         TEXT PRIMARY KEY,   -- SHA-256 of the session id from the browser's cookie
            username   TEXT NOT NULL,
            created    REAL NOT NULL,
            last_seen  REAL NOT NULL,
            ip         TEXT,
            user_agent TEXT,
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE
        )
        """
    )
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_web_sessions_username ON web_sessions (username)""")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS user_totp
        (
            username         TEXT PRIMARY KEY,
            secret_encrypted BLOB NOT NULL,              -- Fernet encrypted base32 secret
            enabled          INTEGER NOT NULL DEFAULT 0, -- 0 = enrolment started but not yet confirmed 
            last_step        INTEGER,                    -- last accepted time step (replay protection)
            created          REAL NOT NULL DEFAULT (unixepoch()),
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS totp_recovery_codes
        (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            username  TEXT NOT NULL,
            code_hash TEXT NOT NULL,   -- sha256 of code (deleted when used)
            FOREIGN KEY (username) REFERENCES user_totp (username) ON DELETE CASCADE
        )
        """
    )
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_totp_recovery_username ON totp_recovery_codes (username)""")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS likes
        (
            username   TEXT    NOT NULL,
            item_id    TEXT    NOT NULL, -- subsonic ID (can be anything, sg-1, al-2, ar-xxx, etc)
            starred_at REAL    NOT NULL DEFAULT (unixepoch()),
            PRIMARY KEY (username, item_id),
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS dislikes
        (
            username    TEXT    NOT NULL,
            item_id     TEXT    NOT NULL, -- subsonic ID (song, album or artist), mutually exclusive with likes
            disliked_at REAL    NOT NULL DEFAULT (unixepoch()),
            PRIMARY KEY (username, item_id),
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS user_changes
        (
            username   TEXT NOT NULL,
            kind       TEXT NOT NULL,
            changed_at REAL NOT NULL,
            PRIMARY KEY (username, kind),
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS bookmarks
        (
            username TEXT NOT NULL,
            song_id  TEXT NOT NULL, -- subsonic song or podcast episode ID (sg-m-xxx, sg-h-xxx, legacy sg-<row id>, or pe-<row id>)
            position REAL NOT NULL DEFAULT 0, -- playback offset (milliseconds)
            comment  TEXT,
            created  REAL NOT NULL DEFAULT (unixepoch()),
            changed  REAL NOT NULL DEFAULT (unixepoch()),
            PRIMARY KEY (username, song_id),
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS ratings
        (
            username  TEXT    NOT NULL,
            item_id   TEXT    NOT NULL, -- subsonic ID (can be anything, sg-1, al-2, ar-xxx, etc)
            rating    INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
            rated_at  REAL    NOT NULL DEFAULT (unixepoch()),
            PRIMARY KEY (username, item_id),
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS pinned_import_paths (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            path TEXT NOT NULL UNIQUE,
            incremental INTEGER NOT NULL DEFAULT 1,
            watch INTEGER NOT NULL DEFAULT 0,
            last_triggered REAL
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS import_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            run_path TEXT NOT NULL,        -- folder the import was started on
            outcome TEXT NOT NULL,         -- imported or skipped
            cause TEXT,                    -- why skipped (user, no_candidates, weak_match, duplicate, cataloghint)
            reason TEXT,
            artist TEXT NOT NULL DEFAULT '',
            album TEXT NOT NULL DEFAULT '',
            path TEXT NOT NULL,            -- album subfolder
            tracks INTEGER,
            mb_albumid TEXT,               -- matched release, in 'data_source'
            data_source TEXT,              -- MusicBrainz, Deezer, Spotify, etc
            album_id INTEGER,              -- beets album ID after import
            dest_path TEXT,                -- album folder after import
            file_op TEXT,                  -- move, copy, link, hardlink, reflink
            wrote_tags INTEGER             -- whether beets wrote tags to the files
        )
        """
    )
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_import_history_ts ON import_history (ts DESC)""")
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_import_history_path ON import_history (path)""")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS notification_overrides (
            key TEXT PRIMARY KEY,       -- hash of a config-defined notification's event + URLs
            enabled INTEGER NOT NULL
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event TEXT NOT NULL,           -- event type
            title TEXT NOT NULL,           -- templates with {variables} expanded
            body TEXT NOT NULL,
            urls TEXT NOT NULL,            -- JSON list of Apprise URLs, Fernet-encrypted when a key is available
            encrypted INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 1,
            options TEXT NOT NULL DEFAULT '{}'  -- JSON obj of event-specific options
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS internet_radio_stations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            stream_url TEXT NOT NULL,
            homepage_url TEXT,
            image BLOB,
            image_mtime REAL,
            owner TEXT REFERENCES users (username) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS artist_images (
            artist_key  TEXT PRIMARY KEY, -- the artist's Subsonic ID (IDs.encode_artist: mbid if known, else name)
            name        TEXT NOT NULL,
            image       BLOB,
            source      TEXT NOT NULL DEFAULT 'manual',  -- manual / deezer / none
            uploaded_at REAL,
            matched_name TEXT,  -- Deezer candidate that matched
            checked_at  REAL
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS podcast_channels
        (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            url           TEXT NOT NULL UNIQUE,
            title         TEXT,
            description   TEXT,
            image         BLOB,
            image_url     TEXT,
            status        TEXT NOT NULL DEFAULT 'new', -- new/downloading/completed/error/deleted/skipped (PodcastStatus)
            error_message TEXT,
            created       REAL NOT NULL DEFAULT (unixepoch())
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS podcast_episodes
        (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_id    INTEGER NOT NULL,
            guid          TEXT NOT NULL, -- feed <guid> (or link/title fallback), unique per channel
            title         TEXT,
            description   TEXT,
            publish_date  REAL,
            audio_url     TEXT,
            duration      REAL,   -- seconds
            file_path     TEXT,   -- absolute local path once downloaded
            file_size     INTEGER,
            status        TEXT NOT NULL DEFAULT 'new', -- new/downloading/completed/error/deleted/skipped (PodcastStatus)
            error_message TEXT,
            created       REAL NOT NULL DEFAULT (unixepoch()),
            UNIQUE (channel_id, guid),
            FOREIGN KEY (channel_id) REFERENCES podcast_channels (id) ON DELETE CASCADE
        )
        """
    )

    cur.execute("""CREATE INDEX IF NOT EXISTS idx_podcast_episodes_channel ON podcast_episodes(channel_id);""")
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_podcast_episodes_publish ON podcast_episodes(publish_date);""")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS podcast_subscriptions
        (
            username      TEXT NOT NULL,
            channel_id    INTEGER NOT NULL,
            subscribed_at REAL NOT NULL DEFAULT (unixepoch()),
            PRIMARY KEY (username, channel_id),
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE,
            FOREIGN KEY (channel_id) REFERENCES podcast_channels (id) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        -- one row = username wants episode_id kept on disk
        CREATE TABLE IF NOT EXISTS podcast_episode_downloads
        (
            username     TEXT NOT NULL,
            episode_id   INTEGER NOT NULL,
            requested_at REAL NOT NULL DEFAULT (unixepoch()),
            PRIMARY KEY (username, episode_id),
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE,
            FOREIGN KEY (episode_id) REFERENCES podcast_episodes (id) ON DELETE CASCADE
        )
        """
    )

    cur.execute("""CREATE INDEX IF NOT EXISTS idx_podcast_subscriptions_channel ON podcast_subscriptions(channel_id);""")
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_podcast_episode_downloads_episode ON podcast_episode_downloads(episode_id);""")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS shares
        (
            id          TEXT PRIMARY KEY,
            username    TEXT NOT NULL,
            description TEXT,
            expires     REAL,
            created     REAL NOT NULL DEFAULT (unixepoch()),
            visit_count INTEGER       DEFAULT 0,
            max_downloads    INTEGER,           -- NULL = unlimited
            download_count   INTEGER NOT NULL DEFAULT 0,
            password_hash    TEXT,              -- NULL = public
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS share_entries
        (
            share_id TEXT NOT NULL,
            item_id  TEXT NOT NULL, -- sg-xxx or al-xxx
            FOREIGN KEY (share_id) REFERENCES shares (id) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS playlists
        (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            owner   TEXT REFERENCES users (username) ON DELETE CASCADE, -- NULL if no known user
            name    TEXT NOT NULL,
            comment TEXT NOT NULL DEFAULT '',
            public  INTEGER NOT NULL DEFAULT 0,
            created REAL NOT NULL DEFAULT (unixepoch()),
            changed REAL NOT NULL DEFAULT (unixepoch()),
            version INTEGER NOT NULL DEFAULT 1,
            source       TEXT UNIQUE, -- corresponding m3u file
            source_mtime REAL,
            readonly     INTEGER NOT NULL DEFAULT 0,
            exported     TEXT -- last m3u file written
        )
        """
    )

    cur.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_playlists_name
        ON playlists (COALESCE(owner, ''), name COLLATE NOCASE)
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS playlist_tracks
        (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            playlist_id INTEGER NOT NULL,
            position    INTEGER NOT NULL,
            song_id     TEXT,  -- NULL if it never resolved
            path        TEXT,  -- fallback for if song_id stops resolving
            label       TEXT,
            duration    INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (playlist_id) REFERENCES playlists (id) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS play_queue
        (
            username   TEXT PRIMARY KEY,
            current    TEXT,           -- subsonic song ID currently queued up
            position   REAL DEFAULT 0, -- offset in the song (ms)
            changed    REAL,           -- last save timestamp
            changed_by TEXT,           -- Subsonic client name that saved the queue
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS play_queue_entries
        (
            username TEXT    NOT NULL,
            position INTEGER NOT NULL,
            song_id  TEXT    NOT NULL, -- subsonic song ID
            PRIMARY KEY (username, position),
            FOREIGN KEY (username) REFERENCES play_queue (username) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS play_stats
        (
            username    TEXT NOT NULL,
            song_id     TEXT NOT NULL, -- subsonic song ID
            play_count  INTEGER NOT NULL DEFAULT 0,
            last_played REAL, -- timestamp of most recent play
            PRIMARY KEY (username, song_id),
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS play_history
        (
            username  TEXT NOT NULL,
            song_id   TEXT NOT NULL,                 -- Subsonic song ID
            played_at REAL NOT NULL,
            source    TEXT NOT NULL DEFAULT 'local', -- 'local', or service it was imported from
            PRIMARY KEY (username, song_id, played_at),
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        -- one row per (song, check kind): a background health scan's findings for a song.
        CREATE TABLE IF NOT EXISTS song_checks
        (
            song_id    TEXT    NOT NULL, -- subsonic song id
            kind       TEXT    NOT NULL, -- for example 'decode_errors'
            mtime      REAL    NOT NULL, -- source file's mtime as of last check
            ok         INTEGER NOT NULL, -- 1 = passed, 0 = flagged
            detail     TEXT,             -- short note
            checked_at REAL    NOT NULL DEFAULT (unixepoch()),
            PRIMARY KEY (song_id, kind)
        )
        """
    )

    cur.execute("""CREATE INDEX IF NOT EXISTS idx_song_checks_kind ON song_checks(kind);""")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS now_playing
        (
            username      TEXT PRIMARY KEY,
            item_id       TEXT NOT NULL,
            started_at    REAL NOT NULL,
            player_name   TEXT NOT NULL DEFAULT '',
            position_ms   INTEGER DEFAULT 0,
            state         TEXT DEFAULT 'stopped',
            playback_rate REAL DEFAULT 1.0,
            scrobbled     INTEGER DEFAULT 0,  -- flag to prevent double scrobbles
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        -- a user's account on an external service (scrobbling, and later playlist export)
        CREATE TABLE IF NOT EXISTS user_connections
        (
            username              TEXT NOT NULL,
            service               TEXT NOT NULL,   -- 'listenbrainz' etc
            credentials_encrypted BLOB NOT NULL,   -- Fernet-encrypted JSON
            display_name          TEXT,            -- account name on the remote service
            created               REAL NOT NULL DEFAULT (unixepoch()),
            last_ok               REAL,            -- last successful call
            last_error            TEXT,            -- NULL = healthy, otherwise says why the connection is broken
            enabled               INTEGER NOT NULL DEFAULT 1,   -- user switch: 0 = keep connection but send nothing
            push_feedback         INTEGER NOT NULL DEFAULT 0,   -- whether to send song likes and dislikes
            PRIMARY KEY (username, service),
            FOREIGN KEY (username) REFERENCES users (username) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        -- listens waiting to be delivered
        CREATE TABLE IF NOT EXISTS scrobble_queue
        (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            username     TEXT NOT NULL,
            service      TEXT NOT NULL,
            kind         TEXT NOT NULL DEFAULT 'listen',    -- 'listen' or 'feedback' (a like or dislike)
            payload_json TEXT NOT NULL,                     -- service-agnostic track dict
            played_at    REAL NOT NULL,
            FOREIGN KEY (username, service) REFERENCES user_connections (username, service) ON DELETE CASCADE
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS chat_messages
        (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,   -- voluntarily not Foreign-Keyed to users
            time     REAL NOT NULL,   -- timestamp in ms
            message  TEXT NOT NULL
        )
        """
    )

    cur.execute("""CREATE INDEX IF NOT EXISTS idx_chat_time ON chat_messages (time);""")

    # ephemeral: clears on startup
    cur.execute("""DELETE FROM now_playing""")

    # Indices for per-user queries (most common accesses)
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_likes_username        ON likes(username);""")
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_dislikes_username     ON dislikes(username);""")
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_play_stats_username   ON play_stats(username);""")
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_play_history_user_time ON play_history(username, played_at);""")
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_bookmarks_username    ON bookmarks(username);""")
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_ratings_username      ON ratings(username);""")
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_play_queue_username   ON play_queue_entries(username);""")
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_playlist_tracks_pos   ON playlist_tracks(playlist_id, position);""")

    # These are or JOIN queries in albums (starred, frequent, highest sort)
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_likes_item_id         ON likes(item_id);""")
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_ratings_item_id       ON ratings(item_id);""")
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_play_stats_song_id    ON play_stats(song_id);""")
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_play_history_song_id  ON play_history(song_id);""")

    conn.commit()
    conn.close()
