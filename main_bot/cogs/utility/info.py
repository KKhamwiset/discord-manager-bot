import asyncio
import discord
from components import kit
import os
import requests
from discord.ext import commands
from discord import app_commands

class HelpView(kit.OwnerView):
    """/help home page with a dropdown to browse one category at a time."""

    def __init__(self, owner, categories: dict[str, list[tuple[str, str]]], icons: dict[str, str], prefix: str):
        super().__init__(owner, timeout=120)
        self.categories = categories
        self.icons = icons
        self.prefix = prefix
        select = discord.ui.Select(
            placeholder="เลือกหมวดหมู่ / Pick a category…",
            options=[
                discord.SelectOption(label=name, description=f"{len(cmds)} commands", emoji=icons.get(name, "📂"), value=name)
                for name, cmds in list(categories.items())[:25]
            ],
        )
        select.callback = self._pick
        self.add_item(select)
        self.add_item(kit.CloseButton(label="Close", text="ปิดเมนูช่วยเหลือแล้ว", row=1))

    def home_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="🌸 Mochi Help",
            description=(
                "Prefixes: **`b`** / **`t`** or mention me · slash commands work too.\n"
                f"Pick a category below, or use `{self.prefix}help <command>` for details."
            ),
            color=kit.SAKURA,
        )
        for name, cmds in self.categories.items():
            embed.add_field(name=f"{self.icons.get(name, '📂')} {name}", value=f"{len(cmds)} commands", inline=True)
        embed.set_footer(text=kit.FOOTER)
        return embed

    async def _pick(self, interaction: discord.Interaction):
        name = interaction.data["values"][0]
        lines = [f"`{label}` — {desc}" if desc else f"`{label}`" for label, desc in self.categories[name]]
        embed = discord.Embed(
            title=f"{self.icons.get(name, '📂')} {name}",
            description="\n".join(lines)[:4000] or "No commands.",
            color=kit.SAKURA_DEEP,
        )
        embed.set_footer(text=f"{kit.FOOTER} · {self.prefix}help <command> for details")
        await interaction.response.edit_message(embed=embed, view=self)


class Info(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.emoji = {
            "Core": "⚙️",
            "Schedule": "📅",
            "ChannelManagement": "📺",
            "Maintenance": "🔧",
            "RoleManagement": "🛡️",
            "Info": "ℹ️",
            "Randomizer": "🎲",
            "WashingMachine": "🧺"
        }

    def _help_categories(self) -> dict[str, list[tuple[str, str]]]:
        """cog name -> [(command label, one-line description)], hidden commands left out."""
        categories: dict[str, list[tuple[str, str]]] = {}
        for cog_name, cog in self.bot.cogs.items():
            entries, seen = [], set()
            for c in cog.get_commands():
                if c.hidden:
                    continue
                label = c.name + (f" ({', '.join(c.aliases)})" if c.aliases else "")
                entries.append((label, (c.help or c.description or "").split("\n")[0][:90]))
                seen.add(c.name)
            for c in cog.get_app_commands():
                if c.name not in seen:
                    entries.append((f"/{c.name}", (c.description or "")[:90]))
            if entries:
                categories[cog_name] = entries
        loose = [(c.name, (c.help or "").split("\n")[0][:90]) for c in self.bot.commands if c.cog is None and not c.hidden]
        if loose:
            categories["Uncategorized"] = loose
        return categories

    @commands.command(help="Show bot/server info")
    async def info(self, ctx: commands.Context):
        embed = discord.Embed(
            title="Bot Info",
            description="Mochi Bot - Your cute Discord utility assistant",
            color=kit.SAKURA
        )
        embed.set_author(name=self.bot.user.name, icon_url=self.bot.user.avatar.url)
        embed.set_thumbnail(url=self.bot.user.avatar.url)
        embed.add_field(name="Current bot instance ", value=self.bot.instance, inline=False)
        embed.add_field(name="Latency", value=f"{round(self.bot.latency * 1000)} ms", inline=True)
        embed.add_field(name="Server", value=ctx.guild.name if ctx.guild else "DM", inline=True)
        embed.add_field(name="Users", value=str(len(self.bot.users)), inline=True)
        embed.set_footer(text=f"Requested by {ctx.author.name}")

        await ctx.send(embed=embed)

    @commands.hybrid_command(name="wd", help="Convert TWD to THB or show current THB to TWD rate")
    async def twd(self, ctx: commands.Context, amount: float = None):
        url = "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/thb.json"
        try:
            # Run off the event loop: a slow CDN must not freeze the gateway heartbeat
            response = await asyncio.to_thread(requests.get, url, timeout=10)
            response.raise_for_status()
            data = response.json()
            rate = data["thb"]["twd"]
            date = data["date"]
            
            if amount is None:
                await ctx.send(
                    f"📅 **Date:** {date}\n"
                    f"💱 **Current Rates:**\n"
                    f"🇹🇭 1 THB = **{rate:.4f}** TWD\n"
                    f"🇹🇼 1 TWD = **{(1/rate):.4f}** THB"
                )
            else:
                converted_thb = amount / rate
                converted_twd = amount * rate
                await ctx.send(
                    f"🇹🇼 **{amount} TWD** is approximately 🇹🇭 **{converted_thb:.2f} THB**\n"
                    f"*(Rate: 1 THB = {rate:.4f} TWD on {date} | 1 TWD = {(1/rate):.4f} THB)*"
                )
        except Exception as e:
            await ctx.send(embed=kit.error(description=f"Error fetching currency data: {e}"))

    @commands.hybrid_command(name="help", description="Show the help menu or details for a specific command")
    @app_commands.describe(command_name="The name of the command you want to check")
    async def help(self, ctx: commands.Context, command_name: str | None = None):
        if command_name is None:
            categories = self._help_categories()
            view = HelpView(ctx.author, categories, self.emoji, ctx.clean_prefix)
            await kit.send_view(ctx, view, embed=view.home_embed())
            return

        # --- Specific Command Help Logic ---
        
        # Check text commands first
        cmd = self.bot.get_command(command_name)
        
        # If not found, check if it's a slash command in the tree
        if cmd is None:
            for command in self.bot.tree.walk_commands():
                if command.name == command_name:
                    embed = discord.Embed(
                        title=f"❓ Help: /{command.name}",
                        description=command.description or "No description provided.",
                        color=kit.SAKURA,
                    )
                    embed.add_field(name="Usage", value=f"`/{command.name}`", inline=False)
                    return await ctx.send(embed=embed)
            
            # If still not found
            return await ctx.send(embed=kit.error(description=f"Command `{command_name}` not found."))

        # Text Command Help Embed
        embed = discord.Embed(
            title=f"❓ Help: {ctx.clean_prefix}{cmd.qualified_name}",
            description=cmd.help or "No description provided.",
            color=kit.SAKURA,
        )

        usage = f"{ctx.clean_prefix}{cmd.qualified_name} {cmd.signature}".strip()
        embed.add_field(name="Usage", value=f"`{usage}`", inline=False)

        if cmd.aliases:
            embed.add_field(
                name="Aliases",
                value=", ".join(f"`{alias}`" for alias in cmd.aliases),
                inline=False,
            )

        await ctx.send(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(Info(bot))