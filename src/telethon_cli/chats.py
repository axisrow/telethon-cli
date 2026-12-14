"""Curated chat writes: add a member, export an invite link (tg_content_factory#2301).

Both are public commands of the ``chats`` group: ``registry public`` lists
them beside the reflected ones, with the flags of their signature and the
first line of their docstring as help. They are writes like the forum
commands, so the account is selected explicitly, the request is dispatched
exactly once, and an outcome Telegram does not confirm is reported instead
of retried (``runtime.run_write``).
"""
from typing import Optional

from telethon.tl.functions import channels as channel_requests
from telethon.tl.functions import messages as message_requests
from telethon.tl.types import InputPeerChannel, InputPeerChat
from telethon.utils import get_input_channel, get_input_user

from .errors import CLIError

# `messages.addChatUser` forwards this many recent messages of a basic group to
# the newcomer. ponytail: none is forwarded and there is no flag; add
# --fwd-limit when a newcomer should see the group's history.
FWD_LIMIT = 0


async def _group_or_channel(client, target):
    """The chat a membership write addresses: a basic group or a channel."""
    peer = await client.get_input_entity(target)
    if isinstance(peer, (InputPeerChat, InputPeerChannel)):
        return peer
    raise CLIError("{!r} is not a group or a channel: nothing was sent".format(target))


async def _member(client, target):
    """The user to add, resolved and checked before the request leaves: telethon
    would reject a non-user while sending, which counts as a request sent."""
    peer = await client.get_input_entity(target)
    try:
        return get_input_user(peer)
    except TypeError:
        raise CLIError("{!r} is not a user: nothing was sent".format(target)) from None


def add_member(entity, user):
    """Adds a user to a basic group, a supergroup or a channel."""
    async def operation(client, send):
        chat = await _group_or_channel(client, entity)
        user_id = await _member(client, user)
        if isinstance(chat, InputPeerChat):
            return await send(client, message_requests.AddChatUserRequest(
                chat_id=chat.chat_id, user_id=user_id, fwd_limit=FWD_LIMIT))
        return await send(
            client, channel_requests.InviteToChannelRequest(get_input_channel(chat), [user_id]))

    return operation


def export_invite(entity, title: Optional[str] = None, expire_date=None, usage_limit=None):
    """Exports a new invite link of a basic group, a supergroup or a channel."""
    # Refused here, while nothing was sent: telethon would fail to serialize
    # these only while sending the request. The `--title` flag itself arrives
    # as raw text — `app` reads that from the annotation, so a link named
    # "null" or "2026" is a name — and only `--kwargs-json` can carry a title
    # that is not text.
    if title is not None and type(title) is not str:
        raise CLIError("--title must be text, not {!r}".format(title))
    for name, value in (("expire-date", expire_date), ("usage-limit", usage_limit)):
        fits = value is None or (type(value) is int and -(2 ** 31) <= value < 2 ** 31)
        if not fits:
            raise CLIError("--{} must be a 32-bit integer, not {!r}".format(name, value))

    async def operation(client, send):
        peer = await _group_or_channel(client, entity)
        return await send(client, message_requests.ExportChatInviteRequest(
            peer, title=title, expire_date=expire_date, usage_limit=usage_limit))

    return operation
