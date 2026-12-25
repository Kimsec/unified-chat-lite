from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class Message:
    platform: str
    id: str
    channel: str
    author: str
    color: str = ""
    badges: list[str] = field(default_factory=list)
    text: str = ""
    emotes: list[dict] = field(default_factory=list)
    timestamp: int = 0  # unix ms
    deleted: bool = False
    kind: str = "chat"  # "chat" | "system" (subs, gifts, raids, superchats, …)
    # Twitch Shared Chat: avatar + name of the partner streamer whose chat the
    # message came from. Empty for messages from the watched channel itself.
    avatar_url: str = ""
    source_name: str = ""
    bits: int = 0
    notice: str = ""
    # Lowercase login: display names can differ from it. Used for ban matching
    # and to identify the user in the browser.
    author_login: str = ""
    first: bool = False  # Twitch: the user's first message ever in this channel

    def to_payload(self) -> dict:
        return asdict(self)


def prefix_text(prefix: str, text: str, emotes: list[dict]) -> tuple[str, list[dict]]:
    if not text.strip():
        return f"{prefix}!", []
    offset = len(prefix) + 2
    shifted = [dict(emote, begin=emote["begin"] + offset, end=emote["end"] + offset) for emote in emotes]
    return f"{prefix}: {text}", shifted
