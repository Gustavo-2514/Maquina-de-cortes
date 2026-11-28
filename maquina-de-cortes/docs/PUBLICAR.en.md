# Publishing straight to social networks

[Português](PUBLICAR.md) · **English**

Máquina de Cortes uploads a clip's final MP4 straight to your channel, with the title, description and hashtags from
the **Posting pack**. Everything stays on your computer: credentials and account access are stored in
`data/social.json` (mode 600), and the video goes from your PC straight to the network's API.

| Network | Status |
|---|---|
| YouTube Shorts | ✅ Ready |
| TikTok | ✅ Ready (draft and direct post): see [TikTok](#tiktok) |
| Instagram Reels | Not planned yet |

## YouTube Shorts

### 1. Create the Google credentials (once, ~5 min, free)

1. Open the [Google Cloud Console](https://console.cloud.google.com/projectcreate) and create a project.
2. In **APIs & Services → Library**, find **YouTube Data API v3** and click **Enable**.
3. In **Google Auth Platform** (formerly "OAuth consent screen"):
   - **Branding**: app name and your email.
   - **Audience**: **External**, then click **Publish app** (status "In production"). In "Testing" Google drops
     the connection every **7 days** and you'd have to reconnect.
   - Google doesn't require verification for personal use. When connecting it shows "Google hasn't verified this
     app": click **Advanced → Go to … (unsafe)**. It's your own app, so it's safe.
4. In **Clients → Create client**, pick **Desktop app** and click **Create**. Download the **JSON**.
   With a Desktop app client there's no redirect URI to register: Google accepts any port on `127.0.0.1`. If you
   use "Web application" instead, register the address shown in Settings
   (`http://127.0.0.1:8000/api/social/youtube/callback`).

### 2. Connect the channel

1. **Settings → Social networks → YouTube Shorts**: paste the JSON (or Client ID + Client secret) and click **Save**.
2. Click **Connect channel**, pick the account and **tick every permission**.
3. You land back in Settings with the channel name and a **Connected** badge.

### 3. Publish

On a **rendered** clip, click **Post**. At the bottom of the panel, pick the visibility and click
**Publish to YouTube**. The upload goes to the **Queue** with real progress. You can cancel it, and if the app
closes mid-upload, it resumes where it stopped. When it finishes, the video link appears.

Title = the **Shorts** tab title (or the clip title, max 100 characters). Description = Shorts description +
hashtags + `#Shorts`. Tags = Shorts hashtags. Language = the detected transcript language. Category: People & Blogs.
Not made for kids. Clips up to 3 minutes in 9:16 become Shorts automatically.

### YouTube limits (important)

- **Videos stay private until the API audit.** Every video uploaded by an unaudited Google Cloud project is locked
  as **private**, even when you choose "Public". Change the visibility in [YouTube Studio](https://studio.youtube.com)
  after the upload. The [audit](https://support.google.com/youtube/contact/yt_api_form) is free: describe it as a
  personal tool to upload your own videos. Once it's approved, the visibility you pick in the app takes effect.
- **Quota: about 6 uploads a day.** Projects get 10,000 units per day and each upload costs ~1,600. The quota resets
  at midnight Pacific time. The same form lets you request more quota.
- **Custom thumbnails**: the API can't change a Short's thumbnail. Use the pack's cover in the YouTube app.

### Internals

- `backend/app/services/youtube.py`: OAuth (PKCE, loopback), token refresh, metadata, and a resumable upload in
  8 MB chunks that retries temporary errors (500/502/503/504 and dropped connections) and resumes the session.
  Uses `httpx` only, no Google SDK.
- `backend/app/services/social_store.py`: `data/social.json`, written atomically and shared by the API and the worker.
- `backend/app/api/social.py`: accounts, credentials, connect, callback, disconnect and `POST /api/clips/{id}/publish`.
- `backend/app/worker/publish.py`: the `publish` job (light slot, no GPU). The result is stored in `Clip.publish_json`.

<a id="tiktok"></a>
## TikTok

Two modes, chosen per upload:

| Mode | How it works | Without TikTok's audit |
|---|---|---|
| **Draft** (recommended) | The video lands in the **TikTok app's notifications**; you add sound/caption and post from your phone. The pack caption is copied to the clipboard. | ✅ Works (max 5 pending drafts per 24 h) |
| **Direct post** | Posts with the caption, visibility and interactions chosen in the app. | ⚠️ Only with a **private** account, visible to "Only me" |

### 1. Create the app on TikTok for Developers (once, ~10 min, free)

1. On [developers.tiktok.com](https://developers.tiktok.com/apps), **Connect an app** (platform: **Desktop**). It
   asks for terms and privacy policy URLs; simple pages (e.g. GitHub Pages) are enough for personal use.
2. **Products**: add **Login Kit** and **Content Posting API**. Turn on **Direct Post** if you want direct posting.
3. **Scopes**: `user.info.basic`, `video.upload` and `video.publish`.
4. **Login Kit → Redirect URI** (Desktop): register **exactly** the address shown in Settings → Social networks →
   TikTok: `http://127.0.0.1:8000/api/social/tiktok/callback` (with your port if you changed `MDC_PORT`).
5. To use the app before its review, open **Sandbox**, add your account as a **Target user** and use the sandbox
   Client key/secret. Or submit the app for review.
6. Copy the **Client key** and **Client secret**.

### 2. Connect and send

In **Settings → Social networks → TikTok**, paste the key and secret, then **Save** and **Connect account**. Keep
every permission on. On a rendered clip, **Post → Send to TikTok**:
- **Draft**: click **Send draft**, then open the TikTok app's notifications.
- **Direct post**: the app queries the account and shows its name, allowed visibilities and interactions. As TikTok
  requires, the visibility has no default, interactions start off, and you get the commercial content disclosure
  and the music usage confirmation. The cover uses the pack's chosen frame.

TikTok may take a few minutes to process the video. The status shows on the clip, and ↻ refreshes it.

### TikTok limits

- **Unaudited apps**: direct posting only works with a private account, and posts are "Only me". Drafts aren't
  restricted. TikTok audits apps meant for the public, not personal tools, so **Draft** is the recommended path.
- About 15 posts per day per account across all apps; 6 uploads per minute; 5 pending drafts per 24 h.
- 23–60 fps, up to 10 min (accounts may have a lower limit; the app checks).

### Internals

- `backend/app/services/tiktok.py`: desktop OAuth (PKCE with a **hex** SHA-256 challenge, as TikTok requires),
  token refresh (the refresh token rotates on every refresh and the new one is saved), `creator_info`,
  `FILE_UPLOAD` (one chunk up to 64 MB, otherwise 10 MB chunks with the last one taking the remainder), 5xx retries,
  and `status/fetch` polling.
- The `publish` job with `platform: "tiktok"` waits up to 5 min for a final status. ↻ calls
  `POST /api/clips/{id}/publish/tiktok/refresh`. The `upload_url` lasts 1 h, so an interrupted upload starts over.
