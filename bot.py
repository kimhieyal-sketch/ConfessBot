import os
import re
import time
import json
import hashlib
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands

# ---------- Environment / Settings ----------
TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "")
GUILD_ID = int(os.environ.get("GUILD_ID", "0"))  # optional; speeds up command sync for one server

# Defaults set to your provided channel IDs; can be overridden by env vars or /confess-setup
CONFESSIONS_CHANNEL_ID = int(os.environ.get("CONFESSIONS_CHANNEL_ID", "1416378443586736190"))
MOD_QUEUE_CHANNEL_ID   = int(os.environ.get("MOD_QUEUE_CHANNEL_ID", "1416378735644381245"))

SECRET_SALT = os.environ.get("SECRET_SALT", "change-me")
RATE_LIMIT_SECONDS = int(os.environ.get("RATE_LIMIT_SECONDS", "10800"))  # 3 hours
ENABLE_THREAD = os.environ.get("ENABLE_THREAD", "1") == "1"
RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "7"))  # auto-delete after 7 days

DATA_FILE = os.environ.get("DATA_FILE", "confessions_store.json")
BAN_FILE = os.environ.get("BAN_FILE", "banned_hashes.json")
BLOCK_LINKS = os.environ.get("BLOCK_LINKS", "1") == "1"

# Basic banned words list (extend as you wish; comma-separated via env BANNED_WORDS)
BANNED_WORDS = set(w.strip().lower() for w in os.environ.get(
    "BANNED_WORDS",
    "fuck,shit,slur1,slur2,נאצי,זונה"
).split(","))

LINK_RE = re.compile(r"https?://|www\.", re.IGNORECASE)

# ---------- Data helpers ----------
def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default

def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

store = load_json(DATA_FILE, {"items": []})          # [{text, ts_iso, hash}]
banned = set(load_json(BAN_FILE, []))                # set of hashes
last_time_by_hash = {}                               # hash -> epoch seconds

def now_iso():
    return datetime.now(timezone.utc).isoformat()

def cutoff_dt():
    return datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)

def prune_old():
    cutoff = cutoff_dt()
    store["items"] = [
        it for it in store["items"]
        if datetime.fromisoformat(it["ts_iso"]) >= cutoff
    ]
    save_json(DATA_FILE, store)

def user_hash(user_id: int) -> str:
    m = hashlib.sha256()
    m.update(f"{user_id}:{SECRET_SALT}".encode("utf-8"))
    return m.hexdigest()[:16]  # short and useful

def violates_filters(text: str) -> str | None:
    t = text.lower()
    for w in BANNED_WORDS:
        if w and w in t:
            return f"מילה אסורה: {w}"
    if BLOCK_LINKS and LINK_RE.search(text):
        return "קישורים אינם מותרים בוידויים."
    return None

# ---------- Bot ----------
intents = discord.Intents.default()
intents.message_content = True  # for future DM features if needed
bot = commands.Bot(command_prefix="!", intents=intents)
tree = bot.tree

# ---------- Views (Approve / Reject) ----------
class ApproveRejectView(discord.ui.View):
    def __init__(self, payload: dict, timeout: float = 3600):
        super().__init__(timeout=timeout)
        self.payload = payload  # {"text","hash","submitted_ts"}

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.success)
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        ch = bot.get_channel(CONFESSIONS_CHANNEL_ID)
        if not ch:
            return await interaction.followup.send("ערוץ וידויים לא מוגדר.", ephemeral=True)

        emb = discord.Embed(
            title="וידוי חדש",
            description=self.payload["text"],
            timestamp=datetime.now(timezone.utc),
            color=discord.Color.blurple()
        )
        emb.set_footer(text=f"אנונימי · hash:{self.payload['hash']}")

        msg = await ch.send(embed=emb)
        if ENABLE_THREAD:
            try:
                await msg.create_thread(name="תגובות אנונימיות", auto_archive_duration=1440)
            except Exception:
                pass

        await interaction.followup.send("✅ אושר ופורסם.", ephemeral=True)
        try:
            await interaction.message.edit(view=None)
        except Exception:
            pass

    @discord.ui.button(label="Reject", style=discord.ButtonStyle.danger)
    async def reject(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("❌ נדחה.", ephemeral=True)
        try:
            await interaction.message.edit(view=None)
        except Exception:
            pass

# ---------- Modal (submit confession) ----------
class ConfessModal(discord.ui.Modal, title="וידוי אנונימי"):
    confess_text = discord.ui.TextInput(
        label="ספר/י הכל (יש חוקים…)",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=1800,
        placeholder="הפסדתי על TSLA… מה למדתי מזה? וכו'"
    )

    def __init__(self, author_id: int):
        super().__init__()
        self.author_id = author_id

    async def on_submit(self, interaction: discord.Interaction):
        uhash = user_hash(self.author_id)
        if uhash in banned:
            return await interaction.response.send_message("חסום/ה מהגשת וידויים.", ephemeral=True)

        now = time.time()
        last = last_time_by_hash.get(uhash, 0)
        delta = now - last
        if delta < RATE_LIMIT_SECONDS:
            wait = int(RATE_LIMIT_SECONDS - delta)
            return await interaction.response.send_message(
                f"רק רגע… אפשר לשלוח וידוי נוסף בעוד ~{wait} שניות.",
                ephemeral=True
            )

        text = str(self.confess_text.value).strip()
        if not text:
            return await interaction.response.send_message("וידוי ריק.", ephemeral=True)

        viol = violates_filters(text)
        if viol:
            return await interaction.response.send_message(f"לא פורסם: {viol}", ephemeral=True)

        item = {"text": text, "ts_iso": now_iso(), "hash": uhash}
        store["items"].append(item)
        prune_old()
        save_json(DATA_FILE, store)
        last_time_by_hash[uhash] = now

        qch = bot.get_channel(MOD_QUEUE_CHANNEL_ID)
        if not qch:
            return await interaction.response.send_message(
                "שגיאת הגדרות: ערוץ מודרציה לא מוגדר.", ephemeral=True
            )

        emb = discord.Embed(
            title="וידוי ממתין לאישור",
            description=text,
            timestamp=datetime.now(timezone.utc),
            color=discord.Color.orange()
        )
        emb.set_footer(text=f"hash:{uhash}")

        view = ApproveRejectView({"text": text, "hash": uhash, "submitted_ts": item["ts_iso"]})
        await qch.send(embed=emb, view=view)

        await interaction.response.send_message("הוידוי התקבל ונשלח לאישור. תודה 🙏", ephemeral=True)

# ---------- Slash commands ----------
@tree.command(name="confess", description="שליחת וידוי אנונימי (עובר אישור מודרציה).")
async def confess_cmd(interaction: discord.Interaction):
    await interaction.response.send_modal(ConfessModal(author_id=interaction.user.id))

@tree.command(name="confess-setup", description="[מנהלים] קביעת ערוצי יעד")
@app_commands.checks.has_permissions(manage_guild=True)
async def confess_setup(
    interaction: discord.Interaction,
    confessions_channel: discord.TextChannel,
    mod_queue_channel: discord.TextChannel
):
    global CONFESSIONS_CHANNEL_ID, MOD_QUEUE_CHANNEL_ID
    CONFESSIONS_CHANNEL_ID = confessions_channel.id
    MOD_QUEUE_CHANNEL_ID = mod_queue_channel.id
    await interaction.response.send_message(
        f"עודכן:\n- Confessions: {confessions_channel.mention}\n- ModQueue: {mod_queue_channel.mention}",
        ephemeral=True
    )

@tree.command(name="confess-ban", description="[מנהלים] חסימת hash בעייתי")
@app_commands.checks.has_permissions(manage_messages=True)
async def confess_ban(interaction: discord.Interaction, user_hash_value: str):
    banned.add(user_hash_value)
    save_json(BAN_FILE, list(banned))
    await interaction.response.send_message(f"נחסם: `{user_hash_value}`", ephemeral=True)

@tree.command(name="confess-unban", description="[מנהלים] ביטול חסימה ל-hash")
@app_commands.checks.has_permissions(manage_messages=True)
async def confess_unban(interaction: discord.Interaction, user_hash_value: str):
    banned.discard(user_hash_value)
    save_json(BAN_FILE, list(banned))
    await interaction.response.send_message(f"בוטל חסימה: `{user_hash_value}`", ephemeral=True)

@tree.command(name="confess-delete", description="[מנהלים] מחיקת וידוי לפי אינדקס (מסד מקומי)")
@app_commands.checks.has_permissions(manage_messages=True)
async def confess_delete(interaction: discord.Interaction, index: int):
    if 0 <= index < len(store["items"]):
        removed = store["items"].pop(index)
        save_json(DATA_FILE, store)
        await interaction.response.send_message(f"נמחק אינדקס {index} (hash:{removed['hash']})", ephemeral=True)
    else:
        await interaction.response.send_message("אינדקס לא חוקי.", ephemeral=True)

@tree.command(name="confess-stats", description="[מנהלים] ספירת וידויים אחרונים")
async def confess_stats(interaction: discord.Interaction, days: int = 7):
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    cnt = sum(1 for it in store["items"] if datetime.fromisoformat(it["ts_iso"]) >= cutoff)
    await interaction.response.send_message(f"{cnt} וידויים ב-{days} ימים אחרונים.", ephemeral=True)

@tree.command(name="confess-forget", description="בקשת 'לשכוח אותי' (מוחק נתונים לפי hash)")
async def confess_forget(interaction: discord.Interaction):
    uhash = user_hash(interaction.user.id)
    before = len(store["items"])
    store["items"] = [it for it in store["items"] if it["hash"] != uhash]
    save_json(DATA_FILE, store)
    await interaction.response.send_message(
        f"נמחקו {before - len(store['items'])} רשומות המקושרות ל-hash שלך.", ephemeral=True
    )

# ---------- Events ----------
@bot.event
async def on_ready():
    try:
        if GUILD_ID:
            guild = discord.Object(id=GUILD_ID)
            await tree.sync(guild=guild)
        else:
            await tree.sync()
        print(f"✅ Logged in as {bot.user} | Commands synced.")
    except Exception as e:
        print("Command sync error:", e)

# ---------- Run ----------
if not TOKEN:
    raise SystemExit("DISCORD_BOT_TOKEN לא הוגדר.")
bot.run(TOKEN)