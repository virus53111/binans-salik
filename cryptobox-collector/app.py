import os, asyncio, re, logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from telethon import TelegramClient
from telethon.sessions import StringSession
import httpx

logging.basicConfig(level=logging.INFO)
state = {"status": "waiting_for_configuration"}
CODE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z0-9]{8})(?![A-Za-z0-9])")
LABEL = re.compile(r"(?:crypto\s*box|red\s*packet|(?:box\s*)?code|код)\s*[:：\-]?\s*([A-Za-z0-9]{8})(?![A-Za-z0-9])", re.I)
def codes(text):
    text = (text or "").strip()
    if re.fullmatch(r"[A-Za-z0-9]{8}", text):
        return {text.upper()} if any(c.isdigit() for c in text) else set()
    return {m.upper() for m in LABEL.findall(text) if any(c.isdigit() for c in m)}
async def run():
    keys = ("API_ID","API_HASH","TG_SESSION","BOT_TOKEN","SOURCE_IDS","DEST_ID")
    if not all(os.getenv(k) for k in keys):
        return
    client = TelegramClient(StringSession(os.environ["TG_SESSION"]), int(os.environ["API_ID"]), os.environ["API_HASH"])
    try:
        await client.connect()
        if not await client.is_user_authorized():
            state["status"] = "authorization_required"
            return
        dest = int(os.environ["DEST_ID"])
        sources = set(map(int, os.environ["SOURCE_IDS"].split(",")))
        entities = {}
        async for dialog in client.iter_dialogs():
            if dialog.id in sources or dialog.id == dest:
                entities[dialog.id] = dialog.input_entity
        if set(entities) != sources | {dest}:
            state["status"] = "missing_dialog_access"
            return
        seen = set()
        async for msg in client.iter_messages(entities[dest]):
            seen.update(codes(msg.raw_text))
        # Start with current messages, then poll for new ones. No historical flood.
        cursors = {}
        for source in sources:
            latest = await client.get_messages(entities[source], limit=1)
            cursors[source] = latest[0].id if latest else 0
        state["status"] = "running"
        async with httpx.AsyncClient(timeout=20) as http:
            while True:
                for source in sources:
                    try:
                        async for msg in client.iter_messages(entities[source], min_id=cursors[source], reverse=True):
                            for code in sorted(codes(msg.raw_text) - seen):
                                response = await http.post("https://api.telegram.org/bot"+os.environ["BOT_TOKEN"]+"/sendMessage", json={"chat_id":dest,"text":code})
                                if response.status_code != 200 or not response.json().get("ok"):
                                    raise RuntimeError("send_failed")
                                seen.add(code)
                            cursors[source] = msg.id
                    except Exception:
                        state["status"] = "retrying"
                        await asyncio.sleep(10)
                await asyncio.sleep(5)
    except Exception:
        state["status"] = "connection_error"
    finally:
        await client.disconnect()
@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(run())
    yield
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
app = FastAPI(lifespan=lifespan)
@app.get("/")
@app.get("/healthz")
async def health():
    return state
