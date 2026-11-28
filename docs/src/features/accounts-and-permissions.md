# Accounts, permissions & chat

## Authentication

Both authentication schemes from the Subsonic/OpenSubsonic spec are supported:

- **API-key authentication**: This scheme is always supported and is the recommended one. See [app passwords](./app-passwords.md).

- **Legacy MD5-token / cleartext password authentication**: For older clients. Can be enabled server-wide via [`legacy_auth`](../configuration.md#server--network) if you need it. It only accepts [app passwords](./app-passwords.md) created with _Usable as a password_.

> [!IMPORTANT]
> Subsonic clients need an [app password](./app-passwords.md): the account password is only for the Web UI.

### Two-factor authentication

Web UI sign-ins can also ask for a code from an authenticator app (Aegis, 2FAS, Google Authenticator, 1Password, etc).

> [!NOTE]
> 2FA only covers the Web UI. Subsonic clients must use [app passwords](./app-passwords.md).

## Multi-user system

Every user account has their own bookmarks, ratings, favorites, play statistics, play queues, and internet radio stations, all synced across whatever devices/clients they use.

**BeetstreamNext** stores this data separately from your Beets library, since Beets itself has no concept of multi-user data.

_You can_, however, have one user's likes/ratings persist inside the Beets library so they survive outside BeetstreamNext and are visible to other Beets plugins/tools: set `ratings_writeback_user` to that username.

## User roles

Users permissions are [as defined](https://opensubsonic.netlify.app/docs/responses/user/) by the OpenSubsonic/Subsonic spec's _roles_. These roles can be set from the admin panel's **Users** tab (or `--update-user`/`update-user` on the CLI):

| Role       | Default | Allows                                                                                               |
|------------|---------|------------------------------------------------------------------------------------------------------|
| Admin      | off     | Full access to the admin panel and all settings                                                      |
| Settings   | on      | Changing their own personal settings and password                                                    |
| Stream     | on      | Playing files                                                                                        |
| Download   | off     | Downloading files                                                                                    |
| Playlists  | on      | Creating and deleting their own playlists                                                            |
| Comments   | on      | Creating and editing comments and ratings                                                            |
| Podcasts   | off     | Managing their own podcast subscriptions                                                             |
| Sharing    | off     | Generating public shares (see [Sharing](public-shares.md))                                           |
| Jukebox    | off     | Controlling jukebox-mode playback (see [Jukebox](./jukebox.md))                                      |
| Scrobbling | on      | Keeping track of what they listen on BeetstreamNext (and/or sending to extrernal scrobbling account) |

A new user account starts with the defaults above unless overridden at creation.

> [!NOTE]
> A few roles from the spec (`coverArtRole`, `uploadRole`, `videoConversionRole`) are exposed for client/spec compatibility but do currently nothing in **BeetstreamNext**.

## User account page

Users with the **Settings** role can sign in at `/login`, and can manage their avatar, email, password, [streaming bitrate limit](./streaming.md#per-user-bitrate-limit), [app passwords](./app-passwords.md), and internet radio stations, and (if they are allowed) their public shares and podcast subscriptions.

> [!IMPORTANT]
> Admins who sign in on a listener without the `admin` scope (see [`admin_hosts`](../configuration.md#admin_hosts) and [`admin_port`](../configuration.md#admin_port)) see the non-admin view of their account.

## Chat

BeetstreamNext implements the standard Subsonic chat endpoints (`getChatMessages`/`addChatMessage`). Any client with a chat feature can use it as a simple message board.

In addition, you can post server announcements from the admin panel, and edit or delete any user's chat message for moderation. See [Web UI usage](../usage/webui.md#chat-moderation).

---

See the [configuration reference](../configuration.md) for any of the settings mentioned here.
