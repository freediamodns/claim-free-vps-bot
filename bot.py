from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Any

import discord
from discord.ext import commands

from docker.errors import NotFound
from services import (
    FREEVM_GUILD_ID,
    MAX_ACTIVE_CLAIMS,
    docker_service,
    store,
)

logging.basicConfig(
    level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
LOG = logging.getLogger("freevps")
SSHX_URL = re.compile(r"https?://(?:www\.)?sshx\.io/[^\s'\"]+", re.IGNORECASE)


def output_text(result: Any) -> str:
    output = getattr(result, "output", b"")
    if isinstance(output, tuple):
        output = b"".join(part or b"" for part in output)
    if isinstance(output, bytes):
        return output.decode("utf-8", errors="replace")
    return str(output or "")


class FreeVPSBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        super().__init__(command_prefix=">", intents=intents)
        self.claim_lock = asyncio.Lock()

    async def setup_hook(self) -> None:
        await self.tree.sync()

    async def on_ready(self) -> None:
        LOG.info("Logged in as %s (%s)", self.user, self.user.id if self.user else "unknown")

    async def freevm_member(self, user_id: int) -> bool:
        guild = self.get_guild(FREEVM_GUILD_ID)
        if guild is None:
            guild = await self.fetch_guild(FREEVM_GUILD_ID)
        try:
            await guild.fetch_member(user_id)
        except discord.NotFound:
            return False
        return True


bot = FreeVPSBot()


async def respond(ctx: commands.Context, content: str, *, ephemeral: bool = False) -> None:
    await ctx.send(content, ephemeral=bool(ctx.interaction and ephemeral))


async def claim_vps(user_id: int, display_name: str) -> tuple[str, str | None]:
    async with bot.claim_lock:
        claims = await store.read_locked()
        for claim_id, record in list(claims.items()):
            try:
                await docker_service.get(record["container_name"])
            except NotFound:
                claims.pop(claim_id)
        await store.write_locked(claims)

        key = str(user_id)
        existing = claims.get(key)
        if existing:
            return "already_claimed", existing["container_name"]

        if len(claims) >= MAX_ACTIVE_CLAIMS:
            return "pool_full", None

        container = None
        try:
            container = await docker_service.create(user_id)
            record = {
                "owner_id": user_id,
                "owner_name": display_name,
                "container_name": container.name,
                "container_id": container.id,
            }
            claims[key] = record
            await store.write_locked(claims)
        except Exception:
            if container is not None:
                try:
                    await docker_service.remove(container)
                except Exception:
                    LOG.exception("Failed to remove a container after claim storage failed")
            raise
        return "created", container.name


@commands.hybrid_command(name="claim", description="Claim your free 4 GB RAM, 2-core VPS.")
@commands.guild_only()
async def claim(ctx: commands.Context) -> None:
    await ctx.defer(ephemeral=True, thinking=True)
    try:
        if not await bot.freevm_member(ctx.author.id):
            await respond(
                ctx,
                "I can't find you in the FreeVM Discord. Join https://discord.gg/freevm, "
                "then run the claim command again. I verify membership directly, so please "
                "don't say you've joined unless you have.",
                ephemeral=True,
            )
            return
    except discord.HTTPException:
        LOG.exception("Unable to verify FreeVM membership for user %s", ctx.author.id)
        await respond(
            ctx,
            "I couldn't verify FreeVM membership right now. Please try again later or contact the bot operator.",
            ephemeral=True,
        )
        return

    try:
        result, name = await claim_vps(ctx.author.id, str(ctx.author))
    except Exception:
        LOG.exception("VPS claim failed for user %s", ctx.author.id)
        await respond(
            ctx,
            "VPS provisioning failed. Please try again later or contact the bot operator.",
            ephemeral=True,
        )
        return

    if result == "already_claimed":
        await respond(
            ctx,
            f"You already have your free VPS (`{name}`). Use `>sshx` or `/sshx` to access it.",
            ephemeral=True,
        )
    elif result == "pool_full":
        await respond(
            ctx,
            "The free VPS pool is currently full. Please try again later.",
            ephemeral=True,
        )
    else:
        await respond(
            ctx,
            f"Your free VPS is ready: `{name}` — **4 GB RAM, 2 CPU cores**.\n"
            "Use `>sshx` or `/sshx` to receive a private terminal link.",
            ephemeral=True,
        )


@commands.hybrid_command(name="sshx", description="Get a private terminal link to your claimed VPS.")
@commands.guild_only()
async def sshx(ctx: commands.Context) -> None:
    await ctx.defer(ephemeral=True, thinking=True)
    claims = await store.read_locked()
    record = claims.get(str(ctx.author.id))
    if not record:
        await respond(ctx, "You don't have a claimed VPS yet. Run `/claim` or `>claim` first.", ephemeral=True)
        return
    try:
        container = await docker_service.get(record["container_name"])
        if container.status != "running":
            await asyncio.to_thread(container.start)
        await docker_service.exec(
            container,
            "cd /root && rm -f /root/sshx.log && "
            "nohup sh -c 'curl -sSf https://sshx.io/get | sh -s run' "
            "> /root/sshx.log 2>&1 &",
            detach=True,
        )
        await asyncio.sleep(6)
        result = await docker_service.exec(
            container,
            "tail -n 80 /root/sshx.log 2>/dev/null || true",
        )
        matches = SSHX_URL.findall(output_text(result))
        if not matches:
            await respond(
                ctx,
                "SSHX hasn't produced a link yet. Please try `>sshx` again in a few seconds.",
                ephemeral=True,
            )
            return
        link = matches[-1]
        try:
            await ctx.author.send(
                f"Private SSHX terminal link for your VPS: {link}\n"
                "Keep this link secret; anyone with it can access your terminal."
            )
        except discord.Forbidden:
            await respond(ctx, "I couldn't DM you. Enable server DMs and try again.", ephemeral=True)
            return
        await respond(ctx, "I sent your private SSHX link by DM.", ephemeral=True)
    except Exception:
        LOG.exception("SSHX startup failed for user %s", ctx.author.id)
        await respond(ctx, "Couldn't start SSHX. Please try again later.", ephemeral=True)


@commands.hybrid_command(name="release", description="Delete your claimed VPS and release its resources.")
@commands.guild_only()
async def release(ctx: commands.Context) -> None:
    await ctx.defer(ephemeral=True, thinking=True)
    async with bot.claim_lock:
        claims = await store.read_locked()
        key = str(ctx.author.id)
        record = claims.get(key)
        if not record:
            await respond(ctx, "You don't have a claimed VPS to release.", ephemeral=True)
            return
        try:
            container = await docker_service.get(record["container_name"])
            await docker_service.remove(container)
        except NotFound:
            pass
        except Exception:
            LOG.exception("VPS release failed for user %s", ctx.author.id)
            await respond(ctx, "Couldn't release your VPS. Please contact the bot operator.", ephemeral=True)
            return
        claims.pop(key)
        await store.write_locked(claims)
    await respond(ctx, "Your VPS was deleted and its resources have been released.", ephemeral=True)


bot.add_command(claim)
bot.add_command(sshx)
bot.add_command(release)


async def main() -> None:
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise RuntimeError("DISCORD_TOKEN is missing. Copy .env.example to .env and configure it.")
    async with bot:
        await bot.start(token)


if __name__ == "__main__":
    asyncio.run(main())
