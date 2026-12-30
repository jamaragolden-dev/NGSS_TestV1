# SoulSync plugin for Nightingale

This plugin searches SoulSync's Spotify catalog and adds a selected track to
SoulSync's wishlist. It waits for the track to appear in the SoulSync library,
copies or converts the shared file into Nightingale's cache, and Nightingale
then analyzes it like other plugin results.

## Install and configure

1. In Nightingale, open **Settings → Plugins** and choose the
   `plugin-template/soul-sync` folder from this repository.
2. In SoulSync, create an admin API key in **Settings → System → API**.
   SoulSync's `/api/v1/` endpoints require an admin API key for this workflow.
   The key is stored using Nightingale's encrypted plugin-secret storage.
3. Configure the plugin:
   - **SoulSync URL**: the URL Nightingale can reach, such as
     `http://soulsync:8008` on a shared Docker network.
   - **SoulSync API key**: the key created above.
   - **Cached audio format**: FLAC by default; MP3 is also available.
4. Make SoulSync's music folder available to the Nightingale container with
   read access. For Unraid, map the same host music share into both containers
   at the same container path (for example, `/music`). Nightingale also needs
   write access to its own app-data/cache folder.
5. Set both **SoulSync music path prefix** and **Nightingale music path prefix**
   to absolute paths. If both containers mount the share at `/music`, set both
   to `/music`. If the paths differ, map SoulSync's reported path to
   Nightingale's mount (for example, `/app/music` to `/music`).

Use the library search bar as usual. Remote matches appear under **Online
results**. Selecting a result's analyze action asks SoulSync to acquire it,
then imports it into Nightingale for karaoke analysis.

This plugin uses SoulSync's `POST /api/v1/search/tracks`,
`POST /api/v1/wishlist`, `POST /api/v1/wishlist/process`,
`GET /api/v1/downloads`, and `GET /api/v1/library/tracks` endpoints. Spotify
catalog search must be available in the SoulSync instance. Downloads remain
subject to the SoulSync server's configured sources, permissions, and rights.

## Testing

Run the plugin contract checks with:

```sh
python plugin-template/soul-sync/test_plugin.py
```
