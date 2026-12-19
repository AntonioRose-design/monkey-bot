"""Optional async Discord webhooks and bot-token slash-command adapter."""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections import defaultdict
from typing import Any, Callable
from urllib.parse import urlparse
from urllib.request import Request, urlopen


class DiscordBridge:
    def __init__(self, *, webhook_url: str | None = None, bot_token: str | None = None,
                 min_interval_s=30, opener=urlopen, status_provider=None,
                 screenshot_provider=None, pause_callback=None, resume_callback=None,
                 run_callback=None):
        self.webhook_url = (webhook_url if webhook_url is not None else os.getenv("DISCORD_WEBHOOK_URL","")).strip()
        self.bot_token = (bot_token if bot_token is not None else os.getenv("DISCORD_BOT_TOKEN","")).strip()
        self.min_interval_s = max(0,float(min_interval_s))
        self.opener = opener
        self.status_provider, self.screenshot_provider = status_provider, screenshot_provider
        self.pause_callback, self.resume_callback, self.run_callback = pause_callback, resume_callback, run_callback
        self._last_sent = defaultdict(float)

    @property
    def configured(self) -> bool:
        return bool(self._valid_webhook() or self.bot_token)

    def _valid_webhook(self) -> bool:
        parsed = urlparse(self.webhook_url)
        return parsed.scheme == "https" and parsed.hostname in {"discord.com","discordapp.com"} and parsed.path.startswith("/api/webhooks/")

    def _allowed(self, key: str) -> bool:
        now = time.monotonic()
        if now - self._last_sent[key] < self.min_interval_s:
            return False
        self._last_sent[key] = now
        return True

    @staticmethod
    def embed(title: str, description: str, *, color=0xFACC15, fields=None) -> dict:
        return {"embeds":[{"title":str(title)[:256],"description":str(description)[:4000],
                           "color":int(color),"fields":[{"name":str(f.get("name",""))[:256],
                           "value":str(f.get("value",""))[:1024],"inline":bool(f.get("inline",False))}
                           for f in (fields or [])[:25]]}]}

    async def send_alert(self, event: str, details: str, *, screenshot: bytes | None = None,
                         filename="monkeybot.png", rate_key: str | None = None) -> dict:
        if not self._valid_webhook():
            return {"sent":False,"reason":"not_configured"}
        key = rate_key or str(event)
        if not self._allowed(key):
            return {"sent":False,"reason":"rate_limited"}
        payload = self.embed(f"MonkeyBot · {event}",details,fields=[{"name":"Event","value":event}])
        try:
            if screenshot:
                boundary = "----MonkeyBot" + uuid.uuid4().hex
                body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\nContent-Type: application/json\r\n\r\n".encode()
                        + json.dumps(payload).encode()
                        + f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"{filename}\"\r\nContent-Type: image/png\r\n\r\n".encode()
                        + screenshot + f"\r\n--{boundary}--\r\n".encode())
                request = Request(self.webhook_url,data=body,headers={"Content-Type":f"multipart/form-data; boundary={boundary}"},method="POST")
            else:
                request = Request(self.webhook_url,data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"},method="POST")
            response = await asyncio.to_thread(self.opener,request,timeout=8)
            return {"sent":200 <= getattr(response,"status",204) < 300}
        except Exception as exc:
            return {"sent":False,"reason":"delivery_failed","message":str(exc)[:160]}

    async def routine_error(self, routine: str, error: str, screenshot: bytes | None = None):
        return await self.send_alert("Routine error",f"{routine}: {error}",screenshot=screenshot,rate_key=f"error:{routine}")

    async def shield_expiry(self, instance: str, remaining: str):
        return await self.send_alert("Shield expiry warning",f"{instance}: {remaining} remaining",rate_key=f"shield:{instance}")

    async def fleet_summary(self, summary: str):
        return await self.send_alert("Fleet batch summary",summary,rate_key="fleet-summary")

    async def handle_command(self, command: str, *, instance: str | None = None, routine: str | None = None) -> Any:
        """Dispatch command semantics; transport/authentication remains the bot adapter's job."""
        if command == "status" and self.status_provider:
            return await asyncio.to_thread(self.status_provider)
        if command == "screenshot" and instance and self.screenshot_provider:
            return await asyncio.to_thread(self.screenshot_provider,instance)
        if command == "pause" and self.pause_callback:
            return await asyncio.to_thread(self.pause_callback)
        if command == "resume" and self.resume_callback:
            return await asyncio.to_thread(self.resume_callback)
        if command == "run" and instance and routine and self.run_callback:
            return await asyncio.to_thread(self.run_callback,routine,instance)
        raise ValueError(f"Unsupported or unconfigured command: {command}")

    async def run_bot(self):
        """Start optional discord.py slash commands. Install discord.py only when using bot mode."""
        if not self.bot_token:
            return {"started":False,"reason":"bot_token_not_configured"}
        try:
            import discord
            from discord import app_commands
        except ImportError as exc:
            raise RuntimeError("Install optional dependency 'discord.py' to enable bot-token commands.") from exc
        bridge = self
        class Client(discord.Client):
            def __init__(self):
                super().__init__(intents=discord.Intents.none())
                self.tree = app_commands.CommandTree(self)
            async def setup_hook(self):
                await self.tree.sync()
        client = Client()
        @client.tree.command(name="status",description="Show MonkeyBot fleet status")
        async def status(interaction: discord.Interaction):
            await interaction.response.send_message(str(await bridge.handle_command("status"))[:1900],ephemeral=True)
        @client.tree.command(name="screenshot",description="Capture an LDPlayer instance")
        async def screenshot(interaction: discord.Interaction, instance: str):
            result = await bridge.handle_command("screenshot",instance=instance)
            if isinstance(result,bytes):
                import io
                await interaction.response.send_message(file=discord.File(io.BytesIO(result),filename="screenshot.png"),ephemeral=True)
            else:
                await interaction.response.send_message(str(result)[:1900],ephemeral=True)
        @client.tree.command(name="pause",description="Pause routine execution")
        async def pause(interaction: discord.Interaction):
            await bridge.handle_command("pause"); await interaction.response.send_message("Routine queue paused.",ephemeral=True)
        @client.tree.command(name="resume",description="Resume routine execution")
        async def resume(interaction: discord.Interaction):
            await bridge.handle_command("resume"); await interaction.response.send_message("Routine queue resumed.",ephemeral=True)
        @client.tree.command(name="run",description="Run a routine on an instance")
        async def run(interaction: discord.Interaction,routine: str,instance: str):
            await bridge.handle_command("run",routine=routine,instance=instance)
            await interaction.response.send_message(f"Queued {routine} on {instance}.",ephemeral=True)
        await client.start(self.bot_token)
