<p align="center">
  <img width="220" src="web/assets/favicon.ico" alt="Unified-Chat Logo">
</p>

<h1 align="center">Unified Chat LITE</h1>

<p align="center">
  <strong>Your multistream chat, finally in one place. 🎯</strong><br>
  One unified chat for Twitch, YouTube, Kick & Tiktok in a single clean feed.
</p><br>
<p align="center">
  👉<a href="https://unified-chat.com/">Try it here</a>
</p>
<p align="center">
  <a href="https://status.kimsec.net/api/badge/16/uptime/30d?labelSuffix=d">
  <img src="https://status.kimsec.net/api/badge/16/uptime/30d?labelSuffix=d" alt="Uptime status"></a>
</p>
<br>
<p align="center" width="100%">
<a href="https://www.buymeacoffee.com/kimsec">
<img src="https://img.buymeacoffee.com/button-api/?text=Buy%20me%20a%20coffee&amp;emoji=%E2%98%95&amp;slug=kimsec&amp;button_colour=FFDD00&amp;font_colour=000000&amp;font_family=Inter&amp;outline_colour=000000&amp;coffee_colour=ffffff" alt="Buy Me A Coffee"></a></p>

---

Zero-setup, read-only multistream chat viewer — a simplified spin-off of
[kimsec/unified-chat](https://github.com/kimsec/unified-chat) with no OAuth,
no per-user hosting and no moderation/sending.

Open [unified-chat.com](https://unified-chat.com/), type up to four usernames
(Twitch / Kick / YouTube / TikTok) and watch the aggregated chat. Channels are
shareable as links: `https://unified-chat.com/?twitch=channelname&kick=channelname`.

## Features

- **Unified feed** — up to four chats in one view, with per-platform filters,
  timestamps and clickable links/emotes. Messages that @-mention a connected
  channel are highlighted.
- **7TV / BTTV / FFZ emotes** — third-party emotes render automatically in
  Twitch chats (7TV in Kick chats too), no browser extension needed.
- **Twitch chat GIFs** — GIFs sent in Twitch chat show as images.
- **Twitch badges** — broadcaster, mod, VIP, sub and more, using Twitch's own
  badge art.
- **Expand** — one click fills the window with the chat; ✕ or Esc brings the
  page back. The state lives in the URL (`?expand=1`), so a bookmark or shared
  link opens straight into it.
- **First message** — someone's first message ever in a Twitch channel is marked.
- **TikTok questions** — Q&A questions from viewers show in chat as "Question: …".
- **User menu** — click a name to see that user's recent messages, open their
  profile, highlight or hide them. Kept only in your browser; undo under Settings.
- **Combined viewers** — a badge sums the live viewers of every connected
  stream; hover for the per-platform split, also shown under Connector Status.
- **Stream player** — press ▶ Watch to see Twitch, Kick or YouTube (once live)
  with the chat. Starts muted; platform icons switch source.
- **Cinema mode** — video on the left, chat on the right, on true black. Drag
  the divider to resize the chat. Wide screens only, elsewhere the video sits
  above the chat.
- **Fullscreen** — ⛶ shows video and chat together, in any layout. Not
  available on iPhone; add the site to the home screen instead.
- **Stays awake** — the screen doesn't turn off while you watch or, on phones,
  read the expanded chat.
- **Alert sounds** — paste your StreamElements/Streamlabs alert overlay URLs
  under Settings → Alerts and they play in the expanded chat. Stored
  only in your browser, never on the server.
- **OBS overlay** — use `/overlay?twitch=channelname` as a transparent
  browser source with auto-fading messages (see parameters below).
- **Event notices** — subs, resubs, gift subs, raids, cheers with animated
  cheermotes, bits Power-ups and Hype Chats (Twitch), subs/gift subs/hosts/Kicks
  gifts (Kick), Super
  Chats/Stickers, gifts and memberships (YouTube) render with a highlight border.
- **Hype Train** — a live progress bar (level + %) appears when a Twitch hype
  train is rolling, and fades out when it ends.
- **Shared chat** — in Twitch dual streams, messages from the partner's chat
  show that streamer's avatar.
- **Installable (PWA)** — install as an app from the browser's address bar;
  it opens with your last used channels.
- **Efficient** — the server keeps one upstream connection per unique channel
  (not per viewer) and fans out through an internal WebSocket hub.

## Settings

All toggles live in the sidebar and are stored locally in the browser:

| Setting | Default | Does |
|---|---|---|
| Platform | on | platform icon in front of each message |
| User badges | on | Twitch badges (mod, sub, VIP...) |
| 7TV/BTTV/FFZ emotes | on | third-party emotes in Twitch and Kick chats |
| Highlight mentions | on | highlight messages @-mentioning a connected channel |
| Group repeats | off | the same message within 10 s becomes one line with a counter, whoever wrote it |
| 24-hour clock | on | 24h vs 12h timestamps |
| OLED black | off | true black background instead of dark blue |
| Text size | 16 px | chat text size |
| Alert sounds | – | alert overlay URLs whose sounds play in the expanded chat |

## OBS overlay parameters

Append to the overlay link, e.g.
`/overlay?twitch=channelname&fade=90&size=18&max=8`:

| Parameter | Default | Does |
|---|---|---|
| `fade=<s>` | 60 | seconds before a message fades out; `0` = never fade |
| `size=<px>` | – | text size |
| `align=right` | left | right-align messages |
| `max=<n>` | 200 | max messages on screen |
| `icons=0` | on | hide platform icons |

## Privacy

This service stores **no data** — it is a pure pass-through proxy:

- Chat messages live only in memory: a rolling buffer of the last ~100
  messages per channel (so new viewers get instant history) plus what each
  browser holds on screen. Nothing is written to disk, no database, and a
  restart wipes everything.
- With the recommended flags (`--no-access-log --log-level warning`) the
  server logs no requests, no IP addresses and no watched channels.
- The browser's localStorage keeps only the visitor's own settings (channel
  names, toggles) — locally, on their machine, never sent anywhere.


## Self-hosting

### Docker (recommended)

Save this as `docker-compose.yml`:

```yaml
services:
  unified-chat-lite:
    image: kim3k/unified-chat-lite:latest
    container_name: unified-chat-lite
    restart: unless-stopped
    ports:
      - "8100:8000"
    environment:
      - ANNOUNCE_TOKEN=${ANNOUNCE_TOKEN:-}
      - SIGN_API_KEY=${SIGN_API_KEY:-}
```
Run `docker compose up -d`

Both variables are optional. Put them in a `.env` file next to `docker-compose.yml`, then run `docker compose up -d` again.

### Announcement banner (optional)

Push a site-wide banner (e.g. "The app is updating in a moment — please refresh in a few seconds") without restarting. Off by default; mainly useful when hosting for other people.

To enable, set `ANNOUNCE_TOKEN=<openssl rand -hex 32>` in `.env`.

Usage, from the machine running Docker (or your public domain — the token is the gate):

```bash
curl -X POST http://localhost:8100/announce \
  -H "content-type: application/json" \
  -d '{"token":"<your token>","text":"Maintenance at 18:00 UTC — a few seconds, refresh after."}'
```

- Clear: same call with `"text":""` (a restart also clears it)
- Without a token configured the endpoint answers 404

### More TikTok connections (optional)

TikTok connections are signed by [Euler Stream](https://www.eulerstream.com/pricing), which allows only a few per minute and 100 per day without a key. Hosting for many people? Create a free account and set `SIGN_API_KEY=<your key>` in `.env`.



## License

[MIT](LICENSE)
