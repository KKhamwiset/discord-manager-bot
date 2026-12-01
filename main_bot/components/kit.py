"""Shared Discord UI kit: one palette, result embeds, owner-only views and a confirm prompt.

Every cog should build replies from here so the bot looks and behaves the same everywhere.
"""

from __future__ import annotations

import discord
from discord import ui

# --- palette -----------------------------------------------------------------
SAKURA = discord.Color.from_rgb(255, 183, 197)       # brand / neutral info
SAKURA_DEEP = discord.Color.from_rgb(240, 128, 160)  # accents, lists
OK = discord.Color.from_rgb(134, 214, 160)
WARN = discord.Color.from_rgb(255, 206, 128)
ERR = discord.Color.from_rgb(240, 128, 128)

FOOTER = "Mochi 🌸"

_KINDS = {
    "success": (OK, "✅"),
    "error": (ERR, "❌"),
    "warn": (WARN, "⚠️"),
    "info": (SAKURA, "🌸"),
}


def make_embed(kind: str, title: str | None = None, description: str | None = None,
               *, footer: str | None = FOOTER) -> discord.Embed:
    """A result embed. With only `description`, the icon leads the description instead."""
    color, icon = _KINDS[kind]
    if title:
        embed = discord.Embed(title=f"{icon} {title}", description=description, color=color)
    else:
        embed = discord.Embed(description=f"{icon} {description}", color=color)
    if footer:
        embed.set_footer(text=footer)
    return embed


def success(title=None, description=None, **kw): return make_embed("success", title, description, **kw)
def error(title=None, description=None, **kw): return make_embed("error", title, description, **kw)
def warn(title=None, description=None, **kw): return make_embed("warn", title, description, **kw)
def info(title=None, description=None, **kw): return make_embed("info", title, description, **kw)


# --- views -------------------------------------------------------------------
class OwnerView(ui.View):
    """A view only `owner` can use. Disables itself when it times out so stale menus never
    show 'This interaction failed'. Set `.message` after sending (see `send_view`)."""

    not_owner_text = "This menu isn't yours!"

    def __init__(self, owner: discord.abc.User, *, timeout: float | None = 180):
        super().__init__(timeout=timeout)
        self.owner = owner
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner.id:
            await interaction.response.send_message(embed=error(description=self.not_owner_text), ephemeral=True)
            return False
        return True

    def disable_all(self) -> None:
        for child in self.children:
            child.disabled = True

    async def on_timeout(self) -> None:
        self.disable_all()
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

    async def on_error(self, interaction: discord.Interaction, err: Exception, item: ui.Item) -> None:
        print(f"[UI ERROR] {type(self).__name__}.{type(item).__name__}: {type(err).__name__}: {err}", flush=True)
        embed = error(description="เกิดข้อผิดพลาดระหว่างดำเนินการ กรุณาลองใหม่อีกครั้ง")
        try:
            if interaction.response.is_done():
                await interaction.followup.send(embed=embed, ephemeral=True)
            else:
                await interaction.response.send_message(embed=embed, ephemeral=True)
        except discord.HTTPException:
            pass


class CloseButton(ui.Button):
    """Cancels the whole menu: removes the buttons and says so."""

    def __init__(self, label: str = "Close", text: str = "Closed.", row: int | None = None):
        super().__init__(label=label, style=discord.ButtonStyle.secondary, emoji="✖️", row=row)
        self._text = text

    async def callback(self, interaction: discord.Interaction):
        self.view.stop()
        await interaction.response.edit_message(content=None, embed=info(description=self._text), view=None)


async def send_view(destination, view: OwnerView, **kwargs) -> discord.Message:
    """send() and remember the message so the view can disable itself on timeout."""
    message = await destination.send(view=view, **kwargs)
    view.message = message
    return message


# --- confirm / cancel --------------------------------------------------------
class ConfirmView(OwnerView):
    def __init__(self, owner, *, confirm_label: str, cancel_label: str, danger: bool, timeout: float,
                 cancelled_text: str, timeout_text: str):
        super().__init__(owner, timeout=timeout)
        self.value: bool | None = None
        self.cancelled_text = cancelled_text
        self.timeout_text = timeout_text
        confirm_btn = ui.Button(
            label=confirm_label,
            style=discord.ButtonStyle.danger if danger else discord.ButtonStyle.success,
        )
        cancel_btn = ui.Button(label=cancel_label, style=discord.ButtonStyle.secondary)
        confirm_btn.callback = self._confirm
        cancel_btn.callback = self._cancel
        self.add_item(confirm_btn)
        self.add_item(cancel_btn)

    async def _confirm(self, interaction: discord.Interaction):
        self.value = True
        await interaction.response.edit_message(view=None)  # keep the prompt, drop the buttons
        self.stop()

    async def _cancel(self, interaction: discord.Interaction):
        self.value = False
        await interaction.response.edit_message(embed=info(description=self.cancelled_text), view=None)
        self.stop()

    async def on_timeout(self) -> None:
        self.value = None
        if self.message:
            try:
                await self.message.edit(embed=warn(description=self.timeout_text), view=None)
            except discord.HTTPException:
                pass
        self.stop()


async def confirm(destination, owner: discord.abc.User, title: str, description: str, *,
                  confirm_label: str = "Confirm", cancel_label: str = "Cancel",
                  danger: bool = False, timeout: float = 60,
                  cancelled_text: str = "Cancelled.",
                  timeout_text: str = "Timed out, nothing was changed.") -> bool:
    """Ask `owner` to confirm. True only on an explicit confirm; cancel and timeout are False and
    the prompt message already says so. `destination` is anything with .send (ctx, DM channel)."""
    view = ConfirmView(owner, confirm_label=confirm_label, cancel_label=cancel_label,
                       danger=danger, timeout=timeout,
                       cancelled_text=cancelled_text, timeout_text=timeout_text)
    await send_view(destination, view, embed=warn(title, description))
    await view.wait()
    return view.value is True
