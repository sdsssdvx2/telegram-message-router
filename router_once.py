import asyncio
import os
import re
import shutil
import sys
import tempfile
from typing import Optional

from pyrogram import Client, utils as pyrogram_utils
from pyrogram.enums import ChatType, MessageEntityType, ParseMode
from pyrogram.errors import FloodWait, MessageNotModified, RPCError

import linkfetch


SESSION_STRING = os.environ["TG_SESSION_STRING"].strip()
SOURCE_CHAT_ID = int(os.environ["SOURCE_CHAT_ID"])
DOCUMENT_TARGET_CHAT_ID = int(os.environ["DOCUMENT_TARGET_CHAT_ID"])
LINK_TARGET_CHAT_ID = int(os.environ["LINK_TARGET_CHAT_ID"])


# Chats where every member's posts are routed, whoever wrote them.
SHARED_CHATS = (ChatType.CHANNEL, ChatType.GROUP, ChatType.SUPERGROUP, ChatType.BOT)

# Pyrogram 2.0.106 only knows the old channel ID range and rejects channels
# created more recently ("Peer id invalid"). Widen the accepted range.
pyrogram_utils.MIN_CHANNEL_ID = -1007852516352
pyrogram_utils.MIN_CHAT_ID = -999999999999

STATE_TAG = "telegram-message-router-state-v1"
URL_RE = re.compile(r"(?i)(?:https?://|www\.|t\.me/)\S+")

MAX_RETRIES = 5
MAX_FLOODWAIT_SECONDS = 240
# How many recent messages of the document destination are checked so that a
# document already present there (for example forwarded by hand) is not sent twice.
DUPLICATE_LOOKBACK = 400
# 0 = check once and exit (scheduled runs). >0 = stay connected and check
# every N seconds (always-on server).
LOOP_SECONDS = int(os.environ.get("ROUTER_LOOP_SECONDS", "0") or 0)


def is_document(message) -> bool:
    return message.document is not None


def is_link_text(message) -> bool:
    if not message.text:
        return False

    if URL_RE.search(message.text):
        return True

    return any(
        entity.type in (MessageEntityType.URL, MessageEntityType.TEXT_LINK)
        for entity in (message.entities or [])
    )


def message_file_links(message) -> list:
    """파일 사이트 링크(본문 + 사진 설명글 + 글자에 걸린 주소). (#E-250)"""
    texts = [str(message.text or ""), str(message.caption or "")]
    for entity in (message.entities or []) + (message.caption_entities or []):
        if entity.type == MessageEntityType.TEXT_LINK and entity.url:
            texts.append(entity.url)
    return linkfetch.file_links(texts)


def has_other_link(message) -> bool:
    """본문에 파일 사이트가 아닌 링크도 있는가(설명글의 보통 링크는 예전에도 전달하지 않음)."""
    if URL_RE.search(linkfetch.URL_RE.sub(" ", str(message.text or ""))):
        return True
    return any(
        entity.type == MessageEntityType.TEXT_LINK and entity.url and not linkfetch.file_links([entity.url])
        for entity in (message.entities or [])
    )


def is_routed_source(message) -> bool:
    """Which source messages count, by the kind of chat the source is.

    - a channel, a group, or a chat with a bot: every post, whoever wrote it
    - a one-to-one chat with a person (or Saved Messages): the account's own
      messages only, forwarded posts included
    """
    if message.chat.type in SHARED_CHATS:
        return True

    sender = message.from_user
    return bool(message.outgoing or (sender is not None and sender.is_self))


def parse_state(text: str) -> Optional[tuple[int, int]]:
    # Also accepts an older checkpoint that may contain literal "\n" sequences.
    normalized = (text or "").replace("\\n", "\n")

    try:
        fields = dict(
            line.split("=", 1)
            for line in normalized.splitlines()
            if "=" in line
        )
        return int(fields["source_chat_id"]), int(fields["last_processed_id"])
    except (KeyError, TypeError, ValueError):
        return None


def state_text(last_processed_id: int) -> str:
    return (
        f"[{STATE_TAG}]\n"
        f"source_chat_id={SOURCE_CHAT_ID}\n"
        f"last_processed_id={last_processed_id}\n"
        "Checkpoint used by an automated Telegram message router."
    )


async def safe_forward(message, target_chat_id: int, label: str) -> None:
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            await message.forward(target_chat_id)
            print(f"[FORWARDED] {label}", flush=True)
            return

        except FloodWait as exc:
            wait_seconds = int(exc.value) + 1
            if wait_seconds > MAX_FLOODWAIT_SECONDS:
                raise RuntimeError("Telegram rate limit is longer than this run can safely wait.") from exc

            print(f"[WAIT] Telegram rate limit: {wait_seconds}s")
            await asyncio.sleep(wait_seconds)

        except (OSError, TimeoutError):
            if attempt == MAX_RETRIES:
                raise

            delay = min(2 ** attempt, 30)
            print(f"[RETRY] Temporary network error; retrying in {delay}s")
            await asyncio.sleep(delay)

        except RPCError:
            raise


async def find_state_message(app: Client):
    candidates = []
    seen_ids = set()

    # Collect neutral and older compatible checkpoints without knowing or
    # publishing any previous tag/name. Only checkpoints for this exact source
    # ID are accepted.
    for query in (STATE_TAG, "source_chat_id"):
        async for msg in app.search_messages("me", query=query, limit=100):
            if msg.id in seen_ids:
                continue
            seen_ids.add(msg.id)

            if msg.forward_date is not None:
                continue  # the router writes its checkpoint itself

            parsed = parse_state(msg.text or "")
            if parsed and parsed[0] == SOURCE_CHAT_ID:
                candidates.append((parsed[1], msg))

    if not candidates:
        return None, None, False

    last_processed_id, message = max(candidates, key=lambda item: item[0])
    migrated = not (message.text or "").startswith(f"[{STATE_TAG}]")
    return message, last_processed_id, migrated


async def save_state(app: Client, state_message, last_processed_id: int):
    text = state_text(last_processed_id)

    if state_message is None:
        return await app.send_message("me", text)

    if state_message.text != text:
        try:
            # 편집 결과를 돌려줘야 다음 비교가 맞음(예전에는 버려서 같은 글을 또 편집 → 재시작). (#E-250)
            return (await state_message.edit_text(text)) or state_message
        except MessageNotModified:
            pass

    return state_message


async def latest_source_id(app: Client) -> int:
    async for msg in app.get_chat_history(SOURCE_CHAT_ID, limit=1):
        return msg.id
    return 0


async def collect_pending(app: Client, last_processed_id: int):
    pending = []

    async for msg in app.get_chat_history(SOURCE_CHAT_ID):
        if msg.id <= last_processed_id:
            break
        pending.append(msg)

    pending.reverse()
    return pending


async def existing_document_ids(app: Client) -> set:
    found = set()

    async for msg in app.get_chat_history(DOCUMENT_TARGET_CHAT_ID, limit=DUPLICATE_LOOKBACK):
        if msg.document is not None:
            found.add(msg.document.file_unique_id)

    return found


async def existing_document_names(app: Client, chat_id) -> set:
    found = set()
    async for msg in app.get_chat_history(chat_id, limit=DUPLICATE_LOOKBACK):
        if msg.document is not None:
            found.add((msg.document.file_name, msg.document.file_size))
    return found


async def fetch_links(app: Client, links: list, target_chat_id, note: str = "") -> bool:
    """링크의 파일을 받아 target에 올림. 모두 올렸으면 True, 아니면 False(부른 쪽이 메모 채널로 전달). (#E-250)
    여기서 난 오류는 밖으로 안 나감 — 나가면 전달기가 같은 글에서 되풀이해 재시작함."""
    folder = None
    ok = len(links) <= linkfetch.MAX_LINKS
    try:
        folder = tempfile.mkdtemp(prefix="router-")
        budget = linkfetch.new_budget()
        present = None
        sent = set()
        for link in links[:linkfetch.MAX_LINKS]:
            sub = tempfile.mkdtemp(dir=folder)
            try:
                paths = await asyncio.to_thread(linkfetch.fetch, link, sub, budget)
            except linkfetch.FetchError as exc:
                print(f"[LINK] not fetched: {exc}", flush=True)
                ok = False
                shutil.rmtree(sub, ignore_errors=True)
                continue
            if present is None:
                # 올린 뒤 체크포인트를 쓰기 전에 죽었다가 다시 온 경우만 거름
                present = await existing_document_names(app, target_chat_id)
            stored = skipped = 0
            for path in paths:
                name = os.path.basename(path)
                digest = await asyncio.to_thread(linkfetch.digest, path)
                if digest in sent or (name, os.path.getsize(path)) in present:
                    skipped += 1
                    continue
                for attempt in range(1, MAX_RETRIES + 1):
                    try:
                        done = await asyncio.wait_for(
                            app.send_document(
                                target_chat_id, path, file_name=name, force_document=True,
                                caption=note, parse_mode=ParseMode.DISABLED,
                            ),
                            linkfetch.MAX_SECONDS,
                        )
                        if done is None:
                            raise RuntimeError("upload stopped")
                        break
                    except FloodWait as exc:
                        if int(exc.value) + 1 > MAX_FLOODWAIT_SECONDS or attempt == MAX_RETRIES:
                            raise
                        await asyncio.sleep(int(exc.value) + 1)
                sent.add(digest)
                stored += 1
                note = ""
            shutil.rmtree(sub, ignore_errors=True)
            print(f"[LINK] stored {stored} file(s), {skipped} already there.", flush=True)
    except Exception as exc:
        print(f"[LINK] upload failed ({type(exc).__name__}).", flush=True)
        ok = False
    finally:
        if folder:
            shutil.rmtree(folder, ignore_errors=True)
    return ok


def link_note(message) -> str:
    """글에 적힌 제목·압축 비밀번호 등을 첫 파일에 붙임. 파일 사이트 주소는 뺌(이 채널에는 링크를 안 보냄)."""
    text = linkfetch.URL_RE.sub("", str(message.text or message.caption or ""))
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())[:900]


async def run_once() -> None:
    app = Client(
        "telegram_message_router_actions",
        session_string=SESSION_STRING,
        workers=1,
        no_updates=True,
    )

    async with app:
        if LOOP_SECONDS <= 0:
            await cycle(app)
            return

        # Server mode: keep one connection open and check repeatedly.
        print(f"[LOOP] Checking every {LOOP_SECONDS}s.", flush=True)
        while True:
            await cycle(app, quiet=True)
            await asyncio.sleep(LOOP_SECONDS)


_checkpoint_cache = {}


async def cycle(app: Client, quiet: bool = False) -> None:
    # In server mode the checkpoint is looked up once and then kept in memory.
    if quiet and _checkpoint_cache:
        state_message = _checkpoint_cache["message"]
        last_processed_id = _checkpoint_cache["id"]
        migrated = False
    else:
        state_message, last_processed_id, migrated = await find_state_message(app)

    try:

        if state_message is None:
            current_id = await latest_source_id(app)
            state_message = await save_state(app, None, current_id)
            last_processed_id = current_id
            print("[BOOTSTRAP] Checkpoint created at the current source position.")
            return

        if migrated:
            state_message = await save_state(app, state_message, last_processed_id)
            print("[MIGRATE] Existing compatible checkpoint adopted.")

        pending = await collect_pending(app, last_processed_id)

        if not pending:
            if not quiet:
                print("[IDLE] No new messages.")
            return

        print(f"[START] Checking {len(pending)} new message(s).", flush=True)
        since_checkpoint = 0
        already_there = None
        skipped = 0
        not_routed = 0

        for msg in pending:
            forwarded = False

            routable = is_document(msg) or is_link_text(msg) or bool(message_file_links(msg))
            if routable and not is_routed_source(msg):
                not_routed += 1
            elif is_document(msg):
                if already_there is None:
                    already_there = await existing_document_ids(app)

                unique_id = msg.document.file_unique_id
                if unique_id in already_there:
                    skipped += 1
                else:
                    await safe_forward(msg, DOCUMENT_TARGET_CHAT_ID, "document")
                    already_there.add(unique_id)
                # 문서 설명글에 든 파일 링크도 받음. 못 받아도 문서와 함께 설명글이 이미 채널에 있음. (#E-250)
                if links := message_file_links(msg):
                    await fetch_links(app, links, DOCUMENT_TARGET_CHAT_ID)
                forwarded = True
            elif links := message_file_links(msg):
                stored = await fetch_links(app, links, DOCUMENT_TARGET_CHAT_ID, link_note(msg))
                # 다 받았어도 다른 링크가 섞인 글은 예전처럼 메모 채널로도 보냄.
                if not stored or has_other_link(msg):
                    await safe_forward(msg, LINK_TARGET_CHAT_ID, "link")
                forwarded = True
            elif is_link_text(msg):
                await safe_forward(msg, LINK_TARGET_CHAT_ID, "link")
                forwarded = True

            last_processed_id = msg.id
            since_checkpoint += 1

            if forwarded or since_checkpoint >= 50:
                state_message = await save_state(
                    app,
                    state_message,
                    last_processed_id,
                )
                since_checkpoint = 0

        state_message = await save_state(app, state_message, last_processed_id)
        if skipped:
            print(f"[SKIP] {skipped} document(s) already in the destination.", flush=True)
        if not_routed:
            print(f"[NOT ROUTED] {not_routed} message(s) the other person wrote.", flush=True)
        print("[DONE] Checkpoint updated.", flush=True)
    finally:
        if state_message is not None and last_processed_id is not None:
            _checkpoint_cache["message"] = state_message
            _checkpoint_cache["id"] = last_processed_id


if __name__ == "__main__":
    try:
        asyncio.run(run_once())
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        # Do not print exception arguments: Telegram errors can contain
        # identifiers that should not appear in public Actions logs.
        print(f"[ERROR] Router run failed ({type(exc).__name__}).")
        # Location only (file name, line, function). No exception arguments.
        import traceback
        for frame in traceback.extract_tb(exc.__traceback__):
            print(f"[TRACE] {os.path.basename(frame.filename)}:{frame.lineno} {frame.name}")
        raise SystemExit(1)
