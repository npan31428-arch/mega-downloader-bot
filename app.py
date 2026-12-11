import asyncio
import logging
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlparse

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import FSInputFile, Message
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("mega-bot")

BOT_TOKEN = os.environ["BOT_TOKEN"]
WEBHOOK_SECRET = os.environ["WEBHOOK_SECRET"]
RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
MAX_DOWNLOAD_MB = int(os.getenv("MAX_DOWNLOAD_MB", "1800"))
PART_SIZE = 45 * 1024 * 1024  # 45 MiB; safely below Telegram's 50 MB Bot API cap
WORK_DIR = Path(os.getenv("WORK_DIR", "/tmp/mega-bot"))
WORK_DIR.mkdir(parents=True, exist_ok=True)

MEGA_LINK_RE = re.compile(
    r"https?://(?:www\.)?(?:mega\.nz|mega\.co\.nz)/[^\s<>]+",
    re.IGNORECASE,
)
ALLOWED_HOSTS = {"mega.nz", "www.mega.nz", "mega.co.nz", "www.mega.co.nz"}

bot = Bot(BOT_TOKEN)
dp = Dispatcher()
app = FastAPI(title="MEGA Downloader Telegram Bot")

job_lock = asyncio.Semaphore(1)
active_jobs: dict[int, asyncio.subprocess.Process] = {}
cancelled_users: set[int] = set()


def extract_mega_link(text: str) -> str | None:
    match = MEGA_LINK_RE.search(text or "")
    if not match:
        return None
    link = match.group(0).rstrip(").,;]")
    parsed = urlparse(link)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in ALLOWED_HOSTS:
        return None
    if not ("/file/" in parsed.path or "/folder/" in parsed.path or "#" in link):
        return None
    return link


def safe_name(path: Path) -> str:
    name = path.name.replace("\\n", "_").replace("\\r", "_")
    return name[:180] or "download.bin"


async def send_file_in_parts(message: Message, file_path: Path) -> None:
    size = file_path.stat().st_size
    if size <= PART_SIZE:
        await message.answer_document(
            document=FSInputFile(str(file_path)),
            caption=f"📄 {safe_name(file_path)} · {size / (1024*1024):.1f} MiB",
        )
        return

    total = (size + PART_SIZE - 1) // PART_SIZE
    await message.answer(
        f"📦 **{safe_name(file_path)}** is {size / (1024*1024):.1f} MiB. "
        f"Sending {total} parts (45 MiB each).",
        parse_mode="Markdown",
    )
    part_path = file_path.with_name(file_path.name + ".part-upload")
    try:
        with file_path.open("rb") as source:
            for index in range(1, total + 1):
                if message.from_user.id in cancelled_users:
                    raise asyncio.CancelledError()
                remaining = PART_SIZE
                with part_path.open("wb") as part:
                    while remaining:
                        block = source.read(min(1024 * 1024, remaining))
                        if not block:
                            break
                        part.write(block)
                        remaining -= len(block)
                part_name = f"{safe_name(file_path)}.part{index:03d}-of-{total:03d}"
                from aiogram.types import FSInputFile
                await message.answer_document(
                    document=FSInputFile(str(part_path), filename=part_name),
                    caption=f"Part {index}/{total} · {safe_name(file_path)}",
                )
                part_path.unlink(missing_ok=True)
    finally:
        part_path.unlink(missing_ok=True)


async def process_mega_link(message: Message, link: str) -> None:
    user_id = message.from_user.id
    async with job_lock:
        job_id = uuid.uuid4().hex[:12]
        job_dir = WORK_DIR / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        cancelled_users.discard(user_id)
        status = await message.answer(
            "⏬ Download started. I'll send each file when it is ready. "
            "Use /cancel to stop this job."
        )
        process = None
        try:
            command = ["megadl", "--no-progress", "--path", str(job_dir), link]
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.STDOUT,
            )
            active_jobs[user_id] = process

            while process.returncode is None:
                if user_id in cancelled_users:
                    process.terminate()
                    try:
                        await asyncio.wait_for(process.wait(), timeout=8)
                    except asyncio.TimeoutError:
                        process.kill()
                        await process.wait()
                    raise asyncio.CancelledError()
                try:
                    await asyncio.wait_for(process.wait(), timeout=3)
                except asyncio.TimeoutError:
                    continue

            if process.returncode != 0:
                raise RuntimeError("MEGA downloader returned an error. The link may be invalid, unavailable, or rate-limited.")

            downloaded = [p for p in job_dir.rglob("*") if p.is_file()]
            if not downloaded:
                raise RuntimeError("No files were downloaded. Check that the public link is accessible.")

            total_bytes = sum(p.stat().st_size for p in downloaded)
            limit_bytes = MAX_DOWNLOAD_MB * 1024 * 1024
            if total_bytes > limit_bytes:
                raise RuntimeError(
                    f"Download is {total_bytes/(1024*1024):.0f} MiB, above this bot's "
                    f"configured {MAX_DOWNLOAD_MB} MiB safety limit."
                )

            await status.edit_text(
                f"✅ Downloaded {len(downloaded)} file(s), "
                f"{total_bytes/(1024*1024):.1f} MiB total. Uploading…"
            )
            for file_path in downloaded:
                if user_id in cancelled_users:
                    raise asyncio.CancelledError()
                await send_file_in_parts(message, file_path)

            await message.answer("🎉 Finished. All available files have been sent.")
        except asyncio.CancelledError:
            await message.answer("🛑 Job cancelled.")
        except Exception as exc:
            log.exception("Job failed for user %s", user_id)
            await message.answer(f"❌ {str(exc)[:800]}")
        finally:
            active_jobs.pop(user_id, None)
            cancelled_users.discard(user_id)
            shutil.rmtree(job_dir, ignore_errors=True)


@dp.message(CommandStart())
async def start(message: Message):
    await message.answer(
        "👋 **MEGA Downloader**\\n\\n"
        "Send me a publicly accessible MEGA file or folder link. "
        "Files larger than 45 MiB are split into numbered parts.\\n\\n"
        "Commands:\\n/help — usage\\n/cancel — cancel your active download",
        parse_mode="Markdown",
    )


@dp.message(Command("help"))
async def help_command(message: Message):
    await message.answer(
        "Send a public mega.nz file or folder URL.\\n"
        "Large files are delivered as numbered 45 MiB parts. "
        "Join the parts in order to reconstruct the original file.\\n"
        "Only download content you have permission to access."
    )


@dp.message(Command("cancel"))
async def cancel(message: Message):
    user_id = message.from_user.id
    process = active_jobs.get(user_id)
    if process is not None:
        cancelled_users.add(user_id)
        if process.returncode is None:
            await message.answer("Cancellation requested…")
        else:
            await message.answer("Upload cancellation requested…")
    else:
        await message.answer("You don't have an active download.")


@dp.message(F.text)
async def handle_text(message: Message):
    link = extract_mega_link(message.text)
    if not link:
        await message.answer("Please send a valid public MEGA file or folder link.")
        return
    user_id = message.from_user.id
    if user_id in active_jobs:
        await message.answer("You already have a download running. Use /cancel first.")
        return
    asyncio.create_task(process_mega_link(message, link))


@app.get("/")
async def health():
    return {"status": "ok", "service": "mega-downloader-bot"}


@app.post(f"/telegram/{WEBHOOK_SECRET}")
async def telegram_webhook(request: Request, x_telegram_bot_api_secret_token: str | None = Header(default=None)):
    if x_telegram_bot_api_secret_token != WEBHOOK_SECRET:
        raise HTTPException(status_code=403, detail="Forbidden")
    update_data = await request.json()
    from aiogram.types import Update
    update = Update.model_validate(update_data, context={"bot": bot})
    await dp.feed_update(bot, update)
    return JSONResponse({"ok": True})


@app.on_event("startup")
async def startup():
    if not RENDER_EXTERNAL_URL:
        log.warning("RENDER_EXTERNAL_URL is missing; webhook will not be registered.")
        return
    webhook_url = f"{RENDER_EXTERNAL_URL}/telegram/{WEBHOOK_SECRET}"
    await bot.set_webhook(
        webhook_url,
        secret_token=WEBHOOK_SECRET,
        drop_pending_updates=True,
        allowed_updates=dp.resolve_used_update_types(),
    )
    log.info("Webhook registered: %s", RENDER_EXTERNAL_URL)


@app.on_event("shutdown")
async def shutdown():
    try:
        await bot.delete_webhook(drop_pending_updates=False)
        await bot.session.close()
    except Exception:
        log.exception("Error during shutdown")
