"""Private forum supergroups and forum topics (issue #6).

Both commands are writes through ``runtime.run_write``: the account is
selected explicitly, the request is dispatched exactly once, and an outcome
Telegram does not confirm is reported instead of retried.
"""
from telethon.tl.functions import channels as channel_requests
from telethon.tl.functions import messages as message_requests
from telethon.utils import get_peer_id

from .errors import CLIError
from .runtime import run_write

FORUM_SUPPORT_REQUIRED = "Forum commands need a telethon with forum topics support; upgrade it"

try:
    # Both exist only since telethon learned forum topics; the rest of the CLI
    # has to keep importing without them.
    from telethon.tl.functions.channels import CreateChannelRequest
    from telethon.tl.types import MessageActionTopicCreate
except ImportError:
    CreateChannelRequest = MessageActionTopicCreate = None


def _title(namespace):
    title = namespace.title.strip()
    if not title:
        raise CLIError("The title must not be empty")
    return title


def _create_topic_request(peer, title):
    # telethon exposes the request under `messages` in newer layers and under
    # `channels` in older ones; the peer is its first argument in both.
    for module in (message_requests, channel_requests):
        request_type = getattr(module, "CreateForumTopicRequest", None)
        if request_type is not None:
            return request_type(peer, title)
    raise CLIError(FORUM_SUPPORT_REQUIRED)


def _create_forum(title):
    async def operation(client, send):
        # One createChannel is the whole operation: no username, invite or
        # edit of an existing chat is ever sent.
        request = CreateChannelRequest(title=title, about="", megagroup=True, forum=True)
        updates = await send(client, request)
        # The update classes differ between TL layers; the chat itself does not.
        # The new chat is the only megagroup in the answer.
        for chat in getattr(updates, "chats", ()):
            if getattr(chat, "megagroup", None):
                return {"chat_id": get_peer_id(chat), "title": title}

    return operation


def _create_topic(forum, title):
    async def operation(client, send):
        entity = await client.get_entity(forum)
        if not getattr(entity, "forum", None):
            raise CLIError(
                "{!r} is not a forum. Enable forum topics in it first; this command "
                "never changes chat settings.".format(forum)
            )

        updates = await send(client, _create_topic_request(await client.get_input_entity(entity), title))
        for update in getattr(updates, "updates", ()):
            action = getattr(getattr(update, "message", None), "action", None)
            if isinstance(action, MessageActionTopicCreate):
                return {
                    "chat_id": get_peer_id(entity),
                    "topic_id": update.message.id,
                    "title": title,
                }

    return operation


def _require_forum_support():
    if CreateChannelRequest is None:
        raise CLIError(FORUM_SUPPORT_REQUIRED)


def create_forum(namespace):
    _require_forum_support()
    return run_write(namespace, "forums create", _create_forum(_title(namespace)))


def create_topic(namespace):
    _require_forum_support()
    title = _title(namespace)
    return run_write(namespace, "forums create-topic", _create_topic(namespace.forum, title))
