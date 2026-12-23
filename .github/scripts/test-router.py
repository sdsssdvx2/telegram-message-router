"""Offline tests for router_once.py: made-up Telegram objects, no network, no session.

Needs the packages in requirements.txt (messages go through Pyrogram's own parser).
"""
import asyncio
import contextlib
import importlib.util
import io
import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OWNER, PERSON, HELPER, OTHER_BOT = 111, 222, 333, 444
CHANNEL, GROUP, SMALL_GROUP, OTHER_CHANNEL = 5551, 5552, 5553, 5554
DOCS, LINKS = -1009000000001, -1009000000002

os.environ.update(
    TG_SESSION_STRING="unused", SOURCE_CHAT_ID="-1001",
    DOCUMENT_TARGET_CHAT_ID=str(DOCS), LINK_TARGET_CHAT_ID=str(LINKS),
)
os.environ.pop("ROUTER_LOOP_SECONDS", None)
os.environ.pop("SOURCE_EXTRA_SENDER_IDS", None)

asyncio.set_event_loop(asyncio.new_event_loop())  # Pyrogram looks for one on import
from pyrogram import raw, types, utils  # noqa: E402

spec = importlib.util.spec_from_file_location("router_once", ROOT / "router_once.py")
router = importlib.util.module_from_spec(spec)
spec.loader.exec_module(router)

T = raw.types


def user(uid, *, me=False, bot=False):
    return T.User(id=uid, is_self=me, bot=bot, first_name=f"u{uid}", access_hash=1, restriction_reason=[])


def channel(cid, *, group=False):
    return T.Channel(id=cid, title=f"c{cid}", photo=T.ChatPhotoEmpty(), date=1,
                     broadcast=not group, megagroup=group, access_hash=1, restriction_reason=[])


USERS = {u.id: u for u in (user(OWNER, me=True), user(PERSON), user(HELPER, bot=True), user(OTHER_BOT, bot=True))}
CHATS = {
    CHANNEL: channel(CHANNEL), OTHER_CHANNEL: channel(OTHER_CHANNEL), GROUP: channel(GROUP, group=True),
    SMALL_GROUP: T.Chat(id=SMALL_GROUP, title="g", photo=T.ChatPhotoEmpty(), participants_count=2, date=1, version=1),
}
IN_CHANNEL, IN_GROUP = T.PeerChannel(channel_id=CHANNEL), T.PeerChannel(channel_id=GROUP)
IN_SMALL_GROUP = T.PeerChat(chat_id=SMALL_GROUP)


def by(uid):
    return T.PeerUser(user_id=uid)


def document(number):
    return T.MessageMediaDocument(document=T.Document(
        id=number, access_hash=1, file_reference=b"", date=1, mime_type="text/plain", size=3, dc_id=1, thumbs=[],
        attributes=[T.DocumentAttributeFilename(file_name="a.txt")],
    ))


class FakeClient:
    """Just the calls router_once.py makes."""

    def __init__(self, saved=()):
        self.history, self.saved, self.sent, self.state = [], list(saved), [], []
        self.message_cache = {}

    async def add(self, peer, *, sender=None, out=False, text="https://example.com/a", doc=None, fwd=None, edited=None):
        number = len(self.history) + 11
        self.history.append(await types.Message._parse(self, T.Message(
            id=number, peer_id=peer, from_id=sender, date=1, message=text if doc is None else "", out=out,
            media=None if doc is None else document(doc), fwd_from=fwd, edit_date=edited, entities=[],
        ), dict(USERS), dict(CHATS)))
        return number

    async def search_messages(self, chat, query, limit):
        for msg in self.saved:
            if query in msg.text:
                yield msg

    async def get_chat_history(self, chat, limit=0):
        if chat == router.SOURCE_CHAT_ID:
            for msg in reversed(self.history):
                yield msg

    async def send_message(self, chat, text):
        self.state.append(text)
        return await saved_message(self, text)

    async def edit_message_text(self, chat_id, message_id, text, **_):
        self.state.append(text)
        return await saved_message(self, text)

    async def forward_messages(self, chat_id, from_chat_id, message_ids, **_):
        self.sent.append((message_ids, chat_id))


async def saved_message(client, text, fwd=None, number=1):
    return await types.Message._parse(client, T.Message(
        id=number, peer_id=by(OWNER), from_id=by(OWNER), date=1, message=text, fwd_from=fwd, entities=[],
    ), dict(USERS), dict(CHATS))


class RouterTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        router._checkpoint_cache.clear()
        router.EXTRA_SENDER_IDS = frozenset()
        self.client = FakeClient()
        self.client.saved.append(await saved_message(self.client, router.state_text(10)))

    async def route(self):
        self.log = io.StringIO()
        with contextlib.redirect_stdout(self.log):
            await router.cycle(self.client)
        return self.client.sent

    async def test_own_messages_in_every_kind_of_chat(self):
        a = await self.client.add(IN_GROUP, sender=by(OWNER), out=True)
        b = await self.client.add(IN_SMALL_GROUP, sender=by(OWNER), out=True, doc=7)
        c = await self.client.add(by(PERSON), out=True)          # one-to-one chats may carry no sender
        d = await self.client.add(by(OWNER), sender=by(OWNER))   # Saved Messages
        e = await self.client.add(IN_GROUP, sender=T.PeerChannel(channel_id=GROUP), out=True)
        self.assertEqual(await self.route(), [(a, LINKS), (b, DOCS), (c, LINKS), (d, LINKS), (e, LINKS)])

    async def test_channel_posts(self):
        a = await self.client.add(IN_CHANNEL, out=True)
        b = await self.client.add(IN_CHANNEL, doc=8)
        self.assertEqual(await self.route(), [(a, LINKS), (b, DOCS)])

    async def test_chat_with_a_bot(self):
        a = await self.client.add(by(HELPER), doc=9)
        self.assertEqual(await self.route(), [(a, DOCS)])

    async def test_own_forwarded_posts(self):
        origin = T.MessageFwdHeader(date=1, from_id=T.PeerChannel(channel_id=OTHER_CHANNEL), channel_post=3)
        a = await self.client.add(IN_GROUP, sender=by(OWNER), out=True, fwd=origin)
        b = await self.client.add(IN_CHANNEL, doc=10, fwd=origin)
        self.assertEqual(await self.route(), [(a, LINKS), (b, DOCS)])

    async def test_source_selection(self):
        own_origin = T.MessageFwdHeader(date=1, from_id=by(OWNER))
        rows = [
            dict(peer=IN_GROUP, sender=by(PERSON)),
            dict(peer=IN_GROUP, sender=by(PERSON), doc=11),
            dict(peer=IN_GROUP, sender=by(PERSON), edited=5),
            dict(peer=IN_GROUP, sender=by(PERSON), fwd=own_origin),
            dict(peer=IN_SMALL_GROUP, sender=by(PERSON)),
            dict(peer=IN_GROUP, sender=by(OTHER_BOT), doc=12),
            dict(peer=IN_GROUP, sender=T.PeerChannel(channel_id=GROUP)),
            dict(peer=IN_GROUP, sender=T.PeerChannel(channel_id=OTHER_CHANNEL)),
            dict(peer=by(PERSON)),
            dict(peer=by(PERSON), sender=by(PERSON), doc=13),
        ]
        for row in rows:
            with self.subTest(row=rows.index(row)):
                await self.asyncSetUp()
                await self.client.add(**row)
                self.assertEqual(await self.route(), [])
                self.assertIn("last_processed_id=11\n", self.client.state[-1])

    async def test_mixed_batch_keeps_order_and_position(self):
        await self.client.add(IN_GROUP, sender=by(PERSON))
        b = await self.client.add(IN_GROUP, sender=by(OWNER), out=True)
        await self.client.add(IN_GROUP, sender=by(PERSON), text="no link")
        last = await self.client.add(IN_GROUP, sender=by(PERSON), doc=14)
        self.assertEqual(await self.route(), [(b, LINKS)])
        self.assertIn(f"last_processed_id={last}\n", self.client.state[-1])
        self.assertIn("[NOT ROUTED] 2 message(s)", self.log.getvalue())
        self.assertNotIn(str(PERSON), self.log.getvalue())

    async def test_extra_sender_ids(self):
        router.EXTRA_SENDER_IDS = router.parse_ids(f" {OTHER_BOT}, {utils.get_channel_id(OTHER_CHANNEL)}")
        a = await self.client.add(IN_GROUP, sender=by(OTHER_BOT), doc=15)
        b = await self.client.add(IN_GROUP, sender=T.PeerChannel(channel_id=OTHER_CHANNEL))
        await self.client.add(IN_GROUP, sender=by(PERSON))
        self.assertEqual(await self.route(), [(a, DOCS), (b, LINKS)])
        self.assertEqual(router.parse_ids(""), frozenset())

    async def test_checkpoint_is_the_routers_own_note(self):
        note = await saved_message(self.client, router.state_text(999), T.MessageFwdHeader(date=1, from_id=by(PERSON)), 2)
        self.client.saved.append(note)
        a = await self.client.add(IN_CHANNEL)
        self.assertEqual(await self.route(), [(a, LINKS)])

    async def test_no_update_stream(self):
        seen = {}

        class Stop(Exception):
            pass

        def client(*_, **kwargs):
            seen.update(kwargs)
            raise Stop

        original, router.Client = router.Client, client
        try:
            with self.assertRaises(Stop):
                await router.run_once()
        finally:
            router.Client = original
        self.assertIs(seen["no_updates"], True)


if __name__ == "__main__":
    unittest.main()
