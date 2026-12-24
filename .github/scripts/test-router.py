"""Offline tests for router_once.py: made-up Telegram objects, no network, no session.

Needs the packages in requirements.txt (messages go through Pyrogram's own parser).
"""
import asyncio
import contextlib
import importlib.util
import io
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))  # router_once.py imports linkfetch.py next to it
OWNER, PERSON, HELPER, OTHER_BOT = 111, 222, 333, 444
CHANNEL, GROUP, SMALL_GROUP, OTHER_CHANNEL = 5551, 5552, 5553, 5554
DOCS, LINKS = -1009000000001, -1009000000002

os.environ.update(
    TG_SESSION_STRING="unused", SOURCE_CHAT_ID="-1001",
    DOCUMENT_TARGET_CHAT_ID=str(DOCS), LINK_TARGET_CHAT_ID=str(LINKS),
)
os.environ.pop("ROUTER_LOOP_SECONDS", None)

asyncio.set_event_loop(asyncio.new_event_loop())  # Pyrogram looks for one on import
from pyrogram import raw, types  # noqa: E402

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

    async def test_group_posts_by_anyone(self):
        own_origin = T.MessageFwdHeader(date=1, from_id=by(OWNER))
        rows = [
            (dict(peer=IN_GROUP, sender=by(PERSON)), LINKS),
            (dict(peer=IN_GROUP, sender=by(PERSON), doc=11), DOCS),
            (dict(peer=IN_GROUP, sender=by(PERSON), edited=5), LINKS),
            (dict(peer=IN_GROUP, sender=by(PERSON), fwd=own_origin), LINKS),
            (dict(peer=IN_SMALL_GROUP, sender=by(PERSON)), LINKS),
            (dict(peer=IN_SMALL_GROUP, sender=by(PERSON), doc=16), DOCS),
            (dict(peer=IN_GROUP, sender=by(OTHER_BOT), doc=12), DOCS),
            (dict(peer=IN_GROUP, sender=T.PeerChannel(channel_id=GROUP)), LINKS),
            (dict(peer=IN_GROUP, sender=T.PeerChannel(channel_id=OTHER_CHANNEL)), LINKS),
        ]
        for number, (row, target) in enumerate(rows):
            with self.subTest(row=number):
                await self.asyncSetUp()
                a = await self.client.add(**row)
                self.assertEqual(await self.route(), [(a, target)])

    async def test_the_other_person_in_a_one_to_one_chat(self):
        for number, row in enumerate((dict(peer=by(PERSON)), dict(peer=by(PERSON), sender=by(PERSON), doc=13))):
            with self.subTest(row=number):
                await self.asyncSetUp()
                await self.client.add(**row)
                self.assertEqual(await self.route(), [])
                self.assertIn("last_processed_id=11\n", self.client.state[-1])
                self.assertIn("[NOT ROUTED] 1 message(s)", self.log.getvalue())
                self.assertNotIn(str(PERSON), self.log.getvalue())

    async def test_mixed_batch_keeps_order_and_position(self):
        a = await self.client.add(IN_GROUP, sender=by(PERSON))
        b = await self.client.add(IN_GROUP, sender=by(OWNER), out=True)
        await self.client.add(IN_GROUP, sender=by(PERSON), text="no link")
        last = await self.client.add(IN_GROUP, sender=by(PERSON), doc=14)
        self.assertEqual(await self.route(), [(a, LINKS), (b, LINKS), (last, DOCS)])
        self.assertIn(f"last_processed_id={last}\n", self.client.state[-1])
        self.assertNotIn("[NOT ROUTED]", self.log.getvalue())

    async def test_checkpoint_is_the_routers_own_note(self):
        note = await saved_message(self.client, router.state_text(999), T.MessageFwdHeader(date=1, from_id=by(PERSON)), 2)
        self.client.saved.append(note)
        a = await self.client.add(IN_CHANNEL)
        self.assertEqual(await self.route(), [(a, LINKS)])

    async def fetched(self, result=True):
        """Replace the download step; returns the links it was asked for."""
        asked = []

        async def fetch_links(app, links, target, note=""):
            asked.append((links, target, note))
            return result

        original, router.fetch_links = router.fetch_links, fetch_links
        self.addCleanup(setattr, router, "fetch_links", original)
        return asked

    async def test_file_site_link_is_fetched_not_forwarded(self):
        asked = await self.fetched()
        await self.client.add(IN_GROUP, sender=by(PERSON), text="book pw 12\nhttps://1.gigafile.nu/0101-abc")
        self.assertEqual(await self.route(), [])
        self.assertEqual(asked, [(["https://1.gigafile.nu/0101-abc"], DOCS, "book pw 12")])

    async def test_failed_fetch_and_mixed_links_go_to_the_link_chat(self):
        await self.fetched(result=False)
        a = await self.client.add(IN_GROUP, sender=by(PERSON), text="https://1.gigafile.nu/0101-abc")
        self.assertEqual(await self.route(), [(a, LINKS)])
        router._checkpoint_cache.clear()
        self.client.sent.clear()
        await self.fetched()
        b = await self.client.add(IN_GROUP, sender=by(PERSON), text="https://1.gigafile.nu/0101-abc https://example.com/a")
        self.assertIn((b, LINKS), await self.route())

    async def test_the_other_persons_file_link_is_not_fetched(self):
        asked = await self.fetched()
        await self.client.add(by(PERSON), sender=by(PERSON), text="1.gigafile.nu/0101-abc")  # no https://, so no link entity
        self.assertEqual(await self.route(), [])
        self.assertEqual(asked, [])
        self.assertIn("[NOT ROUTED] 1 message(s)", self.log.getvalue())

    async def test_only_known_file_sites(self):
        import linkfetch
        self.assertEqual(linkfetch.file_links(["https://gigafile.nu.example.com/x https://notgigafile.nu/x"]), [])
        self.assertEqual(linkfetch.safe_name('attachment; filename="../../a.txt"', "f"), "_.._a.txt")
        with self.assertRaises(linkfetch.FetchError):
            linkfetch.fetch("https://gofile.io/d/x", ".")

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
