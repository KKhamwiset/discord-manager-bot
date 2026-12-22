from discord.activity import Game
import os, glob, logging, discord , random, re
try:
    import validation
except ModuleNotFoundError:  # Allow importing main_bot.main from repository tests.
    from main_bot import validation
from discord.ext import commands
from dotenv import load_dotenv
try:
    from db import Database
except ModuleNotFoundError:  # Allow importing main_bot.main from repository tests.
    from main_bot.db import Database
load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")
GUILD_ID = int(os.getenv("GUILD_ID", "0"))

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

TARGET_PREFIXES = ["b", "t"]

async def get_case_insensitive_prefix(bot, message: discord.Message):
    prefixes = []
    prefixes += [*commands.when_mentioned(bot, message)]

    for p in TARGET_PREFIXES:
        prefixes += [p, p.upper()]

    return prefixes

PROTECTED_COMMANDS = {
    "help",
    "pause",
    "resume",
    "restart",
    "ping",
    "info",
}

# What Hermes may run for the person it is replying to (see _run_for_asker). Only commands that
# change nothing until that person clicks, and that show nothing others in the channel couldn't
# look up themselves: a stranger in a shared thread can talk Hermes into adding a command to
# someone else's reply. Hermes learns them from the table in hermes/config/SOUL.md.
HERMES_COMMANDS = {
    "myschedule",
    "examschedule",
    "addclass",
    "addclassimage",
    "editclass",
    "delclass",
    "twash",
    "wd",
    "nrand",
    "lrand",
    "listrole",
    "help",
    "info",
    "ping",
}

# A line holding nothing but a command, as a person types it: tmc, `twash 2`, **tmc**.
# Lowercase and at most two marks, so "TLS 1.3" and the start of a ```tex block don't count.
COMMAND_LINE = re.compile(r"^[`*]{0,2}([bt][a-z]+(?: \S+?)?)[`*]{0,2}\s*$", re.MULTILINE)


class Core(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        
    @commands.hybrid_command(name="id", aliases=["idc"], help="Get the ID of the current channel")
    @validation.manage_guild()
    async def get_channel_id(self,ctx :commands.Context):
        dm = await ctx.author.create_dm()
        await ctx.send(f"{ctx.author.mention} channel\\thread's ID sent to your dm")
        await dm.send(f"ID of {ctx.channel.name} channel is: {ctx.channel.id}")

    @commands.hybrid_command(help="Check bot latency")
    async def ping(self, ctx: commands.Context):
        await ctx.send(f"Pong! {round(self.bot.latency * 1000)}ms")

    @commands.command(help="Say hello to the bot")
    async def hello(self, ctx: commands.Context):
        await ctx.send(f"Hello! {ctx.author.name}")
        
    @commands.hybrid_command(name="xdd", aliases=["xdx"], help="Random XD")
    async def greet(self, ctx: commands.Context):
        responses = [
            "XD",
            "xD",
            "Xd",
            "😂",
            "🤣",

    
            "<:xdx:1438479283147243572>",
            "<:unxdd:1468624889073373285>",
            "<:xdd:1438479267716534353>",
        ]
        await ctx.send(random.choice(responses))
    @commands.hybrid_command(name="test")
    async def test(self, ctx: commands.Context):
        await ctx.send("amath 10+20")
    @commands.hybrid_command(name="rick", aliases=["ing"], help="Generate random Ting emoji")
    async def generateEmoji(self, ctx: commands.Context, * ,amount="1"):
        faces = ["<:ting2:1433595520424742983>", "<:ting:1433593486883684393>"]
        try:
            amount = int(amount)
        except ValueError:
            return
        if amount > 10 or amount <= 0:
            await ctx.send("❌ Number out of range (1–10). Showing 10.")
            amount = 10
        await ctx.send("".join(random.choice(faces) for _ in range(amount)))


class BotInitDB(commands.Bot):
    def __init__(self):
        super().__init__(
            command_prefix=get_case_insensitive_prefix,
            case_insensitive=True,
            intents=intents,
            help_command=None,
            activity=Game(name="In Sakura Garden 🌸"),
            status=discord.Status.idle if os.getenv("INSTANCE", "Dev").strip().lower() in {"dev", "devs", "development", "local"} else discord.Status.online
        )
        if not TOKEN or not DATABASE_URL:
            raise RuntimeError("Missing DISCORD_TOKEN or DATABASE_URL")

        self.is_paused = False
        # Connected in setup_hook (needs the running event loop).
        self.db = Database(DATABASE_URL)
        self.disabled_commands: set[str] = set()
        instance_name = os.getenv("INSTANCE", "Dev").strip().lower()
        self.instance = "dev" if instance_name in {"dev", "devs", "development", "local"} else "server"
        self.add_check(self.check_maintenance_mode)
        self.add_check(self.check_command_enabled)
        self.add_check(validation.channel)
        self.tree.interaction_check = self.check_slash_enabled

    async def check_command_enabled(self, ctx: commands.Context) -> bool:
        if not ctx.command:
            return True
        cmd_name = ctx.command.qualified_name
        base_name = ctx.command.name
        if cmd_name in PROTECTED_COMMANDS or base_name in PROTECTED_COMMANDS:
            return True
        if cmd_name in self.disabled_commands or base_name in self.disabled_commands:
            await ctx.send(f"⚠️ คำสั่ง `{cmd_name}` ถูกปิดการใช้งานชั่วคราวโดยผู้ดูแลระบบ")
            return False
        return True

    async def check_slash_enabled(self, interaction: discord.Interaction) -> bool:
        if interaction.type != discord.InteractionType.application_command:
            return True
        if not interaction.command:
            return True
        cmd_name = interaction.command.name
        if cmd_name in PROTECTED_COMMANDS:
            return True
        if cmd_name in self.disabled_commands:
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    f"⚠️ คำสั่ง `{cmd_name}` ถูกปิดการใช้งานชั่วคราวโดยผู้ดูแลระบบ",
                    ephemeral=True
                )
            return False
        return True

    async def load_disabled_commands(self):
        try:
            self.disabled_commands.clear()
            for name in await self.db.commands.disabled_names():
                if name and name not in PROTECTED_COMMANDS:
                    self.disabled_commands.add(name)
            print(f"🔒 Loaded {len(self.disabled_commands)} disabled commands from DB: {self.disabled_commands}")
        except Exception as e:
            print(f"⚠️ Failed to load disabled commands from DB: {e}")
    
    async def on_command_error(self, ctx, error):
        # The b/t prefixes also match ordinary words ("title", "test"), so unknown
        # commands are expected noise, not errors worth a traceback.
        if isinstance(error, commands.CommandNotFound):
            return
        await super().on_command_error(ctx, error)

    async def check_maintenance_mode(self, ctx):
        if not self.is_paused:
            return True
        if ctx.command.name == "resume":
            return True
        return False

    async def setup_hook(self):
        print("Starting Setup Hook...")
        await self.db.connect()
        await self.load_disabled_commands()
        await self.add_cog(Core(self))
        await self._load_all_extensions() 

        if os.getenv("ENV") == "SINGLE_GUILD":
            target_guild = discord.Object(id=GUILD_ID)
            self.tree.copy_global_to(guild=target_guild)
            await self.tree.sync(guild=target_guild)
            
        else:
            print("🌍 Production Mode: Syncing Globally...")
            await self.tree.sync()

    async def on_message(self, message):
        # Ignore other bots — but allow heartbeat messages through to the
        # heartbeat Cog. Default to the live thread so a missing Railway env var
        # does not silently block the status sync.
        HEARTBEAT_CHANNEL_ID = int(os.getenv("HEARTBEAT_CHANNEL_ID", "1514163672857972757"))
        is_heartbeat = (HEARTBEAT_CHANNEL_ID and message.channel.id == HEARTBEAT_CHANNEL_ID
                         and message.author.bot and "💓" in message.content)
        if message.author.bot and message.author != self.user and not is_heartbeat:
            return

        # If it's a heartbeat message, call the heartbeat Cog directly. Do not
        # use self.dispatch("message", message) here: dispatch also schedules
        # this Bot.on_message handler again and can recurse on heartbeat pings.
        if is_heartbeat:
            heartbeat_cog = self.get_cog("HeartbeatMonitor")
            handler = getattr(heartbeat_cog, "handle_heartbeat_message", None)
            if handler:
                await handler(message)
            return

        # Hermes answers from this same account, so its replies arrive here too.
        if message.author == self.user:
            await self._run_for_asker(message)
            return

        # For regular users, process commands normally
        await self.process_commands(message)

    async def _run_for_asker(self, reply):
        """Let Hermes run commands: when its reply has a line that is just `tmc`, run that for the
        person it is replying to, as if they had typed it themselves.

        Who that is comes from Discord (the message replied to), never from the AI's text.
        """
        asked = reply.reference and reply.reference.resolved
        if not isinstance(asked, discord.Message) or asked.author.bot:
            return

        # Pinging Mochi to ask is not naming Mochi as the command's target.
        asked.mentions = [m for m in asked.mentions if m != self.user]
        for line in COMMAND_LINE.findall(reply.content):
            asked.content = line
            ctx = await self.get_context(asked)
            if ctx.command and ctx.command.name in HERMES_COMMANDS:
                print(f"[HERMES] {line!r} for {ctx.author} ({ctx.author.id})", flush=True)
                await self.invoke(ctx)
                return  # one per reply

    async def on_ready(self):
        guild = self.get_guild(GUILD_ID)
        if guild:
            print(f"✅ Connected to guild: {guild.name} (ID: {guild.id})")
        else:
            print("⚠️ Guild not found in cache. Are you sure GUILD_ID is correct?")
        print(f"{self.user} has connected to Discord!")

    async def close(self):
        # Set bot to sleeping before disconnecting so Discord UI updates immediately
        try:
            await self.change_presence(
                activity=Game(name="Mochi is sleeping~ 💤"),
                status=discord.Status.idle
            )
            logging.info("💤 Bot status set to sleeping before shutdown")
        except Exception:
            pass
        await self.db.close()
        await super().close()

    async def _load_all_extensions(self, exclude: list[str] | None = None):
        exclude = exclude or []
        paths = glob.glob("cogs/**/*.py", recursive=True)
        for path in paths:
            base = os.path.basename(path)
            if base.startswith("_") or any(i in exclude for i in base.split("/")):
                continue
            mod = path[:-3].replace(os.sep, ".")
            await self.load_extension(mod)


# ------------ run -----------
try:
    from internal_api import keep_alive, set_bot
except ModuleNotFoundError:  # Allow importing main_bot.main from repository tests.
    from main_bot.internal_api import keep_alive, set_bot


def _env_truthy(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "debug"}


# Default to INFO in production so discord.py does not spam every gateway event
# (e.g. "DEBUG:discord.client:Dispatching event message"). Set DEV=true or
# LOG_LEVEL=DEBUG when intentionally debugging locally.
log_level_name = os.getenv("LOG_LEVEL") or ("DEBUG" if _env_truthy("DEV") else "INFO")
log_level_shift = getattr(logging, log_level_name.strip().upper(), logging.INFO)

# Keep discord.py internals quiet unless LOG_LEVEL=DEBUG is explicitly requested.
if log_level_shift > logging.DEBUG:
    for logger_name in (
        "discord",
        "discord.client",
        "discord.gateway",
        "discord.http",
        "discord.state",
        "discord.voice_client",
    ):
        logging.getLogger(logger_name).setLevel(logging.WARNING)

Bot = None


def run_bot():
    global Bot
    handler = logging.FileHandler(filename="discord.log", encoding="utf-8", mode="w")
    Bot = BotInitDB()
    set_bot(Bot)
    keep_alive()
    Bot.run(TOKEN, log_handler=handler, log_level=log_level_shift)


if __name__ == "__main__":
    run_bot()
