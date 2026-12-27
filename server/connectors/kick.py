"""Anonymous Kick connector.

Kick chat is readable as a guest over a public WebSocket with channels named
"chatrooms.<id>.v2". Kick is moving from Pusher to Centrifugo; the events are
the same, so Centrifugo is tried first and Pusher is the fallback. Like the
Twitch connector this holds ONE socket for the whole process and
subscribes/unsubscribes per chatroom.

The only awkward part is resolving channel slug → chatroom id: that endpoint
sits behind Cloudflare, which 403s plain HTTP clients, so the lookup uses
curl_cffi impersonating Chrome.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
import uuid
from datetime import datetime

import websockets
from curl_cffi.requests import AsyncSession

from ..models import Message

logger = logging.getLogger(__name__)

PUSHER_URL = "wss://ws-{cluster}.pusher.com/app/{key}?protocol=7&client=js&version=8.4.0&flash=false"
# Kick hands out its Pusher app key via this endpoint and rotates it.
REALTIME_API = "https://web.kick.com/api/v1/realtime/connection"
TOKEN_API = "https://web.kick.com/api/v1/realtime/auth/connection"
FALLBACK_PUSHER = ("34bf7a0ff419a2a775b9", "us2")
CHANNEL_API = "https://kick.com/api/v2/channels/{slug}"
VIEWER_POLL_SECONDS = 60
ALREADY_SUBSCRIBED = 105  # Centrifugo error code

CHAT_EVENT = "App\\Events\\ChatMessageEvent"
DELETED_EVENT = "App\\Events\\MessageDeletedEvent"
SUB_EVENT = "App\\Events\\SubscriptionEvent"
GIFT_EVENT = "App\\Events\\GiftedSubscriptionsEvent"
HOST_EVENT = "App\\Events\\StreamHostEvent"
CLEAR_EVENT = "App\\Events\\ChatroomClearEvent"
BAN_EVENT = "App\\Events\\UserBannedEvent"

EMOTE_MARKER_RE = re.compile(r"\[emote:(\d+):([^\]]*)\]")


def parse_kick_emotes(content: str) -> tuple[str, list[dict]]:
    """Replace "[emote:id:name]" markers with the name and return
    (clean_text, emotes). Emote begin/end refer to the cleaned text, matching
    how Twitch emote fragments are recorded, so the frontend renders both
    identically."""
    emotes: list[dict] = []
    parts: list[str] = []
    cursor = 0
    length = 0
    for match in EMOTE_MARKER_RE.finditer(content):
        before = content[cursor:match.start()]
        parts.append(before)
        length += len(before)
        emote_id = match.group(1)
        name = match.group(2) or emote_id
        parts.append(name)
        emotes.append({"id": emote_id, "begin": length, "end": length + len(name), "text": name})
        length += len(name)
        cursor = match.end()
    parts.append(content[cursor:])
    return "".join(parts), emotes


def reply_target(data: dict) -> str:
    """Username a reply is aimed at, or "" for ordinary messages."""
    if data.get("type") != "reply":
        return ""
    metadata = data.get("metadata")
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except json.JSONDecodeError:
            return ""
    original = metadata.get("original_sender") if isinstance(metadata, dict) else None
    return str(original.get("username") or "") if isinstance(original, dict) else ""


def parse_timestamp(value: str) -> int:
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return int(time.time() * 1000)


class KickChat:
    platform = "kick"

    def __init__(self, hub):
        self.hub = hub
        self.rooms: dict[str, int] = {}  # slug -> chatroom id
        self.slugs: dict[int, str] = {}  # chatroom id -> slug
        self.channel_ids: dict[str, int] = {}  # slug -> channel id
        self.channel_slugs: dict[int, str] = {}  # channel id -> slug
        self.viewer_tasks: dict[str, asyncio.Task] = {}
        self._ws = None
        self._task: asyncio.Task | None = None
        self._backoff = 1.0
        self._centrifugo = True
        self._live = False  # a chatroom was accepted on the current socket
        self._command_id = 0
        self._pending: dict[int, str] = {}  # Centrifugo command id -> channel name

    async def join(self, slug: str) -> None:
        await self.hub.publish_status(
            self.platform, slug, "warn", "connecting", f"Looking up {slug}…"
        )
        try:
            ids = await self._lookup_ids(slug)
        except Exception as exc:
            logger.warning("kick channel lookup failed for %s: %s", slug, exc)
            await self.hub.publish_status(
                self.platform, slug, "error", "error", f"Channel lookup failed: {exc}"
            )
            return
        if ids is None:
            await self.hub.publish_status(
                self.platform, slug, "error", "not found", f"No Kick channel named “{slug}”"
            )
            return

        chatroom_id, channel_id = ids
        self.rooms[slug] = chatroom_id
        self.slugs[chatroom_id] = slug
        if channel_id:
            self.channel_ids[slug] = channel_id
            self.channel_slugs[channel_id] = slug
        self.viewer_tasks[slug] = asyncio.create_task(self._poll_viewers(slug))
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())
        elif self._ws is not None:
            await self._subscribe(slug)

    async def part(self, slug: str) -> None:
        names = self._channel_names(slug)
        chatroom_id = self.rooms.pop(slug, None)
        if chatroom_id is None:
            return
        self.viewer_tasks.pop(slug).cancel()
        self.slugs.pop(chatroom_id, None)
        channel_id = self.channel_ids.pop(slug, None)
        if channel_id:
            self.channel_slugs.pop(channel_id, None)
        if self._ws is not None:
            for name in names:
                if self._centrifugo:
                    await self._command("unsubscribe", {"channel": name})
                else:
                    await self._send({"event": "pusher:unsubscribe", "data": {"channel": name}})

    async def _lookup_ids(self, slug: str) -> tuple[int, int | None] | None:
        async with AsyncSession(impersonate="chrome") as session:
            response = await session.get(CHANNEL_API.format(slug=slug), timeout=20)
            if response.status_code == 404:
                return None
            if response.status_code >= 400:
                raise RuntimeError(f"kick.com returned {response.status_code}")
            data = response.json()
        chatroom_id = (data.get("chatroom") or {}).get("id")
        if chatroom_id is None:
            return None
        return chatroom_id, data.get("id")

    async def _poll_viewers(self, slug: str) -> None:
        while True:
            try:
                async with AsyncSession(impersonate="chrome") as session:
                    response = await session.get(CHANNEL_API.format(slug=slug), timeout=20)
                    response.raise_for_status()
                    livestream = response.json().get("livestream") or {}
                await self.hub.publish_viewers(self.platform, slug, livestream.get("viewer_count"))
            except Exception as exc:
                logger.warning("kick viewer count failed for %s: %s", slug, exc)
            await asyncio.sleep(VIEWER_POLL_SECONDS)

    async def _realtime_post(self, url: str, body: dict) -> dict:
        async with AsyncSession(impersonate="chrome") as session:
            response = await session.post(
                url,
                json=body,
                headers={"Referer": "https://kick.com", "x-app-platform": "web"},
                timeout=15,
            )
            response.raise_for_status()
            return response.json().get("data") or {}

    async def _credentials(self, provider: str, client_id: str) -> dict:
        data = await self._realtime_post(REALTIME_API, {
            "client": {"id": client_id, "type": "web"},
            "capabilities": {"accepted_providers": [{"provider": provider}]},
        })
        for conn in data.get("connections") or []:
            if conn.get("provider") == provider:
                return conn.get("credentials") or {}
        return {}

    async def _guest_token(self, client_id: str) -> str:
        return (await self._realtime_post(TOKEN_API, {"client_id": client_id}))["token"]

    async def _pusher_url(self) -> str:
        key, cluster = FALLBACK_PUSHER
        try:
            creds = await self._credentials("pusher", str(uuid.uuid4()))
            if creds.get("app_key") and creds.get("cluster"):
                key, cluster = creds["app_key"], creds["cluster"]
        except Exception as exc:
            logger.warning("kick realtime config lookup failed: %s", exc)
        return PUSHER_URL.format(key=key, cluster=cluster)

    async def _send(self, payload: dict) -> None:
        try:
            await self._ws.send(json.dumps(payload))
        except Exception:
            pass  # the read loop notices the dead socket and reconnects

    async def _command(self, method: str, params: dict) -> None:
        self._command_id += 1
        await self._send({"id": self._command_id, method: params})

    def _channel_names(self, slug: str) -> list[str]:
        names = [f"chatrooms.{self.rooms[slug]}.v2"] if slug in self.rooms else []
        channel_id = self.channel_ids.get(slug)
        if channel_id:
            names.append(f"channel_{channel_id}")  # Kicks gifts
        return names

    async def _subscribe(self, slug: str) -> None:
        for name in self._channel_names(slug):
            if self._centrifugo:
                self._pending[self._command_id + 1] = name
                await self._command("subscribe", {"channel": name})
            else:
                await self._send({"event": "pusher:subscribe", "data": {"auth": "", "channel": name}})

    async def _run_pusher(self) -> None:
        async with websockets.connect(await self._pusher_url()) as ws:
            self._ws = ws
            for slug in list(self.rooms):
                await self._subscribe(slug)
            async for raw in ws:
                try:
                    frame = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                await self._handle_frame(frame)

    async def _run_centrifugo(self) -> None:
        client_id = str(uuid.uuid4())
        url = str((await self._credentials("centrifugo", client_id)).get("url") or "")
        if not url.startswith("wss://"):
            raise RuntimeError("no Centrifugo connection offered")
        token = await self._guest_token(client_id)
        self._pending.clear()
        async with websockets.connect(url) as ws:
            await ws.send(json.dumps({"id": 0xFFFF, "connect": {"token": token, "name": "js"}}))
            refresh_task: asyncio.Task | None = None
            try:
                async for raw in ws:
                    for line in str(raw).strip().split("\n"):
                        reply = json.loads(line)
                        if not reply:  # server ping
                            await ws.send("{}")
                        elif "connect" in reply:
                            self._ws = ws
                            if reply["connect"].get("expires"):
                                refresh_task = asyncio.create_task(
                                    self._refresh_token(client_id, reply["connect"]["ttl"])
                                )
                            for slug in list(self.rooms):
                                await self._subscribe(slug)
                        elif self._ws is None:
                            raise RuntimeError(f"connect refused: {reply.get('error')}")
                        else:
                            await self._handle_reply(reply)
            finally:
                if refresh_task is not None:
                    refresh_task.cancel()

    async def _refresh_token(self, client_id: str, ttl: int) -> None:
        """Kick closes the socket when the guest token expires."""
        while True:
            await asyncio.sleep(ttl * 0.8)
            try:
                await self._command("refresh", {"token": await self._guest_token(client_id)})
            except Exception as exc:
                logger.warning("kick token refresh failed: %s", exc)

    async def _handle_reply(self, reply: dict) -> None:
        """Translate Centrifugo replies to the Pusher frames they correspond to."""
        name = self._pending.pop(reply.get("id"), None)
        push = reply.get("push") or {}
        error = reply.get("error")
        if name and (not error or error.get("code") == ALREADY_SUBSCRIBED):
            await self._handle_frame({"event": "pusher_internal:subscription_succeeded", "channel": name})
        elif name and name.startswith("chatrooms."):
            # Kick allows 128 channels per socket; let the other provider take over.
            self._live = False
            raise RuntimeError(f"subscription refused: {error}")
        elif isinstance((push.get("pub") or {}).get("data"), dict):
            await self._handle_frame({**push["pub"]["data"], "channel": push.get("channel")})

    async def _run(self) -> None:
        while self.rooms:
            self._live = False
            try:
                await (self._run_centrifugo() if self._centrifugo else self._run_pusher())
            except Exception as exc:
                logger.warning("kick connection error: %s", exc)
            finally:
                self._ws = None
            if not self._live:
                self._centrifugo = not self._centrifugo
            if not self.rooms:
                break
            for slug in self.rooms:
                await self.hub.publish_status(
                    self.platform, slug, "error", "disconnected",
                    f"Reconnecting in {int(self._backoff)}s…",
                )
            await asyncio.sleep(self._backoff)
            self._backoff = min(self._backoff * 2, 30.0)

    async def _handle_frame(self, frame: dict) -> None:
        event = frame.get("event") or ""

        if event == "pusher:ping":
            await self._send({"event": "pusher:pong", "data": "{}"})
            return

        channel_name = frame.get("channel") or ""
        match = re.match(r"chatrooms\.(\d+)\.", channel_name)
        slug = self.slugs.get(int(match.group(1))) if match else None
        if slug is None:
            alt = re.match(r"channel_(\d+)$", channel_name)
            alt_slug = self.channel_slugs.get(int(alt.group(1))) if alt else None
            if alt_slug and event == "KicksGifted":
                try:
                    data = json.loads(frame.get("data") or "{}")
                except json.JSONDecodeError:
                    return
                await self._handle_kicks(alt_slug, data)
            elif alt_slug and not event.startswith("pusher"):
                logger.debug("kick channel event on %s: %s %s", alt_slug, event, str(frame.get("data"))[:500])
            return

        if event == "pusher_internal:subscription_succeeded":
            self._live = True
            self._backoff = 1.0
            await self.hub.publish_status(
                self.platform, slug, "ok", "connected", f"Connected to {slug}"
            )
        elif event == CHAT_EVENT:
            try:
                data = json.loads(frame.get("data") or "{}")
            except json.JSONDecodeError:
                return
            await self._handle_chat(slug, data)
        elif event == DELETED_EVENT:
            try:
                data = json.loads(frame.get("data") or "{}")
            except json.JSONDecodeError:
                return
            message_id = (data.get("message") or {}).get("id")
            if message_id:
                await self.hub.publish_deleted(self.platform, slug, message_id=str(message_id))
        elif event == BAN_EVENT:
            try:
                data = json.loads(frame.get("data") or "{}")
            except json.JSONDecodeError:
                return
            login = str((data.get("user") or {}).get("slug") or "").lower()
            if login:
                await self.hub.publish_deleted(self.platform, slug, author_login=login)
        elif event == CLEAR_EVENT:
            await self.hub.publish_deleted(self.platform, slug)
        elif event in (SUB_EVENT, GIFT_EVENT, HOST_EVENT):
            try:
                data = json.loads(frame.get("data") or "{}")
            except json.JSONDecodeError:
                return
            await self._handle_system_event(slug, event, data)
        elif event.startswith("App\\"):
            logger.debug("unhandled kick event on %s: %s %s", slug, event, str(frame.get("data"))[:500])

    async def _handle_kicks(self, slug: str, data: dict) -> None:
        sender = data.get("sender") or {}
        gift = data.get("gift") or {}
        author = str(sender.get("username") or "Someone")
        base = f"{author} sent {gift.get('name') or 'a gift'} ({gift.get('amount') or 0} Kicks)"
        user_msg = str(data.get("message") or "").strip()
        text = f"{base}: {user_msg}" if user_msg else f"{base}!"
        await self.hub.publish_message(Message(
            platform=self.platform,
            id=str(data.get("gift_transaction_id") or f"{time.time()}-{random.random()}"),
            channel=slug,
            author=author,
            color=str(sender.get("username_color") or ""),
            badges=[],
            text=text,
            emotes=[],
            timestamp=int(time.time() * 1000),
            author_login=author.lower(),
            kind="system",
        ))

    async def _handle_system_event(self, slug: str, event: str, data: dict) -> None:
        if event == SUB_EVENT:
            author = str(data.get("username") or "Someone")
            months = data.get("months")
            if isinstance(months, int) and months > 1:
                text = f"{author} subscribed! They've been subscribed for {months} months!"
            else:
                text = f"{author} subscribed!"
        elif event == GIFT_EVENT:
            author = str(data.get("gifter_username") or "Anonymous")
            count = max(len(data.get("gifted_usernames") or []), 1)
            plural = "subscription" if count == 1 else "subscriptions"
            text = f"{author} gifted {count} {plural}!"
        else:  # HOST_EVENT
            author = str(data.get("host_username") or "Someone")
            viewers = data.get("number_viewers")
            text = f"{author} is hosting with {viewers} viewers!" if viewers else f"{author} is hosting!"

        await self.hub.publish_message(Message(
            platform=self.platform,
            id=f"{time.time()}-{random.random()}",  # these events carry no id
            channel=slug,
            author=author,
            color="",
            badges=[],
            text=text,
            emotes=[],
            timestamp=int(time.time() * 1000),
            author_login=author.lower(),
            kind="system",
        ))

    async def _handle_chat(self, slug: str, data: dict) -> None:
        sender = data.get("sender") or {}
        identity = sender.get("identity") or {}
        content = str(data.get("content") or "")
        # Twitch puts the @name in the reply text itself; Kick only sends it as metadata.
        target = reply_target(data)
        if target and content.strip() and not content.lower().startswith(f"@{target.lower()}"):
            content = f"@{target} {content}"
        text, emotes = parse_kick_emotes(content)
        if not emotes:
            text = text.strip()
        if not text:
            return
        await self.hub.publish_message(Message(
            platform=self.platform,
            id=str(data.get("id") or f"{time.time()}-{random.random()}"),
            channel=slug,
            author=str(sender.get("username") or "Unknown"),
            color=str(identity.get("color") or ""),
            badges=[
                str(badge.get("type") or "")
                for badge in identity.get("badges") or []
                if isinstance(badge, dict)
            ],
            text=text,
            emotes=emotes,
            timestamp=parse_timestamp(str(data.get("created_at") or "")),
            author_login=str(sender.get("slug") or "").lower(),
        ))
