import asyncio
from collections.abc import Callable
import os
import sys
import math
import logging
import uuid
import httpx
import re
from telegram import CallbackQuery, Message, Update, User, ReplyKeyboardMarkup, ReplyKeyboardRemove, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder,
    MessageHandler,
    CommandHandler,
    CallbackQueryHandler,
    TypeHandler,
    ApplicationHandlerStop,
    filters,
    ContextTypes,
    ConversationHandler,
)

# Ensure the root chronos directory is in the path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shared.config import DRY_RUN, OWNER_TELEGRAM_ID, TELEGRAM_BOT_TOKEN
from core import agents
from core import markets as markets_core
from core import registry
from core import social as social_core
from orchestrator.scheduler import AutonomousScheduler

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)

scheduler = None


async def safe_edit_message_text(query, text, reply_markup=None, parse_mode="Markdown", **kwargs):
    if not query or not text:
        return None
    try:
        return await query.edit_message_text(text, parse_mode=parse_mode, reply_markup=reply_markup, **kwargs)
    except Exception as err:
        logger.warning(f"Failed to edit message with parse_mode={parse_mode}: {err}. Retrying without markdown.")
        try:
            return await query.edit_message_text(text, parse_mode=None, reply_markup=reply_markup, **kwargs)
        except Exception as err2:
            logger.error(f"Failed to edit message in plain text: {err2}")
            return None


def format_markdown_to_telegram_html(text: str) -> str:
    """Converts Markdown to strict Telegram-compatible HTML.

    Code spans are protected first, so `READY_FOR_HITL_REVIEW` keeps its underscores,
    and _italic_ only counts at word boundaries, so /check_market isn't split.
    """
    if not text:
        return text
    # 1. Escape HTML characters to prevent Telegram parsing crashes
    text = text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')

    # 2. Set code spans aside: nothing inside them is formatting
    codes: list[str] = []

    def keep_code(match):
        codes.append(match.group(1))
        return f"\x00{len(codes) - 1}\x00"
    text = re.sub(r'`([^`\n]+?)`', keep_code, text)

    # 3. Convert markdown headers (# Header) to Bold Uppercase
    def header_replacer(match):
        return f"<b>{match.group(1).upper()}</b>"
    text = re.sub(r'^#+\s+(.*)$', header_replacer, text, flags=re.MULTILINE)

    # 4. Convert **bold** to <b>bold</b>
    text = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', text)

    # 5. Convert legacy *bold* to <b>bold</b> (to support orchestrator formatting)
    text = re.sub(r'\*([^\*\n]+?)\*', r'<b>\1</b>', text)

    # 6. Convert list items (* or -) to bullet points (•)
    text = re.sub(r'^\s*[\*\-]\s+', '• ', text, flags=re.MULTILINE)

    # 7. _italic_ only at word boundaries (never inside snake_case words)
    text = re.sub(r'(?<![\w\x00])_(?!\s)(.+?)(?<!\s)_(?![\w\x00])', r'<i>\1</i>', text, flags=re.DOTALL)

    # 8. Put the code spans back
    return re.sub(r'\x00(\d+)\x00', lambda m: f"<code>{codes[int(m.group(1))]}</code>", text)

async def safe_reply(message_target, text, reply_markup=None, parse_mode="HTML", **kwargs):
    if hasattr(message_target, "reply_text"):
        target = message_target
    elif hasattr(message_target, "message") and message_target.message:
        target = message_target.message
    else:
        target = message_target

    if not text or not target:
        return None

    def formatted(chunk: str) -> str:
        return format_markdown_to_telegram_html(chunk) if parse_mode == "HTML" else chunk

    # Split the original text, then format each piece: if Telegram can't parse a piece,
    # that same piece is sent as plain text, so nothing is lost or repeated.
    chunk_size = 4000
    chunks = [text[i:i+chunk_size] for i in range(0, len(text), chunk_size)]
    result = None
    for i, chunk in enumerate(chunks):
        m_markup = reply_markup if i == len(chunks) - 1 else None
        try:
            result = await target.reply_text(formatted(chunk), parse_mode=parse_mode, reply_markup=m_markup, **kwargs)
        except Exception as err:
            logger.warning(f"Failed to send formatted reply ({parse_mode}): {err}. Sending it as plain text.")
            result = await target.reply_text(chunk, parse_mode=None, reply_markup=m_markup, **kwargs)
    return result if len(chunks) == 1 else None

async def safe_reply_photo(message_target, photo, caption=None, reply_markup=None, parse_mode="HTML", **kwargs):
    if hasattr(message_target, "reply_photo"):
        target = message_target
    elif hasattr(message_target, "message") and message_target.message:
        target = message_target.message
    else:
        target = message_target

    if caption and parse_mode == "HTML":
        caption = format_markdown_to_telegram_html(caption)

    try:
        return await target.reply_photo(photo=photo, caption=caption, parse_mode=parse_mode, reply_markup=reply_markup, **kwargs)
    except Exception as err:
        logger.warning(f"Failed to send photo with markdown: {err}. Falling back to plain caption.")
        return await target.reply_photo(photo=photo, caption=caption, parse_mode=None, reply_markup=reply_markup, **kwargs)

async def safe_reply_video(message_target, video, caption=None, reply_markup=None, parse_mode="HTML", **kwargs):
    if hasattr(message_target, "reply_video"):
        target = message_target
    elif hasattr(message_target, "message") and message_target.message:
        target = message_target.message
    else:
        target = message_target
        
    if caption and parse_mode == "HTML":
        caption = format_markdown_to_telegram_html(caption)
        
    try:
        return await target.reply_video(video=video, caption=caption, parse_mode=parse_mode, reply_markup=reply_markup, **kwargs)
    except Exception as err:
        logger.warning(f"Failed to send video with markdown: {err}. Falling back to plain caption.")
        return await target.reply_video(video=video, caption=caption, parse_mode=None, reply_markup=reply_markup, **kwargs)

# Define conversation states
MAIN_MENU = 1
SOCIAL_MENU = 2
MANUAL_TYPE = 3
TEXT_QUOTE = 4
TEXT_CAPTION = 5
PHOTO_FILE = 6
PHOTO_CAPTION = 7
REVIEW_POST = 9
EDIT_QUOTE = 10
EDIT_X_POST = 11
EDIT_CAPTION = 12
VIDEO_FILE = 13
VIDEO_QUOTE = 14
VIDEO_CAPTION = 15
CLIP_URL = 16
CLIP_TYPE = 17
CLIP_START = 18
CLIP_END = 19
JOB_SEEKING_MENU = 20
TAILOR_CV_URL = 21
COVER_LETTER_URL = 22
JOB_SCRAPE_PROMPT = 23
INTERVIEW_PREP_URL = 24
TEXT_HASHTAGS = 25
PHOTO_HASHTAGS = 26
VIDEO_HASHTAGS = 27
TAILOR_CV_TEXT = 28
MARKETS_MENU = 29
MARKETS_CUSTOM_PAIR = 30
CHAT_MENU = 31
MARKETS_ENTRY_CHECK = 32

# Keyboards

# --- typed access to what a handler was registered for -----------------------------------------
# python-telegram-bot types these as optional, because an Update can be many kinds of thing.
# Each handler here is only registered for message updates in a private chat, so a missing one
# is a bug: these helpers say so clearly instead of failing with "None has no attribute".


def message_of(update: Update) -> Message:
    if update.message is None:
        raise RuntimeError("this handler expects a message update")
    return update.message


def text_of(update: Update) -> str:
    """The message's text, or "" for a message without text (a photo, a voice note)."""
    return message_of(update).text or ""


def query_of(update: Update) -> CallbackQuery:
    if update.callback_query is None:
        raise RuntimeError("this handler expects a button press")
    return update.callback_query


def user_of(update: Update) -> User:
    if update.effective_user is None:
        raise RuntimeError("this update has no sender")
    return update.effective_user


def store(context: ContextTypes.DEFAULT_TYPE) -> dict:
    """This chat's conversation state (python-telegram-bot's user_data)."""
    if context.user_data is None:
        raise RuntimeError("no user_data: this handler expects a private chat with a user")
    return context.user_data


def for_agent(agent_name: str, handler):
    """A command that belongs to an agent: if the agent is switched off in the profile,
    say so instead of running it (its menu entry is already gone)."""
    import functools

    @functools.wraps(handler)
    async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if agent_name not in {m.name for m in registry.enabled_agents()}:
            manifest = next((m for m in registry.all_agents() if m.name == agent_name), None)
            label = manifest.label if manifest else agent_name
            await message_of(update).reply_text(
                f"{label} is switched off. Turn it on in the setup page (python -m core.setup) "
                f"or remove it from [agents] disabled in config/profile.toml."
            )
            return MAIN_MENU
        return await handler(update, context)

    return wrapped


def main_menu_agents():
    """Agents in the main menu, in order: every agent not switched off in the profile."""
    return registry.enabled_agents()


def main_menu_keyboard():
    rows = [[f"{i}. {m.label}"] for i, m in enumerate(main_menu_agents(), start=1)]
    return rows + [["0. ❌ Exit"]]


def agent_for_choice(text: str):
    """Map a main-menu choice ("3. 📈 Markets Agent" or "3") to its agent manifest."""
    number = text.strip().split(".", 1)[0].strip()
    if not number.isdigit() or number == "0":
        return None
    agents = main_menu_agents()
    index = int(number) - 1
    return agents[index] if 0 <= index < len(agents) else None

markets_menu_keyboard = [
    ["1. 🥇 Analyze Gold (XAUUSD) — Intraday / Day Trade"],
    ["2. 🔎 Analyze Another Symbol"],
    ["3. ✅ Is My Entry Good?"],
    ["4. 🛡️ Macro News & Calendar Shield"],
    ["5. 📒 Trade Journal"],
    ["0. 🔙 Back to Main Menu"],
]

ENTRY_HELP = (
    "Send your trade like this:\n`XAUUSD buy 2650 sl 2645 tp 2665`\n"
    "(symbol, buy or sell, entry, stop, and optionally the target). Send 0 to go back."
)


def format_entry_check(check) -> str:
    if not check.ok:
        return f"❌ {check.error}"
    lines = [f"✅ *ENTRY CHECK: {check.symbol}*", "━━━━━━━━━━━━━━━━━━━━━━━", f"*Verdict:* {check.verdict}", ""]
    lines += check.points
    lines += ["", "_Analysis, not advice: Chronos never places trades._"]
    return "\n".join(lines)


async def check_entry_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/check_entry XAUUSD buy 2650 sl 2645 tp 2665"""
    text = " ".join(context.args or [])
    if not text:
        await safe_reply(update.message, ENTRY_HELP, parse_mode="Markdown")
        return
    await safe_reply(update.message, "⏳ Checking your entry against a fresh scan...")
    check = await markets_core.check_entry(text)
    await safe_reply(update.message, format_entry_check(check), parse_mode="Markdown")


async def receive_entry_check(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = text_of(update).strip()
    reply_markup = ReplyKeyboardMarkup(markets_menu_keyboard, resize_keyboard=True)
    if text.startswith("0") or "back" in text.lower() or "cancel" in text.lower():
        await safe_reply(update.message, "Returned to the Markets menu.", reply_markup=reply_markup)
        return MARKETS_MENU
    await safe_reply(update.message, "⏳ Checking your entry against a fresh scan...")
    check = await markets_core.check_entry(text)
    await safe_reply(update.message, format_entry_check(check), reply_markup=reply_markup, parse_mode="Markdown")
    return MARKETS_MENU


def format_journal(summary) -> str:
    """The /journal message: how the strategy's ideas played out."""
    lines = ["📒 *TRADE JOURNAL* (last 100 ideas)", "━━━━━━━━━━━━━━━━━━━━━━━"]
    if not summary.ideas:
        lines.append("No ideas yet. Setups shown as ready are recorded here, with what happened after.")
        return "\n".join(lines)
    win_rate = f"{summary.win_rate}%" if summary.win_rate is not None else "n/a"
    lines += [
        f"*Ideas:* {summary.ideas} | *Traded (entries filled):* {summary.trades} | *Open:* {summary.open}",
        f"*Wins:* {summary.wins} | *Losses:* {summary.losses} | *Break-even:* {summary.breakeven} | *Expired or missed:* {summary.expired_or_missed}",
        f"*Win rate:* {win_rate} | *Total:* `{summary.total_r:+.2f}R`",
        f"*Your approved trades:* {summary.approved_trades}, `{summary.approved_r:+.2f}R`",
        "",
        "*Latest:*",
    ]
    for r in summary.recent:
        mark = "✅" if r["approved"] else "·"
        lines.append(f"{mark} `{r['symbol']}` {r['direction']} → *{r['outcome'].replace('_', ' ')}* `{r['r']:+.2f}R`")
    lines += ["", "_1R is the full planned risk. Outcomes are replayed from 5m candles; inside a candle the stop counts first._"]
    return "\n".join(lines)


async def journal_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/journal: the trade journal."""
    try:
        markets_core.update_journal()
    except Exception as e:  # show what we have even if the price source is down
        logger.warning(f"Journal update failed: {e}")
    await safe_reply(update.message, format_journal(markets_core.journal_summary()), parse_mode="Markdown")

job_seeking_menu_keyboard = [
    ["1. 🎨 Tailor CV & Cover Letter (from URL)"],
    ["2. 📝 Tailor CV & Cover Letter (from Raw Text)"],
    ["3. 🔍 Job Posting Scraper"],
    ["4. 🤖 Interview Prep Bot"],
    ["0. 🔙 Back to Main Menu"],
]

social_menu_keyboard = [
    ["1. 🚨 Update people about red folder news"],
    ["2. 📉 Post a serious trading advice"],
    ["3. 🎭 Post a persona-based quote"],
    ["4. ⚡ Check for breaking news"],
    ["5. 🚀 Run all standard pipelines"],
    ["6. ✍️ Create a custom manual post"],
    ["7. 🎬 Generate Video Reel Meme"],
    ["8. 🔁 Retry Failed Network Uploads"],
    ["9. ✂️ Download or Clip a Video"],
    ["0. 🔙 Back to Main Menu"],
]

manual_type_keyboard = [
    ["1. 📝 Text Quote Only"],
    ["2. 📸 Photo + Caption"],
    ["3. 🎬 Custom Video/Quote"],
    ["0. 🚫 Cancel"],
]

review_keyboard = [
    ["✅ Approve & Post"],
    ["✏️ Edit Image Quote / News Text"],
    ["✏️ Edit X Post Text"],
    ["✏️ Edit Meta Caption"],
    ["🔄 Reject & Regenerate"],
    ["🚫 Cancel"],
]



async def clip_command_start(update, context):
    if context.args:
        store(context)["clip_url"] = context.args[0]
        return await ask_clip_type(update, context)
    else:
        await message_of(update).reply_text(
            "🔗 Please send the URL of the video you want to download or clip:"
        )
        return CLIP_URL


async def receive_clip_url(update, context):
    store(context)["clip_url"] = text_of(update).strip()
    return await ask_clip_type(update, context)


async def ask_clip_type(update, context):
    reply_markup = ReplyKeyboardMarkup(
        [
            ["1. ⬇️ Download Whole Video"],
            ["2. ✂️ Clip a Specific Scene"],
            ["3. 🔍 Find Original Source (AI Search)"],
            ["0. 🚫 Cancel"],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )
    await message_of(update).reply_text(
        "Do you want to download the whole video, clip a specific scene, or find the original source?",
        reply_markup=reply_markup,
    )
    return CLIP_TYPE


async def handle_clip_type(update, context):
    text = text_of(update).strip()
    if text.startswith("1"):
        return await execute_clip_download(update, context, is_clip=False)
    elif text.startswith("2"):
        await message_of(update).reply_text(
            "⏱️ What is the START time? (Format: HH:MM:SS or MM:SS)",
            reply_markup=ReplyKeyboardRemove(),
        )
        return CLIP_START
    elif text.startswith("3"):
        return await execute_original_source_search(update, context)
    else:
        await message_of(update).reply_text(
            "🚫 Canceled clip download.",
            reply_markup=ReplyKeyboardMarkup(main_menu_keyboard(), resize_keyboard=True),
        )
        return MAIN_MENU


async def receive_clip_start(update, context):
    store(context)["clip_start"] = text_of(update).strip()
    await message_of(update).reply_text(
        "⏱️ What is the END time? (Format: HH:MM:SS or MM:SS)"
    )
    return CLIP_END


async def receive_clip_end(update, context):
    store(context)["clip_end"] = text_of(update).strip()
    return await execute_clip_download(update, context, is_clip=True)


async def download_video_robust(url, output_path):
    # Try TikTok API first for TikTok URLs since yt-dlp is broken
    if "tiktok.com" in url:
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.get(f"https://www.tikwm.com/api/?url={url}", timeout=15)
                data = resp.json()
                if data.get("code") == 0 and "play" in data.get("data", {}):
                    video_url = data["data"]["play"]
                    cmd = ["curl", "-s", "-o", output_path, video_url]
                    process = await asyncio.create_subprocess_exec(*cmd)
                    await process.wait()
                    if process.returncode == 0:
                        return True, "", True # True, err, is_fallback
        except Exception:
            pass
            
    # Fallback to yt-dlp
    cmd = [
        os.path.join(os.path.dirname(sys.executable), "yt-dlp"),
        "--merge-output-format", "mp4",
        "-o", output_path,
        url,
    ]
    process = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    stdout, stderr = await process.communicate()
    return process.returncode == 0, stderr.decode(), False


async def execute_clip_download(update, context, is_clip):
    url = store(context).get("clip_url")
    start_time = store(context).get("clip_start") if is_clip else None
    end_time = store(context).get("clip_end") if is_clip else None

    if is_clip:
        await message_of(update).reply_text(
            f"⏳ Clipping from {start_time} to {end_time}... Please wait.",
            reply_markup=ReplyKeyboardMarkup(main_menu_keyboard(), resize_keyboard=True),
        )
    else:
        await message_of(update).reply_text(
            "⏳ Downloading full video... Please wait.",
            reply_markup=ReplyKeyboardMarkup(main_menu_keyboard(), resize_keyboard=True),
        )

    target_dir = os.path.join(os.getcwd(), "agents", "social_agent", "state", "output")
    os.makedirs(target_dir, exist_ok=True)
    
    file_id = str(uuid.uuid4())[:8]
    output_path = os.path.join(target_dir, f"clip_{file_id}.mp4")

    # If trimming is requested
    if start_time and end_time:
        success, stderr, is_fallback = await download_video_robust(url, output_path)
        if success and is_fallback:
            # We used tikwm (downloaded whole video), so we must trim it with ffmpeg now
            temp_out = os.path.join(target_dir, f"temp_{file_id}.mp4")
            os.rename(output_path, temp_out)
            cmd_trim = ["ffmpeg", "-y", "-i", temp_out, "-ss", start_time, "-to", end_time, "-c:v", "libx264", "-c:a", "aac", output_path]
            await (await asyncio.create_subprocess_exec(*cmd_trim, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)).wait()
            if os.path.exists(temp_out):
                os.remove(temp_out)
        elif not success and not is_fallback:
            # Maybe yt-dlp needs download sections natively
            cmd = [
                os.path.join(os.path.dirname(sys.executable), "yt-dlp"),
                "--merge-output-format", "mp4",
                "--download-sections", f"*{start_time}-{end_time}",
                "-o", output_path,
                url,
            ]
            process = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            stdout, err = await process.communicate()
            success = process.returncode == 0
            stderr = err.decode()
    else:
        success, stderr, is_fallback = await download_video_robust(url, output_path)

    if success:
        await message_of(update).reply_text(
            "✅ Successfully clipped/downloaded video!"
        )
        try:
            with open(output_path, 'rb') as video_file:
                await context.bot.send_video(
                    chat_id=update.effective_chat.id, 
                    video=video_file,
                    read_timeout=180,
                    write_timeout=180,
                    connect_timeout=180
                )
        except Exception as e:
            logger.error(f"Failed to send video: {e}")
    else:
        logger.error(f"Download error: {stderr}")
        await message_of(update).reply_text(
            "❌ Failed to clip/download video. Ensure the URL/timestamps are valid."
        )

    # Aggressive cleanup of standard clip downloads
    if os.path.exists(output_path):
        try:
            os.remove(output_path)
        except Exception:
            pass

    return MAIN_MENU


async def execute_original_source_search(update, context):
    async def safe_reply(msg, reply_markup=None):
        for attempt in range(3):
            try:
                if reply_markup:
                    await message_of(update).reply_text(msg, reply_markup=reply_markup)
                else:
                    await message_of(update).reply_text(msg)
                return
            except Exception as e:
                logger.warning(f"Telegram reply failed (attempt {attempt+1}): {e}")
                await asyncio.sleep(1)
                
    url = store(context).get("clip_url")
    await safe_reply(
        "⏳ Downloading video to analyze original source... Please wait.",
        reply_markup=ReplyKeyboardMarkup(main_menu_keyboard(), resize_keyboard=True),
    )

    target_dir = os.path.join(os.getcwd(), "agents", "social_agent", "state", "output")
    os.makedirs(target_dir, exist_ok=True)
    
    file_id = str(uuid.uuid4())[:8]
    temp_video_path = os.path.join(target_dir, f"temp_{file_id}.mp4")
    temp_original_path = None
    final_output_path = None
    
    # 1. Download video
    success, stderr, _ = await download_video_robust(url, temp_video_path)
    
    try:
        if not success:
            logger.error(f"yt-dlp/fallback error: {stderr}")
            await safe_reply("❌ Failed to download video for analysis.")
            return MAIN_MENU
            
        # 2. Analyze with VisionAgent
        await safe_reply("🤖 Analyzing frames with VisionAgent...")
        
        search_query = await agents.social().vision.identify_scene(temp_video_path)
        if not search_query:
            await safe_reply("❌ Failed to identify scene.")
            return MAIN_MENU
            
        await safe_reply(f"🔍 Identified as: '{search_query}'. Downloading original...")
        
        # 3. Download original via ytsearch
        # Append filters to search query to avoid YouTube Shorts and edited compilations
        refined_query = f"{search_query} original scene 1080p -shorts"
        
        temp_original_path = os.path.join(target_dir, f"temp_original_{file_id}.mp4")
        cmd_ytsearch = [
            os.path.join(os.path.dirname(sys.executable), "yt-dlp"),
            "--merge-output-format", "mp4",
            "-f", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
            "--match-filter", "duration >= 60 & duration <= 900",
            "--extractor-args", "youtube:player-client=ios,tv",
            "-i", "--max-downloads", "1",
            "-o", temp_original_path,
            f"ytsearch10:{refined_query}",
        ]
        
        process_search = await asyncio.create_subprocess_exec(
            *cmd_ytsearch, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        s_stdout, s_stderr = await process_search.communicate()
        
        if os.path.exists(temp_original_path):
            await safe_reply("✂️ Auto-syncing timestamps to perfectly match your clip...")
            from shared.video_sync import find_clip_timestamps
            
            # 5. Find exact timestamps (run in thread to prevent blocking event loop)
            start_sec, end_sec = await asyncio.to_thread(
                find_clip_timestamps, temp_video_path, temp_original_path, target_dir
            )
            
            if start_sec == -1:
                await safe_reply("❌ The downloaded YouTube video didn't match the TikTok scene (Confidence threshold failed). Aborting.")
                return MAIN_MENU
            
            # Format seconds to HH:MM:SS
            def fmt_time(seconds):
                h = math.floor(seconds / 3600)
                m = math.floor((seconds % 3600) / 60)
                s = seconds % 60
                return f"{h:02d}:{m:02d}:{s:05.2f}"
                
            final_output_path = os.path.join(target_dir, f"original_clip_{file_id}.mp4")
            cmd_clip = [
                "ffmpeg", "-y", 
                "-ss", fmt_time(start_sec), "-to", fmt_time(end_sec),
                "-i", temp_original_path,
                "-i", temp_video_path,
                "-map", "0:v:0", "-map", "1:a:0?",
                "-c:v", "libx264", "-c:a", "aac", 
                "-shortest",
                final_output_path
            ]
            
            await (await asyncio.create_subprocess_exec(*cmd_clip, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)).wait()
            
            # Save to the media library, where the reel maker picks its templates
            from core.media import save_template

            template_path = str(save_template(final_output_path, search_query))

            await safe_reply(f"✅ Successfully downloaded and perfectly synced!\n\n🧠 Saved to the media library as: `{os.path.basename(template_path)}`. The reel maker can now use it.")
            
            try:
                with open(final_output_path, 'rb') as video_file:
                    await context.bot.send_video(
                        chat_id=update.effective_chat.id, 
                        video=video_file,
                        read_timeout=180,
                        write_timeout=180,
                        connect_timeout=180
                    )
            except Exception as e:
                logger.error(f"Failed to send video: {e}")
        else:
            logger.error(f"yt-dlp search error: {s_stderr.decode()}")
            await safe_reply("❌ Failed to download original source from YouTube.")
            
    except Exception as e:
        logger.error(f"AI Search command failed: {type(e).__name__}: {e}")
        try:
            await message_of(update).reply_text("❌ Failed to run AI source search.")
        except Exception:
            pass
    finally:
        # Aggressive cleanup of all temp and output files to prevent storage leaks
        for f in [temp_video_path, temp_original_path, final_output_path]:
            if 'f' in locals() and f and os.path.exists(f):
                try:
                    os.remove(f)
                except Exception:
                    pass
        
    return MAIN_MENU


def _clean(text) -> str:
    """Text safe inside a Markdown card (no stray entity characters)."""
    return str(text).replace("*", "").replace("_", " ").replace("`", "'").replace("[", "(").replace("]", ")").strip()


def _utc(ts) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(int(ts), UTC).strftime("%H:%M UTC") if ts else "?"


STATUS_TEXT = {
    "waiting": "waiting for price to come back to the entries",
    "entry_1_filled": "entry 1 has been touched",
    "entries_filled": "both entries have been touched",
}


def format_markets_card(setup: dict, setup_id: str) -> tuple[str, InlineKeyboardMarkup]:
    """The Telegram card for a scan: the plan and the evidence the code found, or why there is none."""
    pair = setup.get("pair", "XAUUSD")
    action = setup.get("trade_action", "NEUTRAL_STANDBY")
    bias = setup.get("market_bias", "NEUTRAL")
    is_gold = "XAU" in pair.upper() or "GOLD" in pair.upper()
    decimals = int(setup.get("decimals", 2 if is_gold else 5))
    try:
        current_price = float(setup.get("current_price") or 0.0)
    except (ValueError, TypeError):
        current_price = 0.0

    def fmt(value) -> str:
        try:
            return f"{float(value):.{decimals}f}"
        except (TypeError, ValueError):
            return "n/a"

    levels = setup.get("key_levels") or {}
    risk = setup.get("risk_evaluation") or {}
    sessions = setup.get("sessions") or {}
    evidence = setup.get("evidence") or {}
    bias_emoji = "🟢" if bias == "BULLISH" else ("🔴" if bias == "BEARISH" else "⚪")
    header = "🥇 *CHRONOS GOLD (XAUUSD) DAY TRADE & SCALP ALERT*" if is_gold else "📈 *CHRONOS MARKETS ALERT*"

    lines = [
        header,
        "━━━━━━━━━━━━━━━━━━━━━━━",
        f"*Asset:* `{pair}` | *Spot Price:* `{fmt(current_price)}`",
        f"*Bias:* {bias_emoji} *{bias}* | *Status:* `{action}`",
    ]
    if setup.get("defensive_hold"):
        lines += ["", "⚠️ *DEFENSIVE HOLD ACTIVE*", _clean(setup.get("hold_reason", ""))]
    if setup.get("calendar_ok") is False:
        lines += ["", f"⚠️ *News calendar unavailable* ({_clean(setup.get('calendar_error') or 'unknown error')}): "
                      "check upcoming high-impact news yourself before trading."]

    if levels.get("entry_1_aggressive_fvg") is not None:
        lots = risk.get("lots_per_entry") or []
        lot_1 = f" ({lots[0]:.2f} lots)" if len(lots) > 0 else ""
        lot_2 = f" ({lots[1]:.2f} lots)" if len(lots) > 1 else ""
        try:
            rr_val = float(risk.get("risk_reward_ratio") or 0.0)
            rr_1 = float(risk.get("rr_target_1") or 0.0)
            risk_pips = float(risk.get("risk_pips") or 0.0)
            reward_pips = float(risk.get("reward_pips") or 0.0)
            risk_pct = float(risk.get("actual_risk_pct") or 0.0)
            risk_dollars = float(risk.get("actual_risk_dollars") or 0.0)
            total_lots = float(risk.get("recommended_lots") or 0.0)
        except (ValueError, TypeError):
            rr_val = rr_1 = risk_pips = reward_pips = risk_pct = risk_dollars = total_lots = 0.0
        rr_icon = "✅" if risk.get("is_approved") else "⚠️"
        status = STATUS_TEXT.get(setup.get("setup_status") or "", "")
        lines += ["", f"🎯 *Plan*{f' ({status})' if status else ''}:"]
        lines.append(f"• *Entry 1 (gap 50%):* `{fmt(levels.get('entry_1_aggressive_fvg'))}`{lot_1}")
        if levels.get("entry_2_extreme_ob") is not None:
            lines.append(f"• *Entry 2 (order block 50%):* `{fmt(levels.get('entry_2_extreme_ob'))}`{lot_2}")
        lines += [
            f"• *Stop Loss:* `{fmt(levels.get('stop_loss'))}` ({risk_pips:.1f} pips from the average entry)",
            f"• *Target 1 (1:{rr_1:.1f}):* `{fmt(levels.get('target_1'))}` take half off, stop to break-even",
            f"• *Target 2 (liquidity):* `{fmt(levels.get('target_2'))}` ({reward_pips:.1f} pips)",
        ]
        found = []
        if evidence.get("sweep"):
            found.append(f"• Sweep of `{fmt(evidence['sweep']['level'])}` at {_utc(evidence['sweep']['time'])}")
        if evidence.get("choch"):
            found.append(f"• Change of character through `{fmt(evidence['choch']['level'])}` at {_utc(evidence['choch']['time'])}")
        if evidence.get("gap"):
            found.append(f"• Fair value gap `{fmt(evidence['gap']['bottom'])}`–`{fmt(evidence['gap']['top'])}`")
        if evidence.get("block"):
            found.append(f"• Order block `{fmt(evidence['block']['bottom'])}`–`{fmt(evidence['block']['top'])}`")
        if evidence.get("zone"):
            z = evidence["zone"]
            found.append(f"• Reached a {_clean(z['label'])} `{fmt(z['bottom'])}`–`{fmt(z['top'])}`")
        if found:
            lines += ["", f"🧩 *What the code found ({_clean(evidence.get('entry_timeframe', ''))}):*", *found]
        lines += [
            "",
            "🛡️ *Risk Guard Constraints:*",
            f"• *Risk-to-Reward on target 2:* `1:{rr_val:.2f}` {rr_icon} (Min 1:2.0)",
            f"• *Account Risk:* `{risk_pct:.2f}%` (Max 1.0% | ${risk_dollars:.2f})",
            f"• *Recommended Sizing:* `{total_lots:.2f} Lots` in total",
        ]
        for reason in risk.get("rejection_reasons") or []:
            lines.append(f"• ❌ {_clean(reason)}")
    elif setup.get("no_setup_reason"):
        lines += ["", f"🔍 *No setup:* {_clean(setup['no_setup_reason'])}"]

    active = sessions.get("active_sessions") or []
    lines += ["", f"🏛️ *Market Sessions:* {', '.join(active) or 'Off-Hours'} ({sessions.get('liquidity_rating', 'n/a')} Liquidity)"]
    if setup.get("strategy"):
        lines.append(f"📐 *Strategy:* {_clean(setup['strategy'])}")
    if setup.get("price_source"):
        lines.append(f"📡 *Prices:* {_clean(setup['price_source'])}")
    if levels.get("entry_1_aggressive_fvg") is not None and setup.get("thesis"):
        by = " (written by code)" if setup.get("explained_by") == "code" else ""
        lines += ["", f"💡 *Institutional Thesis*{by}:", _clean(setup.get("thesis", ""))]
    lines += ["━━━━━━━━━━━━━━━━━━━━━━━", "_Human-In-The-Loop (HITL) Review Required. Analysis, not advice: Chronos never places trades._"]

    refresh = InlineKeyboardButton("🔄 Refresh", callback_data=f"markets_refresh_{pair}")
    dismiss = InlineKeyboardButton("❌ Dismiss", callback_data=f"markets_dismiss_{setup_id}")
    if levels.get("entry_1_aggressive_fvg") is not None:
        keyboard = [[InlineKeyboardButton("✅ Approve / Log Setup", callback_data=f"markets_approve_{setup_id}"), refresh], [dismiss]]
    else:  # nothing to approve: no setup, or no data
        keyboard = [[refresh, dismiss]]
    return "\n".join(lines), InlineKeyboardMarkup(keyboard)


async def send_scan(message, setup: dict, setup_id: str) -> None:
    """The scan's chart (if one was drawn), then its card."""
    path = setup.get("chart_path")
    if path and os.path.exists(path):
        try:
            with open(path, "rb") as f:
                await message.reply_photo(photo=f, caption=f"{setup.get('pair', '')}: what the code saw")
        except Exception as e:  # the card still goes out
            logger.warning(f"Couldn't send the chart: {e}")
    card_text, reply_markup = format_markets_card(setup, setup_id)
    await safe_reply(message, card_text, reply_markup=reply_markup)


def _remember_setup(setup: dict) -> str:
    """Store a setup as a trade idea so its Approve/Dismiss buttons work, even after a restart."""
    return markets_core.save_idea(setup)


async def run_markets_analysis(update: Update, context: ContextTypes.DEFAULT_TYPE, pair: str):
    """Runs a full market scan for one symbol and sends its card."""
    pair = markets_core.normalize_pair(pair)
    if markets_core.is_gold(pair):
        msg = "⏳ Running quantitative analysis for *Gold (XAUUSD)*...\n_Scanning 4H/1H/30m/15m Order Blocks, 5m Market Structure (ChoCh/FVG), and Risk-to-Reward Ratio..._"
    else:
        msg = f"⏳ Running quantitative market check for *{pair}*...\n_Analyzing Multi-Timeframe Candles, High-Impact Macro Shield, and Institutional Liquidity..._"

    await safe_reply(update.message, msg)
    result = await markets_core.scan(pair)
    if result.ok and result.setup is not None:
        await send_scan(update.message, result.setup, _remember_setup(result.setup))
    else:
        await safe_reply(update.message, f"❌ Failed to analyze {pair}: {result.error}")

    reply_markup = ReplyKeyboardMarkup(markets_menu_keyboard, resize_keyboard=True)
    await safe_reply(
        update.message,
        "--- 📈 Markets Agent Menu ---\nSelect an action from the keyboard below:",
        reply_markup=reply_markup,
    )
    return MARKETS_MENU


async def markets_menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles selections within the Markets Agent menu."""
    text = text_of(update).strip()

    if text.startswith("0") or "back" in text.lower():
        reply_markup = ReplyKeyboardMarkup(
            main_menu_keyboard(), resize_keyboard=True, one_time_keyboard=False
        )
        await safe_reply(
            update.message,
            "=== Chronos Master Menu ===\nWhich agent do you want to use?",
            reply_markup=reply_markup,
        )
        return MAIN_MENU

    elif text.startswith("1") or "gold" in text.lower() or "xau" in text.lower():
        return await run_markets_analysis(update, context, "XAUUSD")

    elif text.startswith("2") or "another" in text.lower() or "symbol" in text.lower():
        await safe_reply(
            update.message,
            "Send a symbol, e.g. `EURUSD`, `GBPJPY`, `US500`, `BTC` (any forex pair, or one in config/markets.toml). Send 0 to go back.",
            reply_markup=ReplyKeyboardMarkup([["0. 🔙 Back to Markets Menu"]], resize_keyboard=True),
            parse_mode="Markdown",
        )
        return MARKETS_CUSTOM_PAIR

    elif text.startswith("3") or "entry" in text.lower():
        await safe_reply(update.message, ENTRY_HELP, reply_markup=ReplyKeyboardMarkup([["0. 🔙 Back to Markets Menu"]], resize_keyboard=True), parse_mode="Markdown")
        return MARKETS_ENTRY_CHECK

    elif text.startswith("5") or "journal" in text.lower():
        await journal_command(update, context)
        await safe_reply(update.message, "Choose another action:", reply_markup=ReplyKeyboardMarkup(markets_menu_keyboard, resize_keyboard=True))
        return MARKETS_MENU

    elif text.startswith("4") or "calendar" in text.lower() or "shield" in text.lower():
        await safe_reply(
            update.message,
            "⏳ Ingesting macroeconomic calendar feeds and evaluating news shield for Gold & FX...",
        )
        report = await markets_core.calendar_shield("XAUUSD")
        reply_markup = ReplyKeyboardMarkup(markets_menu_keyboard, resize_keyboard=True)
        if report.ok:
            shield_status = "🔴 ACTIVE (Trading Halted)" if report.defensive_hold else "🟢 CLEAR (Normal Execution)"
            report_lines = [
                "🛡️ *MACROECONOMIC CALENDAR & DEFENSIVE SHIELD*",
                "━━━━━━━━━━━━━━━━━━━━━━━",
                f"*Shield Status:* {shield_status}",
            ]
            if report.defensive_hold:
                clean_reason = report.hold_reason.replace("*", "").replace("_", " ").strip()
                report_lines.append(f"⚠️ *Hold Reason:* {clean_reason}")

            report_lines.append("\n📅 *Upcoming High-Impact Red Folder Events:*")
            if report.events:
                for ev in report.events:
                    t_utc = ev.time_utc[:16].replace("T", " ")
                    report_lines.append(f"• `{t_utc} UTC` | *{ev.country}* | {ev.title}")
            else:
                report_lines.append("• _No upcoming high-impact events on this week's calendar._")

            report_lines.append("━━━━━━━━━━━━━━━━━━━━━━━")
            await safe_reply(update.message, "\n".join(report_lines), reply_markup=reply_markup)
        else:
            await safe_reply(update.message, f"❌ Failed to fetch calendar: {report.error}", reply_markup=reply_markup)
        return MARKETS_MENU

    else:
        reply_markup = ReplyKeyboardMarkup(markets_menu_keyboard, resize_keyboard=True)
        await safe_reply(
            update.message,
            "Invalid choice. Please choose from the Markets Agent menu.",
            reply_markup=reply_markup,
        )
        return MARKETS_MENU


async def receive_markets_symbol(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Receives custom or selected pair symbol from user and runs analysis."""
    text = text_of(update).strip()
    if text.startswith("0") or "back" in text.lower() or "cancel" in text.lower():
        reply_markup = ReplyKeyboardMarkup(markets_menu_keyboard, resize_keyboard=True)
        await safe_reply(update.message, "Returned to the Markets menu.", reply_markup=reply_markup)
        return MARKETS_MENU

    return await run_markets_analysis(update, context, text)


async def check_market_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles the /check_market [PAIR] command (defaults to Gold / XAUUSD)."""
    pair = markets_core.normalize_pair(context.args[0] if context.args else None)
    await safe_reply(update.message, f"⏳ Running quantitative market check for *{pair}*...")
    result = await markets_core.scan(pair)
    if not result.ok or result.setup is None:
        await safe_reply(update.message, f"❌ Failed to analyze market for {pair}: {result.error}")
        return

    await send_scan(update.message, result.setup, _remember_setup(result.setup))


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global scheduler
    reply_markup = ReplyKeyboardMarkup(
        main_menu_keyboard(), resize_keyboard=True, one_time_keyboard=False
    )
    await message_of(update).reply_text(
        "=== Welcome to Chronos Master Orchestrator ===\nWhich agent do you want to use?",
        reply_markup=reply_markup,
    )
    return MAIN_MENU


async def _enter_social(update: Update, context: ContextTypes.DEFAULT_TYPE):
    reply_markup = ReplyKeyboardMarkup(social_menu_keyboard, resize_keyboard=True, one_time_keyboard=False)
    await message_of(update).reply_text("--- Social Agent Menu ---\nWhat do you want to do for today?", reply_markup=reply_markup)
    return SOCIAL_MENU


async def _enter_jobs(update: Update, context: ContextTypes.DEFAULT_TYPE):
    reply_markup = ReplyKeyboardMarkup(job_seeking_menu_keyboard, resize_keyboard=True, one_time_keyboard=False)
    await message_of(update).reply_text("--- Job Seeking Agent Menu ---\nWhat do you want to do?", reply_markup=reply_markup)
    return JOB_SEEKING_MENU


async def _enter_markets(update: Update, context: ContextTypes.DEFAULT_TYPE):
    reply_markup = ReplyKeyboardMarkup(markets_menu_keyboard, resize_keyboard=True, one_time_keyboard=False)
    await safe_reply(update.message, "--- 📈 Markets Agent Menu ---\nChoose an action:", reply_markup=reply_markup)
    return MARKETS_MENU


async def _enter_chat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await message_of(update).reply_text(
        "🤖 <b>Welcome to the General AI Chatbot!</b>\n\n"
        "• You can type normal messages.\n"
        "• You can send Voice Notes and I will transcribe/listen to them.\n"
        "• You can send Images and I will analyze them.\n\n"
        "<i>Type /clear to reset memory, or 0 to exit.</i>",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardRemove(),
    )
    return CHAT_MENU


# How each agent opens in Telegram. An agent with a manifest but no entry here
# (a new plug-in, or one still being built) shows its description instead.
async def briefing_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/briefing: today's calendar, email, approvals and markets."""
    from core import briefing as briefing_core

    await safe_reply(update.message, "⏳ Reading your calendar and inbox...")
    await safe_reply(update.message, await briefing_core.daily(), parse_mode="Markdown")


async def _enter_briefing(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await briefing_command(update, context)
    reply_markup = ReplyKeyboardMarkup(main_menu_keyboard(), resize_keyboard=True, one_time_keyboard=False)
    await safe_reply(update.message, "=== Chronos Master Menu ===\nWhich agent do you want to use?", reply_markup=reply_markup)
    return MAIN_MENU


AGENT_ENTRIES = {
    "social": _enter_social,
    "jobs": _enter_jobs,
    "markets": _enter_markets,
    "daily_updates": _enter_briefing,
    "chat": _enter_chat,
}


async def main_menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = text_of(update) or ""

    if text.strip().startswith("0"):
        await message_of(update).reply_text(
            "Exiting Chronos Master Orchestrator. Goodbye!",
            reply_markup=ReplyKeyboardRemove(),
        )
        return ConversationHandler.END

    agent = agent_for_choice(text)
    if agent is None:
        await message_of(update).reply_text("Invalid choice. Please choose from the keyboard.")
        return MAIN_MENU

    entry = AGENT_ENTRIES.get(agent.name)
    if agent.status != "ready" or entry is None:
        await message_of(update).reply_text(
            f"{agent.label} is still in production.\n{agent.description}\nChoose another agent or exit."
        )
        return MAIN_MENU

    check = registry.check(agent)
    if check.missing_modules:
        extras = " ".join(f"--extra {g}" for g in agent.install_groups)
        await message_of(update).reply_text(
            f"{agent.label} isn't installed (missing: {', '.join(check.missing_modules)}).\n"
            f"Install it with: uv sync {extras}"
        )
        return MAIN_MENU

    return await entry(update, context)


async def chat_menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = text_of(update)
    if text and text.startswith("0"):
        reply_markup = ReplyKeyboardMarkup(main_menu_keyboard(), resize_keyboard=True)
        await safe_reply(update.message, "Returned to Main Menu.", reply_markup=reply_markup)
        return MAIN_MENU

    if text and text.lower() == "/clear":
        agents.chat().clear_memory(str(user_of(update).id))
        await safe_reply(update.message, "🧹 Chat memory cleared!")
        return CHAT_MENU

    await message_of(update).chat.send_action(action="typing")
    media_path = None

    if message_of(update).voice or message_of(update).audio:
        sound = message_of(update).voice or message_of(update).audio
        assert sound is not None  # the branch above checked one of them is there
        file_obj = await sound.get_file()
        media_path = os.path.join(os.getcwd(), f"temp_voice_{uuid.uuid4().hex[:8]}.ogg")
        await file_obj.download_to_drive(media_path)
    elif message_of(update).photo:
        file_obj = await message_of(update).photo[-1].get_file()
        media_path = os.path.join(os.getcwd(), f"temp_photo_{uuid.uuid4().hex[:8]}.jpg")
        await file_obj.download_to_drive(media_path)
        text = message_of(update).caption

    if not text and not media_path:
        return CHAT_MENU

    try:
        reply_text = await agents.chat().chat(
            user_id=user_of(update).id,
            message=text,
            media_path=media_path
        )
        await safe_reply(update.message, reply_text, parse_mode="HTML")
    except Exception as e:
        logger.error(f"ChatAgent error: {e}")
        await safe_reply(update.message, f"❌ Error: {e}")
    finally:
        if media_path and os.path.exists(media_path):
            os.remove(media_path)

    return CHAT_MENU


async def social_menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = text_of(update)

    if text.startswith("0"):
        reply_markup = ReplyKeyboardMarkup(
            main_menu_keyboard(), resize_keyboard=True, one_time_keyboard=False
        )
        await message_of(update).reply_text(
            "=== Welcome to Chronos Master Orchestrator ===\nWhich agent do you want to use?",
            reply_markup=reply_markup,
        )
        return MAIN_MENU

    elif text.startswith("1"):
        await message_of(update).reply_text(
            "⏳ Generating News draft. This might take a minute...",
            reply_markup=ReplyKeyboardRemove(),
        )
        try:
            draft = await agents.social().generate_news_draft()
            store(context)["draft"] = social_core.save(draft, replaces=store(context).get("draft"))
            msg = f"📝 *NEWS DRAFT GENERATED*\n\n*News Text:*\n{draft['news_text']}\n\n*X Post:*\n{draft['x_post_text']}\n\n*Meta Caption:*\n{draft['caption']}"
            reply_markup = ReplyKeyboardMarkup(
                review_keyboard, resize_keyboard=True, one_time_keyboard=False
            )
            await safe_reply(
                update.message, msg, reply_markup=reply_markup
            )
            return REVIEW_POST
        except Exception as e:
            await message_of(update).reply_text(f"❌ Error: {e}")

    elif text.startswith("2"):
        await message_of(update).reply_text(
            "⏳ Generating Serious Advice draft...", reply_markup=ReplyKeyboardRemove()
        )
        try:
            draft = await agents.social().generate_serious_draft()
            store(context)["draft"] = social_core.save(draft, replaces=store(context).get("draft"))
            msg = f"📝 *SERIOUS DRAFT GENERATED*\n\n*Image Quote:*\n{draft['quote']}\n\n*X Post:*\n{draft['x_post_text']}\n\n*Meta Caption:*\n{draft['caption']}"
            reply_markup = ReplyKeyboardMarkup(
                review_keyboard, resize_keyboard=True, one_time_keyboard=False
            )
            await safe_reply(
                update.message, msg, reply_markup=reply_markup
            )
            return REVIEW_POST
        except Exception as e:
            await message_of(update).reply_text(f"❌ Error: {e}")

    elif text.startswith("3"):
        await message_of(update).reply_text(
            "⏳ Generating Persona Quote draft...", reply_markup=ReplyKeyboardRemove()
        )
        try:
            draft = await agents.social().generate_persona_draft()
            if draft is None:
                raise RuntimeError("no draft was generated")
            store(context)["draft"] = social_core.save(draft, replaces=store(context).get("draft"))
            msg = f"📝 *PERSONA DRAFT GENERATED*\n\n*Image Quote:*\n{draft['quote']}\n\n*X Post:*\n{draft['x_post_text']}\n\n*Meta Caption:*\n{draft['caption']}"
            msg += _critic_note(draft)
            reply_markup = ReplyKeyboardMarkup(
                review_keyboard, resize_keyboard=True, one_time_keyboard=False
            )
            await safe_reply(
                update.message, msg, reply_markup=reply_markup
            )
            return REVIEW_POST
        except Exception as e:
            await message_of(update).reply_text(f"❌ Error: {e}")

    elif text.startswith("4"):
        await message_of(update).reply_text(
            "⏳ Checking for breaking news...", reply_markup=ReplyKeyboardRemove()
        )
        try:
            draft = await agents.social().generate_persona_draft(check_events=True)
            if draft:
                store(context)["draft"] = social_core.save(draft, replaces=store(context).get("draft"))
                msg = f"🚨 *BREAKING NEWS DRAFT GENERATED!*\n\n*Image Quote:*\n{draft['quote']}\n\n*X Post:*\n{draft['x_post_text']}\n\n*Meta Caption:*\n{draft['caption']}"
                msg += _critic_note(draft)
                reply_markup = ReplyKeyboardMarkup(
                    review_keyboard, resize_keyboard=True, one_time_keyboard=False
                )
                await safe_reply(
                    update.message, msg, reply_markup=reply_markup
                )
                return REVIEW_POST
            else:
                await message_of(update).reply_text("ℹ️ No breaking news found.")
        except Exception as e:
            await message_of(update).reply_text(f"❌ Error: {e}")

    elif text.startswith("5"):
        await message_of(update).reply_text(
            "⚠️ 'Run all pipelines' is currently disabled in manual review mode. Please run pipelines individually.",
            reply_markup=ReplyKeyboardRemove(),
        )

    elif text.startswith("6"):
        reply_markup = ReplyKeyboardMarkup(
            manual_type_keyboard, resize_keyboard=True, one_time_keyboard=True
        )
        await message_of(update).reply_text(
            "--- Manual Custom Post ---\nChoose post type:", reply_markup=reply_markup
        )
        return MANUAL_TYPE

    elif text.startswith("7"):
        await message_of(update).reply_text(
            "⏳ Generating Video Reel Meme draft...", reply_markup=ReplyKeyboardRemove()
        )
        try:
            draft = await agents.social().generate_video_draft()
            store(context)["draft"] = social_core.save(draft, replaces=store(context).get("draft"))
            msg = f"📝 *VIDEO DRAFT GENERATED*\n\n*Overlay Text:*\n{draft['overlay_text']}\n\n*Caption:*\n{draft['caption']}\n\n*Hashtags:*\n{draft['hashtags']}"
            reply_markup = ReplyKeyboardMarkup(
                review_keyboard, resize_keyboard=True, one_time_keyboard=False
            )
            if "template_video" in draft and os.path.exists(draft["template_video"]):
                with open(draft["template_video"], "rb") as vfile:
                    await safe_reply_video(
                        update.message,
                        video=vfile,
                        caption=msg,
                        read_timeout=180,
                        write_timeout=180,
                        connect_timeout=180,
                        reply_markup=reply_markup,
                    )
            else:
                await safe_reply(
                    update.message, msg, reply_markup=reply_markup
                )
            return REVIEW_POST
        except Exception as e:
            await message_of(update).reply_text(f"❌ Error: {e}")

    elif text.startswith("8"):
        failed = social_core.failed_upload()
        if not failed:
            await message_of(update).reply_text("ℹ️ There are no failed uploads to retry!")
            return SOCIAL_MENU

        await message_of(update).reply_text(
            "⏳ Retrying failed network uploads...", reply_markup=ReplyKeyboardRemove()
        )

        stored = failed.result or {}
        caption = stored.get("caption", "")
        media_path = stored.get("media_path", "")
        x_post_text = stored.get("x_post_text") or caption
        networks = social_core.normalize_networks(stored.get("networks"))
        is_video = bool(media_path and media_path.endswith(".mp4"))

        try:
            publisher = agents.social().publisher
            if not networks["x"]:
                if is_video:
                    networks["x"] = await publisher.post_video_to_x(x_post_text, media_path)
                else:
                    networks["x"] = await publisher.post_to_x_stealth(x_post_text, image_path=media_path)

            # Only the Meta destinations that failed: never post to Facebook twice
            meta_targets = tuple(n for n in ("facebook", "instagram") if not networks[n])
            if meta_targets:
                send: Callable[..., dict] = publisher.post_reel_to_meta if is_video else publisher.post_to_meta
                networks.update(await asyncio.to_thread(send, caption, media_path, targets=meta_targets))

            networks = {k: bool(v) for k, v in networks.items()}
            await message_of(update).reply_text(
                f"✅ *Retry Complete!*\n\n{_network_lines(networks)}", parse_mode="Markdown"
            )
            social_core.record_retry(failed.id, networks)
        except Exception as e:
            await message_of(update).reply_text(f"❌ Error: {e}")

    elif text.startswith("9"):
        await message_of(update).reply_text(
            "🔗 Please send the URL of the video you want to download or clip:",
            reply_markup=ReplyKeyboardRemove(),
        )
        return CLIP_URL

    else:
        await message_of(update).reply_text(
            "Invalid choice. Please choose from the keyboard."
        )
        return SOCIAL_MENU

    # Return to social menu on non-halting actions
    reply_markup = ReplyKeyboardMarkup(
        social_menu_keyboard, resize_keyboard=True, one_time_keyboard=False
    )
    await message_of(update).reply_text(
        "--- Social Agent Menu ---\nWhat do you want to do next?",
        reply_markup=reply_markup,
    )
    return SOCIAL_MENU


async def drafts_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/drafts: reopen the newest social draft still waiting for review (they survive restarts)."""
    waiting = social_core.pending()
    if not waiting:
        reply_markup = ReplyKeyboardMarkup(main_menu_keyboard(), resize_keyboard=True)
        await message_of(update).reply_text("ℹ️ No social drafts are waiting for review.", reply_markup=reply_markup)
        return MAIN_MENU

    draft = social_core.resume(waiting[0])
    store(context)["draft"] = draft
    val = draft.get("quote") or draft.get("news_text") or draft.get("overlay_text")
    more = f"\n\n_{len(waiting) - 1} more waiting; run /drafts again after this one._" if len(waiting) > 1 else ""
    msg = (
        f"📝 *DRAFT WAITING FOR REVIEW* ({draft.get('type', 'post')})\n\n*Image/News/Overlay Text:*\n{val}"
        f"\n\n*X Post:*\n{draft.get('x_post_text', '')}\n\n*Meta Caption:*\n{draft.get('caption', '')}{more}"
    )
    reply_markup = ReplyKeyboardMarkup(review_keyboard, resize_keyboard=True, one_time_keyboard=False)
    await safe_reply(update.message, msg, reply_markup=reply_markup)
    return REVIEW_POST


def reply_card(draft) -> tuple[str, InlineKeyboardMarkup]:
    """Telegram card for a drafted reply to a mention on X."""
    p = draft.payload
    text = (
        f"💬 *Reply to @{p.get('author', 'user')} on X*\n\n"
        f"*They wrote:*\n{p.get('tweet_text', '')}\n\n"
        f"*Draft reply:*\n{p.get('reply_text', '')}\n\n"
        "_Nothing is sent until you tap Send. This draft expires in 24 hours._"
    )
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Send reply", callback_data=f"xreply_send_{draft.id}"),
        InlineKeyboardButton("❌ Discard", callback_data=f"xreply_discard_{draft.id}"),
    ]])
    return text, keyboard


async def _send_reply_card(message, reply_id: str) -> None:
    draft = social_core.open_reply(reply_id)
    if draft:
        text, keyboard = reply_card(draft)
        await safe_reply(message, text, reply_markup=keyboard)


def _network_lines(networks: dict) -> str:
    """One status line per destination, e.g. "X ✅ · Facebook ✅ · Instagram ❌ FAILED"."""
    names = {"x": "X", "facebook": "Facebook", "instagram": "Instagram"}
    return " · ".join(f"{names[n]} {'✅' if ok else '❌ FAILED'}" for n, ok in networks.items())


def _critic_note(draft: dict) -> str:
    """A warning line when the Critic didn't approve a persona draft."""
    verdict = draft.get("critic")
    if verdict == "unavailable":
        return "\n\n⚠️ _The Critic couldn't review this draft. Check it carefully before approving._"
    if verdict == "rejected":
        reason = draft.get("critic_feedback") or "no reason given"
        return f"\n\n⚠️ _The Critic rejected all 3 attempts. Last feedback: {reason}_"
    return ""


# --- DRAFT REVIEW LOGIC ---
async def review_post_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = text_of(update)
    draft = store(context).get("draft")

    if not draft:
        reply_markup = ReplyKeyboardMarkup(
            social_menu_keyboard, resize_keyboard=True, one_time_keyboard=False
        )
        await message_of(update).reply_text(
            "No draft found. Back to menu.", reply_markup=reply_markup
        )
        return SOCIAL_MENU

    if text.startswith("✅"):
        await message_of(update).reply_text(
            "⏳ Rendering media and publishing approved post...",
            reply_markup=ReplyKeyboardRemove(),
        )
        try:
            result = await agents.social().publish_approved_post(draft)
            networks = social_core.normalize_networks(
                result.get("networks") or {"x": result.get("x_success", True), "meta": result.get("meta_success", True)}
            )
            if draft["type"] == "video":
                msg = f"✅ *Pipeline Complete!*\n\n{_network_lines(networks)}\n\n*Caption:*\n{result.get('meta_caption', '')}"
            else:
                msg = (
                    f"✅ *Pipeline Complete!*\n\n{_network_lines(networks)}\n\n*X Post:*\n{result.get('x_post_text', '')}"
                    f"\n\n*Meta Caption:*\n{result.get('meta_caption', '')}"
                )
            if not all(networks.values()):
                msg += "\n\n_Use 'Retry Failed Network Uploads' in the Social menu to resend only to the failed ones._"

            social_core.record_publish(draft, result)
            media_path = result.get("image_path")
            if media_path:
                with open(media_path, "rb") as media:
                    if media_path.endswith(".mp4"):
                        await message_of(update).reply_video(
                            video=media,
                            caption=msg,
                            parse_mode="Markdown",
                            read_timeout=180,
                            write_timeout=180,
                            connect_timeout=180,
                        )
                    else:
                        await message_of(update).reply_photo(
                            photo=media,
                            caption=msg,
                            parse_mode="Markdown",
                            read_timeout=180,
                            write_timeout=180,
                            connect_timeout=180,
                        )
            for reply_id in result.get("reply_drafts", []):
                await _send_reply_card(update.message, reply_id)
        except Exception as e:
            await message_of(update).reply_text(f"❌ Error: {e}")

        reply_markup = ReplyKeyboardMarkup(
            social_menu_keyboard, resize_keyboard=True, one_time_keyboard=False
        )
        await message_of(update).reply_text(
            "--- Social Agent Menu ---\nWhat do you want to do next?",
            reply_markup=reply_markup,
        )
        return SOCIAL_MENU

    elif "Edit Image Quote" in text or "Edit News Text" in text:
        val = draft.get("quote") or draft.get("news_text") or draft.get("overlay_text")
        await message_of(update).reply_text(
            f"Current text: {val}\n\nPlease reply with the new text:",
            reply_markup=ReplyKeyboardRemove(),
        )
        return EDIT_QUOTE

    elif "Edit X Post Text" in text:
        await message_of(update).reply_text(
            f"Current text: {draft.get('x_post_text', '')}\n\nPlease reply with the new text:",
            reply_markup=ReplyKeyboardRemove(),
        )
        return EDIT_X_POST

    elif "Edit Meta Caption" in text:
        await message_of(update).reply_text(
            f"Current text: {draft.get('caption', '')}\n\nPlease reply with the new text:",
            reply_markup=ReplyKeyboardRemove(),
        )
        return EDIT_CAPTION

    elif text.startswith("🔄"):
        await message_of(update).reply_text(
            "⏳ Regenerating draft...", reply_markup=ReplyKeyboardRemove()
        )
        try:
            if draft["type"] == "persona":
                new_draft = await agents.social().generate_persona_draft()
            elif draft["type"] == "news":
                new_draft = await agents.social().generate_news_draft()
            elif draft["type"] == "serious":
                new_draft = await agents.social().generate_serious_draft()
            elif draft["type"] == "video":
                new_draft = await agents.social().generate_video_draft()
            else:
                raise ValueError(f"a {draft['type']!r} draft can't be regenerated")
            if new_draft is None:
                raise RuntimeError("no draft was generated")

            store(context)["draft"] = social_core.save(new_draft, replaces=draft)
            val = (
                new_draft.get("quote")
                or new_draft.get("news_text")
                or new_draft.get("overlay_text")
            )
            msg = f"📝 *NEW DRAFT GENERATED*\n\n*Image/News/Overlay Text:*\n{val}\n\n*X Post:*\n{new_draft.get('x_post_text', '')}\n\n*Meta Caption:*\n{new_draft.get('caption', '')}"
            reply_markup = ReplyKeyboardMarkup(
                review_keyboard, resize_keyboard=True, one_time_keyboard=False
            )
            await safe_reply(
                update.message, msg, reply_markup=reply_markup
            )
            return REVIEW_POST
        except Exception as e:
            await message_of(update).reply_text(f"❌ Error: {e}")
            reply_markup = ReplyKeyboardMarkup(
                social_menu_keyboard, resize_keyboard=True, one_time_keyboard=False
            )
            await message_of(update).reply_text(
                "--- Social Agent Menu ---\nWhat do you want to do next?",
                reply_markup=reply_markup,
            )
            return SOCIAL_MENU

    elif text.startswith("🚫"):
        social_core.cancel(draft)
        reply_markup = ReplyKeyboardMarkup(
            social_menu_keyboard, resize_keyboard=True, one_time_keyboard=False
        )
        await message_of(update).reply_text(
            "Canceled. Back to Social Agent Menu.", reply_markup=reply_markup
        )
        return SOCIAL_MENU

    else:
        await message_of(update).reply_text(
            "Invalid choice. Please select from the keyboard."
        )
        return REVIEW_POST


# --- EDIT HANDLERS ---
async def edit_quote_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    draft = store(context)["draft"]
    if "quote" in draft:
        draft["quote"] = text_of(update)
    elif "news_text" in draft:
        draft["news_text"] = text_of(update)
    elif "overlay_text" in draft:
        draft["overlay_text"] = text_of(update)
    social_core.update(draft)

    val = draft.get("quote") or draft.get("news_text") or draft.get("overlay_text")
    msg = f"📝 *DRAFT UPDATED*\n\n*Image/News/Overlay Text:*\n{val}\n\n*X Post:*\n{draft.get('x_post_text', '')}\n\n*Meta Caption:*\n{draft.get('caption', '')}"
    reply_markup = ReplyKeyboardMarkup(
        review_keyboard, resize_keyboard=True, one_time_keyboard=False
    )
    await safe_reply(
        update.message, msg, reply_markup=reply_markup
    )
    return REVIEW_POST


async def edit_x_post_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    draft = store(context)["draft"]
    draft["x_post_text"] = text_of(update)
    social_core.update(draft)

    val = draft.get("quote") or draft.get("news_text") or draft.get("overlay_text")
    msg = f"📝 *DRAFT UPDATED*\n\n*Image/News/Overlay Text:*\n{val}\n\n*X Post:*\n{draft['x_post_text']}\n\n*Meta Caption:*\n{draft.get('caption', '')}"
    reply_markup = ReplyKeyboardMarkup(
        review_keyboard, resize_keyboard=True, one_time_keyboard=False
    )
    await safe_reply(
        update.message, msg, reply_markup=reply_markup
    )
    return REVIEW_POST


async def edit_caption_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    draft = store(context)["draft"]
    draft["caption"] = text_of(update)
    social_core.update(draft)

    val = draft.get("quote") or draft.get("news_text") or draft.get("overlay_text")
    msg = f"📝 *DRAFT UPDATED*\n\n*Image/News/Overlay Text:*\n{val}\n\n*X Post:*\n{draft.get('x_post_text', '')}\n\n*Meta Caption:*\n{draft['caption']}"
    reply_markup = ReplyKeyboardMarkup(
        review_keyboard, resize_keyboard=True, one_time_keyboard=False
    )
    await safe_reply(
        update.message, msg, reply_markup=reply_markup
    )
    return REVIEW_POST


async def manual_type_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = text_of(update)
    if text.startswith("0"):
        reply_markup = ReplyKeyboardMarkup(
            social_menu_keyboard, resize_keyboard=True, one_time_keyboard=False
        )
        await message_of(update).reply_text(
            "Canceled. Back to Social Agent Menu.", reply_markup=reply_markup
        )
        return SOCIAL_MENU
    elif text.startswith("1"):
        await message_of(update).reply_text(
            "✏️ Please send the wording for the quote (this goes on the image and X):",
            reply_markup=ReplyKeyboardRemove(),
        )
        return TEXT_QUOTE
    elif text.startswith("2"):
        await message_of(update).reply_text(
            "📸 Please send the photo you want to post (Make sure to send it as a Photo, not as a File).",
            reply_markup=ReplyKeyboardRemove(),
        )
        return PHOTO_FILE
    elif text.startswith("3"):
        await message_of(update).reply_text(
            "🎬 Please send the raw video template (.mp4) you want to post.",
            reply_markup=ReplyKeyboardRemove(),
        )
        return VIDEO_FILE
    else:
        await message_of(update).reply_text("Invalid choice.")
        return MANUAL_TYPE


# --- MANUAL TEXT LOGIC ---
async def receive_text_quote(update: Update, context: ContextTypes.DEFAULT_TYPE):
    store(context)["quote"] = text_of(update)
    await message_of(update).reply_text(
        "📝 Great! Now send the caption for Instagram and Facebook:"
    )
    return TEXT_CAPTION


async def receive_text_caption(update: Update, context: ContextTypes.DEFAULT_TYPE):
    store(context)["caption"] = text_of(update)
    await message_of(update).reply_text(
        "#️⃣ Finally, send the hashtags for this post (e.g., #trading #crypto):"
    )
    return TEXT_HASHTAGS


async def complete_manual_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    hashtags = text_of(update)
    caption = store(context)["caption"]
    quote = store(context)["quote"]

    full_x_post = f"{quote}\n\n{hashtags}".strip()
    full_meta_caption = f"{caption}\n\n{hashtags}".strip()

    await message_of(update).reply_text("⏳ Rendering image and posting...")
    try:
        image_path = await agents.social().publisher.render_tweet_image(
            quote, filename="manual_quote.png"
        )
        await agents.social().publisher.post_to_x_stealth(full_x_post)
        await asyncio.to_thread(agents.social().publisher.post_to_meta, caption=full_meta_caption, image_path=image_path)

        msg = f"✅ *Manual Text Post Complete!*\n\n*X Post:*\n{full_x_post}\n\n*Meta Caption:*\n{full_meta_caption}"
        with open(image_path, "rb") as photo:
            await safe_reply_photo(
                update.message, photo=photo, caption=msg
            )

    except Exception as e:
        await message_of(update).reply_text(f"❌ Error: {e}")

    reply_markup = ReplyKeyboardMarkup(
        social_menu_keyboard, resize_keyboard=True, one_time_keyboard=False
    )
    await message_of(update).reply_text(
        "--- Social Agent Menu ---\nWhat do you want to do next?",
        reply_markup=reply_markup,
    )
    return SOCIAL_MENU


# --- MANUAL PHOTO LOGIC ---
async def receive_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not message_of(update).photo:
        await message_of(update).reply_text(
            "That doesn't look like a photo. Try again or type /cancel."
        )
        return PHOTO_FILE

    photo_file = await message_of(update).photo[-1].get_file()
    download_path = os.path.join(os.path.dirname(__file__), "temp_telegram_photo.jpg")
    await photo_file.download_to_drive(download_path)
    store(context)["photo_path"] = download_path

    await message_of(update).reply_text(
        "📝 Photo received! Now send the text/caption for this post (goes on X and Meta):"
    )
    return PHOTO_CAPTION


async def receive_photo_caption(update: Update, context: ContextTypes.DEFAULT_TYPE):
    store(context)["caption"] = text_of(update)
    await message_of(update).reply_text(
        "#️⃣ Finally, send the hashtags for this post (e.g., #trading #crypto):"
    )
    return PHOTO_HASHTAGS


async def complete_manual_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    hashtags = text_of(update)
    caption = store(context)["caption"]
    photo_path = store(context)["photo_path"]

    full_caption = f"{caption}\n\n{hashtags}".strip()

    await message_of(update).reply_text("⏳ Rendering Meta template and posting...")
    try:
        rendered_image_path = (
            await agents.social().publisher.render_tweet_with_custom_photo(
                quote_text=caption,
                custom_photo_path=photo_path,
                filename="manual_photo_quote.png",
            )
        )
        await agents.social().publisher.post_to_x_stealth(full_caption, image_path=photo_path)
        await asyncio.to_thread(agents.social().publisher.post_to_meta, caption=full_caption, image_path=rendered_image_path
        )

        msg = f"✅ *Manual Photo Post Complete!*\n\n*X Post & Meta Caption:*\n{full_caption}"
        with open(rendered_image_path, "rb") as photo:
            await safe_reply_photo(
                update.message, photo=photo, caption=msg
            )

        if os.path.exists(photo_path):
            os.remove(photo_path)
    except Exception as e:
        await message_of(update).reply_text(f"❌ Error: {e}")

    reply_markup = ReplyKeyboardMarkup(
        social_menu_keyboard, resize_keyboard=True, one_time_keyboard=False
    )
    await message_of(update).reply_text(
        "--- Social Agent Menu ---\nWhat do you want to do next?",
        reply_markup=reply_markup,
    )
    return SOCIAL_MENU


# --- MANUAL VIDEO LOGIC ---
async def receive_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not message_of(update).video and not message_of(update).document:
        await message_of(update).reply_text(
            "That doesn't look like a video. Try again or type /cancel."
        )
        return VIDEO_FILE

    video_file_obj = message_of(update).video or message_of(update).document
    assert video_file_obj is not None  # checked above: a video or a document
    video_file = await video_file_obj.get_file()
    download_path = os.path.join(os.path.dirname(__file__), "temp_telegram_video.mp4")
    await video_file.download_to_drive(download_path)
    store(context)["video_path"] = download_path

    await message_of(update).reply_text(
        "📝 Video received! Now send the meme quote (overlay text). If you don't want any text on the video, send 'NONE'."
    )
    return VIDEO_QUOTE


async def receive_video_quote(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = text_of(update).strip()
    store(context)["video_quote"] = None if text.upper() == "NONE" else text

    await message_of(update).reply_text(
        "📝 Now send the caption for this video (goes on X and Meta):",
        reply_markup=ReplyKeyboardRemove(),
    )
    return VIDEO_CAPTION


async def receive_video_caption(update: Update, context: ContextTypes.DEFAULT_TYPE):
    store(context)["caption"] = text_of(update)
    await message_of(update).reply_text(
        "#️⃣ Finally, send the hashtags for your video (e.g., #trading #crypto):"
    )
    return VIDEO_HASHTAGS


async def complete_manual_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_hashtags = text_of(update).strip()
    quote = store(context)["video_quote"]
    caption = store(context)["caption"]

    await message_of(update).reply_text(
        "⏳ Rendering your video draft...",
        reply_markup=ReplyKeyboardRemove(),
    )

    try:
        full_caption = f"{caption}\n\n{user_hashtags}".strip()

        draft = {
            "type": "video",
            "overlay_text": quote or "",
            "caption": caption,
            "hashtags": user_hashtags,
            "template_video": store(context)["video_path"],
            "is_manual": True,
        }
        store(context)["draft"] = social_core.save(draft, replaces=store(context).get("draft"))

        msg = f"📝 *CUSTOM VIDEO DRAFT GENERATED*\n\n*Overlay Text:*\n{quote or 'NONE'}\n\n*Meta Caption:*\n{full_caption}"
        reply_markup = ReplyKeyboardMarkup(
            review_keyboard, resize_keyboard=True, one_time_keyboard=False
        )

        with open(draft["template_video"], "rb") as vfile:
            await safe_reply_video(
                update.message,
                video=vfile,
                caption=msg,
                read_timeout=180,
                write_timeout=180,
                connect_timeout=180,
                reply_markup=reply_markup,
            )

        return REVIEW_POST

    except Exception as e:
        logger.error(f"Failed to generate video draft: {e}")
        await message_of(update).reply_text(f"❌ Error: {e}")
        reply_markup = ReplyKeyboardMarkup(
            social_menu_keyboard, resize_keyboard=True, one_time_keyboard=False
        )
        await message_of(update).reply_text(
            "--- Social Agent Menu ---\nWhat do you want to do next?",
            reply_markup=reply_markup,
        )
        return SOCIAL_MENU


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    reply_markup = ReplyKeyboardMarkup(
        main_menu_keyboard(), resize_keyboard=True, one_time_keyboard=False
    )
    await message_of(update).reply_text(
        "🚫 Canceled manual post.", reply_markup=reply_markup
    )
    return MAIN_MENU


async def _process_tailor_cv(update: Update, url_or_text: str):
    is_url = url_or_text.startswith("http://") or url_or_text.startswith("https://")
    label = url_or_text if is_url else "your submitted job description"
    await safe_reply(update.message, f"⏳ Tailoring CV and Cover Letter for {label}...\nThis might take a minute.")

    try:
        from agents.job_seeking.tailor_engine import TailorEngine
        from agents.job_seeking.cover_letter_generator import CoverLetterGenerator
        import uuid
        import os

        # 1. Scrape and generate Cover Letter text
        cover_gen = CoverLetterGenerator()
        letter_text, candidate_data = await cover_gen.generate_text(url_or_text)

        # 2. Get Brand Color
        engine = TailorEngine()
        color_hex = await engine.get_brand_color(url_or_text) if is_url else "#0F52BA"

        # 3. Generate Cover Letter PDF
        cl_pdf_path = await cover_gen.generate_pdf(letter_text, candidate_data, color_hex=color_hex)
        with open(cl_pdf_path, "rb") as pdf_file:
            await message_of(update).reply_document(
                document=pdf_file,
                caption=f"✅ Here is your tailored Cover Letter PDF for {label}.",
            )

        # 4. Generate CV PDF using the exact same candidate_data and brand color
        html_content = engine.render_html_cv(color_hex, candidate_data)
        
        company_name = candidate_data.get('target_company', '').strip()
        safe_company_name = "".join([c for c in company_name if c.isalnum() or c.isspace()]).replace(" ", "_").lower()
        if not safe_company_name:
            safe_company_name = f"company_{uuid.uuid4().hex[:8]}"

        cv_pdf_filename = f"{safe_company_name}_cv.pdf"
        cv_output_path = os.path.join(engine.output_dir, cv_pdf_filename)

        await engine.generate_pdf(html_content, cv_output_path)

        with open(cv_output_path, "rb") as pdf_file:
            await message_of(update).reply_document(
                document=pdf_file,
                caption=f"✅ Here is the tailored CV for {label} (Brand Color: {color_hex}).",
            )

    except Exception as e:
        logger.error(f"Failed to tailor CV and Cover Letter: {e}")
        await safe_reply(update.message, f"❌ Failed to tailor CV and Cover Letter: {e}")

async def tailor_cv_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await safe_reply(update.message, "🔗 Please provide a URL. Usage: /tailor_cv <url>")
        return

    url = context.args[0]
    await _process_tailor_cv(update, url)

    reply_markup = ReplyKeyboardMarkup(
        job_seeking_menu_keyboard, resize_keyboard=True, one_time_keyboard=False
    )
    await safe_reply(update.message, "--- Job Seeking Agent Menu ---\nWhat do you want to do next?", reply_markup=reply_markup)
    return JOB_SEEKING_MENU


async def job_seeking_menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = text_of(update)

    if text.startswith("0"):
        reply_markup = ReplyKeyboardMarkup(
            main_menu_keyboard(), resize_keyboard=True, one_time_keyboard=False
        )
        await message_of(update).reply_text(
            "=== Welcome to Chronos Master Orchestrator ===\nWhich agent do you want to use?",
            reply_markup=reply_markup,
        )
        return MAIN_MENU

    elif text.startswith("1"):
        await message_of(update).reply_text(
            "🔗 Please send the job posting URL you want to tailor your CV and Cover Letter to:",
            reply_markup=ReplyKeyboardRemove(),
        )
        return TAILOR_CV_URL

    elif text.startswith("2"):
        await message_of(update).reply_text(
            "📝 Please paste the raw text / description of the job posting to tailor your CV and Cover Letter:",
            reply_markup=ReplyKeyboardRemove(),
        )
        return TAILOR_CV_TEXT

    elif text.startswith("3"):
        await message_of(update).reply_text(
            "⏳ Scanning remote job boards and matching against your profile...",
            reply_markup=ReplyKeyboardRemove(),
        )
        try:
            from agents.job_seeking.job_scraper import JobScraper
            scraper = JobScraper()
            matches = await scraper.find_matches(force_refresh_profile=True)
            await safe_reply(update.message, matches)
        except Exception as e:
            await message_of(update).reply_text(f"❌ Failed to fetch jobs: {e}")
            
        reply_markup = ReplyKeyboardMarkup(
            job_seeking_menu_keyboard, resize_keyboard=True, one_time_keyboard=False
        )
        await message_of(update).reply_text(
            "--- Job Seeking Agent Menu ---\nWhat do you want to do next?",
            reply_markup=reply_markup,
        )
        return JOB_SEEKING_MENU

    elif text.startswith("4"):
        await message_of(update).reply_text(
            "🔗 Please send the job posting URL or paste the job description to generate interview prep:",
            reply_markup=ReplyKeyboardRemove(),
        )
        return INTERVIEW_PREP_URL

    else:
        await message_of(update).reply_text(
            "Invalid choice. Please select from the keyboard."
        )
        return JOB_SEEKING_MENU


async def receive_cover_letter_url(update: Update, context: ContextTypes.DEFAULT_TYPE):
    url = text_of(update).strip()
    await message_of(update).reply_text(
        f"⏳ Generating cover letter based on {url}...\nThis might take a minute."
    )
    try:
        from agents.job_seeking.cover_letter_generator import CoverLetterGenerator
        from agents.job_seeking.tailor_engine import TailorEngine

        generator = CoverLetterGenerator()
        cover_letter_text, candidate_data = await generator.generate_text(url)

        # Render and send professional PDF letterhead
        engine = TailorEngine()
        color_hex = await engine.get_brand_color(url) if url.startswith("http") else "#0F52BA"
        pdf_path = await generator.generate_pdf(cover_letter_text, candidate_data, color_hex=color_hex)

        with open(pdf_path, "rb") as pdf_file:
            await message_of(update).reply_document(
                document=pdf_file,
                caption=f"✅ Here is your tailored Cover Letter PDF for {url}.",
            )
    except Exception as e:
        logger.error(f"Failed to generate cover letter: {e}")
        await message_of(update).reply_text(f"❌ Failed to generate cover letter: {e}")

    reply_markup = ReplyKeyboardMarkup(
        job_seeking_menu_keyboard, resize_keyboard=True, one_time_keyboard=False
    )
    await message_of(update).reply_text(
        "--- Job Seeking Agent Menu ---\nWhat do you want to do next?",
        reply_markup=reply_markup,
    )
    return JOB_SEEKING_MENU


async def receive_interview_prep_url(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    url = text_of(update).strip()
    await message_of(update).reply_text(
        f"⏳ Generating interview prep based on {url}...\nThis might take a minute."
    )
    try:
        from agents.job_seeking.interview_prep import InterviewPrepBot

        bot = InterviewPrepBot()
        prep_guide = await bot.generate_prep_guide(url)
        await safe_reply(update.message, prep_guide)
    except Exception as e:
        logger.error(f"Failed to generate interview prep: {e}")
        await message_of(update).reply_text(f"❌ Failed to generate interview prep: {e}")

    reply_markup = ReplyKeyboardMarkup(
        job_seeking_menu_keyboard, resize_keyboard=True, one_time_keyboard=False
    )
    await message_of(update).reply_text(
        "--- Job Seeking Agent Menu ---\nWhat do you want to do next?",
        reply_markup=reply_markup,
    )
    return JOB_SEEKING_MENU


async def receive_cv_url(update: Update, context: ContextTypes.DEFAULT_TYPE):
    url = text_of(update).strip()
    await _process_tailor_cv(update, url)

    reply_markup = ReplyKeyboardMarkup(
        job_seeking_menu_keyboard, resize_keyboard=True, one_time_keyboard=False
    )
    await safe_reply(update.message, "--- Job Seeking Agent Menu ---\nWhat do you want to do next?", reply_markup=reply_markup)
    return JOB_SEEKING_MENU


async def receive_cv_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw_text = text_of(update).strip()
    await _process_tailor_cv(update, raw_text)

    reply_markup = ReplyKeyboardMarkup(
        job_seeking_menu_keyboard, resize_keyboard=True, one_time_keyboard=False
    )
    await safe_reply(update.message, "--- Job Seeking Agent Menu ---\nWhat do you want to do next?", reply_markup=reply_markup)
    return JOB_SEEKING_MENU


async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = query_of(update)
    await query.answer()
    data = query.data or ""
    if data.startswith("forex_"):  # buttons on cards sent before the Forex agent became Markets
        data = "markets_" + data[len("forex_"):]
    
    if data.startswith("xreply_send_"):
        reply_id = data.replace("xreply_send_", "")
        draft = social_core.open_reply(reply_id)
        if not draft:
            await safe_edit_message_text(query, "⚠️ This reply has expired or was already handled.")
            return
        if DRY_RUN:
            await safe_edit_message_text(query, "🧪 DRY_RUN is on, so the reply was not sent. It stays in your drafts.")
            return
        sent = await agents.social().publisher.reply_on_x(draft.payload["reply_text"], draft.payload["tweet_id"])
        social_core.record_reply(reply_id, sent)
        author = draft.payload.get("author", "user")
        await safe_edit_message_text(
            query, f"✅ Replied to @{author} on X." if sent else f"❌ Couldn't send the reply to @{author}. Check the logs."
        )

    elif data.startswith("xreply_discard_"):
        social_core.discard_reply(data.replace("xreply_discard_", ""))
        await safe_edit_message_text(query, "🗑️ Reply discarded.")

    elif data.startswith("markets_approve_"):
        setup_id = data.replace("markets_approve_", "")
        setup_data = markets_core.approve_idea(setup_id)
        if not setup_data:
            await safe_edit_message_text(query, "⚠️ This setup has expired or was already handled. Run `/check_market` to refresh.")
            return

        pair = setup_data.get("pair", "UNKNOWN")
        bias = setup_data.get("market_bias", "")
        levels = setup_data.get("key_levels", {})
        risk = setup_data.get("risk_evaluation", {})

        approved_msg = (
            f"✅ *TRADE SETUP APPROVED & LOGGED TO JOURNAL*\n\n"
            f"• *Asset:* `{pair}`\n"
            f"• *Bias:* `{bias}`\n"
            f"• *Entry 1 / Entry 2:* `{levels.get('entry_1_aggressive_fvg')}` / `{levels.get('entry_2_extreme_ob')}`\n"
            f"• *Stop Loss:* `{levels.get('stop_loss')}`\n"
            f"• *Target 1 / Target 2:* `{levels.get('target_1')}` / `{levels.get('target_2')}`\n"
            f"• *Risk:* `{risk.get('actual_risk_pct', 1.0):.2f}%` (${risk.get('actual_risk_dollars', 100.0):.2f})\n"
            f"• *Position Size:* `{risk.get('recommended_lots', 0.01):.2f} Lots`\n"
            f"• *Risk/Reward:* `1:{risk.get('risk_reward_ratio', 2.0):.2f}`\n\n"
            f"📝 *Status:* Setup logged to Agent Memory for execution monitoring."
        )
        await safe_edit_message_text(query, approved_msg)

    elif data.startswith("markets_dismiss_"):
        setup_id = data.replace("markets_dismiss_", "")
        markets_core.dismiss_idea(setup_id)
        await safe_edit_message_text(query, "🚫 *Market setup dismissed.*")

    elif data.startswith("markets_refresh_"):
        pair = data.replace("markets_refresh_", "")
        await safe_edit_message_text(query, f"⏳ Refreshing quantitative market analysis for *{pair}*...")
        result = await markets_core.scan(pair)
        if result.ok and result.setup is not None:
            new_setup_id = _remember_setup(result.setup)
            card_text, reply_markup = format_markets_card(result.setup, new_setup_id)
            await safe_edit_message_text(query, card_text, reply_markup=reply_markup)
            chart = result.setup.get("chart_path")
            if chart and os.path.exists(chart) and isinstance(query.message, Message):
                try:
                    with open(chart, "rb") as f:
                        await query.message.reply_photo(photo=f, caption=f"{result.setup.get('pair', '')}: refreshed chart")
                except Exception as e:
                    logger.warning(f"Couldn't send the chart: {e}")
        else:
            await safe_edit_message_text(query, f"❌ Failed to refresh {pair}: {result.error}")

async def owner_only_gate(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Runs before every other handler. Drops any update not sent by the owner,
    in a private chat with the owner, so strangers can't use the bot, post to
    your accounts, or redirect scheduler alerts."""
    user = getattr(update, "effective_user", None)
    chat = getattr(update, "effective_chat", None)
    if (
        user is None
        or user.id != OWNER_TELEGRAM_ID
        or (chat is not None and chat.id != OWNER_TELEGRAM_ID)
    ):
        logger.warning(
            "Blocked update from non-owner user_id=%s chat_id=%s",
            getattr(user, "id", None),
            getattr(chat, "id", None),
        )
        raise ApplicationHandlerStop


def _log_startup_environment() -> None:
    """Log which optional agent keys from .env are active (key names only, never values)."""
    for manifest in registry.enabled_agents():
        c = registry.check(manifest)
        if c.configured_optional:
            logger.info("%s optional keys loaded: %s", manifest.name, ", ".join(c.configured_optional))


def _first_run_setup() -> None:
    """No bot token or owner yet: open the setup page (when someone is at the keyboard)."""
    import sys

    if sys.stdin.isatty():
        print("Chronos isn't set up yet: opening the setup page in your browser...")
        from core import setup

        setup.run()
        print("Now start Chronos again: uv run python orchestrator/telegram_orchestrator.py")
    else:
        print("Chronos isn't set up yet. On the host, run: uv run python -m core.setup")


def main():
    global scheduler
    if not TELEGRAM_BOT_TOKEN or OWNER_TELEGRAM_ID is None:
        _first_run_setup()
        return
    if not TELEGRAM_BOT_TOKEN:
        print("TELEGRAM_BOT_TOKEN is not set in .env!")
        return
    if OWNER_TELEGRAM_ID is None:
        print("OWNER_TELEGRAM_ID is not set in .env! Refusing to start an unprotected bot.")
        return
    _log_startup_environment()
    from core import secrets

    secrets.migrate_legacy()  # old login-session files move into data/secrets (once)
    owner_id: int = OWNER_TELEGRAM_ID  # checked above: never None here

    async def post_init(application):
        global scheduler
        scheduler = AutonomousScheduler(application)
        # Alerts always go to the owner's private chat, whatever was saved before.
        scheduler.set_target_chat_id(owner_id)
        asyncio.create_task(scheduler.start_loop())

    # Set long timeouts so image rendering and posting doesn't time out the bot
    application = (
        ApplicationBuilder()
        .token(TELEGRAM_BOT_TOKEN)
        .read_timeout(300)
        .write_timeout(300)
        .connect_timeout(300)
        .pool_timeout(300)
        .post_init(post_init)
        .build()
    )

    conv_handler = ConversationHandler(
        entry_points=[
            CommandHandler("start", start),
            CommandHandler("clip", for_agent("social", clip_command_start)),
            CommandHandler("tailor_cv", for_agent("jobs", tailor_cv_command)),
            CommandHandler("check_market", for_agent("markets", check_market_command)),
            CommandHandler("journal", for_agent("markets", journal_command)),
            CommandHandler("check_entry", for_agent("markets", check_entry_command)),
            CommandHandler("briefing", for_agent("daily_updates", briefing_command)),
            CommandHandler("drafts", for_agent("social", drafts_command)),
        ],
        states={
            MAIN_MENU: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, main_menu_handler)
            ],
            SOCIAL_MENU: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, social_menu_handler)
            ],
            MANUAL_TYPE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, manual_type_handler)
            ],
            REVIEW_POST: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, review_post_handler)
            ],
            EDIT_QUOTE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, edit_quote_handler)
            ],
            EDIT_X_POST: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, edit_x_post_handler)
            ],
            EDIT_CAPTION: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, edit_caption_handler)
            ],
            TEXT_QUOTE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_text_quote)
            ],
            TEXT_CAPTION: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_text_caption)
            ],
            TEXT_HASHTAGS: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, complete_manual_text)
            ],
            PHOTO_FILE: [MessageHandler(filters.PHOTO, receive_photo)],
            PHOTO_CAPTION: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_photo_caption)
            ],
            PHOTO_HASHTAGS: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, complete_manual_photo)
            ],
            VIDEO_FILE: [
                MessageHandler(filters.VIDEO | filters.Document.VIDEO, receive_video)
            ],
            VIDEO_QUOTE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_video_quote)
            ],
            VIDEO_CAPTION: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_video_caption)
            ],
            VIDEO_HASHTAGS: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, complete_manual_video)
            ],
            CLIP_URL: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_clip_url)
            ],
            CLIP_TYPE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, handle_clip_type)
            ],
            CLIP_START: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_clip_start)
            ],
            CLIP_END: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_clip_end)
            ],
            JOB_SEEKING_MENU: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, job_seeking_menu_handler
                )
            ],
            TAILOR_CV_URL: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_cv_url)
            ],
            TAILOR_CV_TEXT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_cv_text)
            ],
            INTERVIEW_PREP_URL: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, receive_interview_prep_url
                )
            ],
            MARKETS_MENU: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, markets_menu_handler)
            ],
            MARKETS_CUSTOM_PAIR: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_markets_symbol)
            ],
            MARKETS_ENTRY_CHECK: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_entry_check)
            ],
            CHAT_MENU: [
                MessageHandler(filters.ALL & ~filters.COMMAND, chat_menu_handler),
                CommandHandler("clear", chat_menu_handler)
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
            CommandHandler("start", start),
            CommandHandler("tailor_cv", for_agent("jobs", tailor_cv_command)),
            CommandHandler("check_market", for_agent("markets", check_market_command)),
            CommandHandler("journal", for_agent("markets", journal_command)),
            CommandHandler("check_entry", for_agent("markets", check_entry_command)),
            CommandHandler("briefing", for_agent("daily_updates", briefing_command)),
            CommandHandler("drafts", for_agent("social", drafts_command)),
        ],
        allow_reentry=True,
    )

    # group=-1 runs first; it stops every update that isn't from the owner.
    application.add_handler(TypeHandler(Update, owner_only_gate), group=-1)
    application.add_handler(CommandHandler("check_market", for_agent("markets", check_market_command)))
    application.add_handler(CommandHandler("journal", for_agent("markets", journal_command)))
    application.add_handler(CommandHandler("check_entry", for_agent("markets", check_entry_command)))
    application.add_handler(CommandHandler("briefing", for_agent("daily_updates", briefing_command)))
    application.add_handler(CallbackQueryHandler(handle_callback_query))
    application.add_handler(conv_handler)

    async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        logger.error(f"Exception while handling an update: {context.error}")

    application.add_error_handler(error_handler)
    print("🤖 Telegram Orchestrator is running...")
    application.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
