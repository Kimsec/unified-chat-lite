"""Anonymous TikTok live chat connector.

TikTok live chat is readable without login, but the webcast endpoints demand
signed request parameters. The TikTokLive library handles the protobuf
protocol and routes room-entry signing through Euler Stream (a third-party
signing service with a free rate-limited tier) — the TikTok equivalent of
Kick's Cloudflare hurdle. One client (and task) per channel; if the channel
is not live we recheck every 60s, like the YouTube connector.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time

from TikTokLive import TikTokLiveClient
from TikTokLive.events import (
    CommentEvent,
    ConnectEvent,
    GiftEvent,
    LiveEndEvent,
    QuestionNewEvent,
    RoomUserSeqEvent,
)

try:
    from TikTokLive.events import SubNotifyEvent as SubscribeEvent
except ImportError:  # TikTokLive < 7 used the old name
    from TikTokLive.events import SubscribeEvent

try:
    from TikTokLive.client.errors import (
        SignatureRateLimitError,
        UserNotFoundError,
        UserOfflineError,
    )
except Exception:  # library layout changed — fall back to generic handling
    class SignatureRateLimitError(Exception):  # type: ignore[no-redef]
        pass

    class UserOfflineError(Exception):  # type: ignore[no-redef]
        pass

    class UserNotFoundError(Exception):  # type: ignore[no-redef]
        pass

try:
    from TikTokLive.client.web.routes.fetch_room_id_live_html import FailedParseRoomIdError
except ImportError:
    class FailedParseRoomIdError(Exception):  # type: ignore[no-redef]
        pass

from ..models import Message

# TikTok's edge 403s non-US requests carrying the library's default
# datacenter cookie; drop it and let TikTok route by IP.
try:
    from TikTokLive.client.web.web_settings import WebDefaults
    WebDefaults.web_client_cookies.pop("tt-target-idc", None)
except Exception:
    pass

# Skip message types we never use: parsing them wastes CPU, and some
# (WebcastLinkLayerMessage in TikTokLiveProto 0.2.2) fail and flood the log.
USED_MESSAGES = {
    "WebcastChatMessage",
    "WebcastControlMessage",
    "WebcastGiftMessage",
    "WebcastQuestionNewMessage",
    "WebcastRoomUserSeqMessage",
    "WebcastSubNotifyMessage",
}
try:
    from TikTokLive.events.proto_events import EVENT_MAPPINGS
    for _method in EVENT_MAPPINGS.keys() - USED_MESSAGES:
        del EVENT_MAPPINGS[_method]
except Exception:
    pass

logger = logging.getLogger(__name__)

OFFLINE_RECHECK_SECONDS = 60
RATE_LIMIT_MAX_WAIT = 3600
LOOKUP_MIN_WAIT = 30
LOOKUP_MAX_WAIT = 300


def _msg_id(event) -> str | None:
    """Webcast message id — on event.common since TikTokLive 7."""
    msg_id = getattr(getattr(event, "common", None), "msg_id", None)
    return str(msg_id) if msg_id else None


def _rate_limit_wait(exc: Exception) -> int:
    """Seconds until the signing service accepts us again. Read from the header:
    the library's own retry_after returns the remaining quota instead."""
    try:
        seconds = int(exc.response.headers["Retry-After"])
    except (AttributeError, KeyError, ValueError):
        seconds = 60
    # The jitter keeps waiting channels from all retrying at once.
    return min(max(seconds, 5), RATE_LIMIT_MAX_WAIT) + random.randint(1, 15)


def _wait_text(seconds: int) -> str:
    return f"{seconds}s" if seconds < 120 else f"{round(seconds / 60)} min"


class TikTokChat:
    platform = "tiktok"

    def __init__(self, hub):
        self.hub = hub
        self.tasks: dict[str, asyncio.Task] = {}

    async def join(self, name: str) -> None:
        await self.hub.publish_status(
            self.platform, name, "warn", "connecting", f"Looking up @{name.lstrip('@')}…"
        )
        self.tasks[name] = asyncio.create_task(self._run(name))

    async def part(self, name: str) -> None:
        task = self.tasks.pop(name, None)
        if task is not None:
            task.cancel()

    async def _run(self, name: str) -> None:
        backoff = 5.0
        while True:
            client = TikTokLiveClient(unique_id=f"@{name.lstrip('@')}")
            self._register_handlers(client, name)
            try:
                await client.connect()  # runs until the stream/connection ends
                await self._teardown(client)
                await self.hub.publish_status(
                    self.platform, name, "warn", "offline",
                    f"Stream ended — rechecking every {OFFLINE_RECHECK_SECONDS}s",
                )
                backoff = 5.0
                await asyncio.sleep(OFFLINE_RECHECK_SECONDS)
            except asyncio.CancelledError:
                await self._teardown(client)
                raise
            except UserOfflineError:
                await self._teardown(client)
                await self.hub.publish_status(
                    self.platform, name, "warn", "offline",
                    f"Not live right now — rechecking every {OFFLINE_RECHECK_SECONDS}s",
                )
                backoff = 5.0
                await asyncio.sleep(OFFLINE_RECHECK_SECONDS)
            except UserNotFoundError:
                await self._teardown(client)
                await self.hub.publish_status(
                    self.platform, name, "error", "not found",
                    f"No TikTok user named @{name.lstrip('@')}",
                )
                return
            except SignatureRateLimitError as exc:
                await self._teardown(client)
                wait = _rate_limit_wait(exc)
                logger.warning("tiktok connection limit reached, retrying in %ds", wait)
                await self.hub.publish_status(
                    self.platform, name, "warn", "rate limited",
                    f"TikTok connection limit reached — retrying in {_wait_text(wait)}",
                )
                await asyncio.sleep(wait)
            except (json.JSONDecodeError, FailedParseRoomIdError) as exc:
                # TikTok answers with an empty or captcha page when it blocks the
                # server's IP. Retrying fast, or all at once, could prolong that.
                await self._teardown(client)
                backoff = max(backoff, LOOKUP_MIN_WAIT)
                wait = int(backoff * random.uniform(1, 1.5))
                logger.warning(
                    "tiktok lookup got no usable answer (page: %s, api: %s), retrying in %ds",
                    type(exc.__cause__).__name__, type(exc).__name__, wait,
                )
                await self.hub.publish_status(
                    self.platform, name, "warn", "no answer",
                    f"TikTok isn't answering — retrying in {_wait_text(wait)}",
                )
                await asyncio.sleep(wait)
                backoff = min(backoff * 2, LOOKUP_MAX_WAIT)
            except Exception as exc:
                await self._teardown(client)
                error = str(exc) or type(exc).__name__
                logger.warning("tiktok error for %s: %s", name, error)
                await self.hub.publish_status(
                    self.platform, name, "error", "error", f"{error} — retrying in {int(backoff)}s"
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 120.0)

    async def _teardown(self, client: TikTokLiveClient) -> None:
        """connect() only cleans up after cancellation; a leftover live
        client would duplicate every message."""
        try:
            await client.disconnect()
        except Exception:
            pass

    def _register_handlers(self, client: TikTokLiveClient, name: str) -> None:
        @client.on(ConnectEvent)
        async def _on_connect(event: ConnectEvent) -> None:
            await self.hub.publish_status(
                self.platform, name, "ok", "connected",
                f"Connected to @{name.lstrip('@')}",
            )

        @client.on(CommentEvent)
        async def _on_comment(event: CommentEvent) -> None:
            user = event.user
            author = (getattr(user, "nickname", "") or getattr(user, "unique_id", "") or "Unknown")
            await self._publish(
                name, author, user, str(event.comment or ""),
                kind="chat", message_id=_msg_id(event),
            )

        @client.on(QuestionNewEvent)
        async def _on_question(event: QuestionNewEvent) -> None:
            question = event.data
            if question is None or not question.content.strip():
                return
            user = question.user
            author = getattr(user, "nickname", "") or getattr(user, "display_id", "") or "Unknown"
            message_id = f"question-{question.question_id}" if question.question_id else _msg_id(event)
            await self._publish(
                name, author, user, f"Question: {question.content}",
                kind="chat", message_id=message_id,
            )

        @client.on(GiftEvent)
        async def _on_gift(event: GiftEvent) -> None:
            gift = event.gift
            # Streakable gifts fire once per tap; only report the final total.
            if getattr(gift, "streakable", False) and getattr(event, "streaking", False):
                return
            user = event.user
            author = (getattr(user, "nickname", "") or getattr(user, "unique_id", "") or "Someone")
            count = getattr(event, "repeat_count", 1) or 1
            gift_name = getattr(gift, "name", "") or "a gift"
            text = f"{author} sent {count}x {gift_name}!" if count > 1 else f"{author} sent {gift_name}!"
            await self._publish(name, author, user, text, kind="system", message_id=_msg_id(event))

        @client.on(SubscribeEvent)
        async def _on_subscribe(event: SubscribeEvent) -> None:
            user = event.user
            author = (getattr(user, "nickname", "") or getattr(user, "unique_id", "") or "Someone")
            await self._publish(
                name, author, user, f"{author} subscribed!",
                kind="system", message_id=_msg_id(event),
            )

        @client.on(RoomUserSeqEvent)
        async def _on_viewers(event: RoomUserSeqEvent) -> None:
            await self.hub.publish_viewers(self.platform, name, event.total or None)

        @client.on(LiveEndEvent)
        async def _on_live_end(event: LiveEndEvent) -> None:
            await self.hub.publish_status(
                self.platform, name, "warn", "offline", "Stream ended",
            )

    async def _publish(
        self, name: str, author: str, user, text: str, *,
        kind: str, message_id: str | None = None,
    ) -> None:
        if not text.strip():
            return
        message_id = message_id or getattr(getattr(user, "common", None), "msg_id", None)
        await self.hub.publish_message(Message(
            platform=self.platform,
            id=str(message_id or f"{time.time()}-{random.random()}"),
            channel=name,
            author=author,
            color="",  # TikTok has no per-user chat colors
            badges=[],
            text=text,
            emotes=[],
            timestamp=int(time.time() * 1000),
            author_login=str(
                getattr(user, "unique_id", "") or getattr(user, "display_id", "") or author
            ).lower(),
            kind=kind,
        ))
