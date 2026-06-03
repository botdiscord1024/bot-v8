import discord
from discord.ext import commands, tasks
from discord import app_commands
import aiohttp
import asyncio
import xml.etree.ElementTree as ET
from datetime import datetime
from utils import load, save, ok, err, info

YOUTUBE_RSS = "https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"

def get_yt_cfg(gid: str) -> dict:
    data = load('youtube.json')
    return data.get(str(gid), {})

def save_yt_cfg(gid: str, cfg: dict):
    data = load('youtube.json')
    data[str(gid)] = cfg
    save('youtube.json', data)

class YouTube(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.check_videos.start()

    def cog_unload(self):
        self.check_videos.cancel()

    async def fetch_latest_video(self, channel_id: str) -> dict | None:
        url = YOUTUBE_RSS.format(channel_id=channel_id)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    if resp.status != 200:
                        return None
                    text = await resp.text()
            ns = {
                'atom': 'http://www.w3.org/2005/Atom',
                'yt':   'http://www.youtube.com/xml/schemas/2015',
                'media':'http://search.yahoo.com/mrss/'
            }
            root = ET.fromstring(text)
            entry = root.find('atom:entry', ns)
            if entry is None:
                return None
            video_id  = entry.find('yt:videoId', ns).text
            title     = entry.find('atom:title', ns).text
            link      = entry.find('atom:link', ns).attrib.get('href','')
            author    = root.find('atom:author/atom:name', ns)
            author    = author.text if author is not None else 'Unknown'
            thumbnail = f"https://img.youtube.com/vi/{video_id}/maxresdefault.jpg"
            published = entry.find('atom:published', ns)
            published = published.text if published is not None else ''
            return {
                'id': video_id, 'title': title,
                'url': link, 'author': author,
                'thumbnail': thumbnail, 'published': published
            }
        except Exception as e:
            print(f"[YouTube] Fetch error for {channel_id}: {e}")
            return None

    async def post_video(self, guild: discord.Guild, video: dict, channel_cfg: dict):
        discord_ch = guild.get_channel(int(channel_cfg.get('discord_channel', 0)))
        if not discord_ch:
            return

        # Custom message template
        msg_tpl = channel_cfg.get('message',
            '🎬 **{author}** just uploaded a new video!\n**{title}**\n{url}')
        msg_text = (msg_tpl
            .replace('{author}',    video['author'])
            .replace('{title}',     video['title'])
            .replace('{url}',       video['url'])
            .replace('{channel}',   channel_cfg.get('name', video['author'])))

        em = discord.Embed(
            title=video['title'],
            url=video['url'],
            description=f"A new video from **{video['author']}** is now live!",
            color=discord.Color.red()
        )
        em.set_image(url=video['thumbnail'])
        em.set_footer(text="YouTube Alerts", icon_url="https://www.youtube.com/favicon.ico")
        if video.get('published'):
            try:
                dt = datetime.fromisoformat(video['published'].replace('Z','+00:00'))
                em.timestamp = dt
            except:
                pass

        # Ping role if set
        ping = ''
        role_id = channel_cfg.get('ping_role')
        if role_id:
            ping = f'<@&{role_id}> '

        await discord_ch.send(content=ping + msg_text if ping else None, embed=em)

    @tasks.loop(minutes=10)
    async def check_videos(self):
        for guild in self.bot.guilds:
            gid = str(guild.id)
            cfg = get_yt_cfg(gid)
            channels = cfg.get('channels', {})
            if not channels:
                continue

            changed = False
            for yt_channel_id, ch_cfg in channels.items():
                if not ch_cfg.get('enabled', True):
                    continue

                video = await self.fetch_latest_video(yt_channel_id)
                if not video:
                    continue

                last_id = ch_cfg.get('last_video_id')
                if video['id'] != last_id:
                    if last_id is not None:  # Don't post on first run
                        await self.post_video(guild, video, ch_cfg)
                    ch_cfg['last_video_id'] = video['id']
                    changed = True

                await asyncio.sleep(1)  # small delay between channels

            if changed:
                save_yt_cfg(gid, cfg)

    @check_videos.before_loop
    async def before_check(self):
        await self.bot.wait_until_ready()

    # ══════════════════════════════════════════════════════
    #  SLASH COMMANDS — /youtube group
    # ══════════════════════════════════════════════════════
    yt = app_commands.Group(name="youtube", description="YouTube alert commands")

    @yt.command(name="add", description="Add a YouTube channel to monitor")
    @app_commands.describe(
        channel_id="YouTube Channel ID (e.g. UCxxxxxx)",
        discord_channel="Where to post alerts",
        name="Friendly name for this channel",
        ping_role="Role to ping on new video (optional)"
    )
    @app_commands.default_permissions(administrator=True)
    async def add(self, interaction: discord.Interaction,
                  channel_id: str,
                  discord_channel: discord.TextChannel,
                  name: str = "",
                  ping_role: discord.Role = None):
        await interaction.response.defer(ephemeral=True)
        # Validate channel by fetching feed
        video = await self.fetch_latest_video(channel_id)
        if not video:
            return await interaction.followup.send(
                embed=err("❌ Could not find that YouTube channel! Check the Channel ID."), ephemeral=True)

        gid = str(interaction.guild.id)
        cfg = get_yt_cfg(gid)
        cfg.setdefault('channels', {})
        cfg['channels'][channel_id] = {
            'name':            name or video['author'],
            'discord_channel': discord_channel.id,
            'ping_role':       str(ping_role.id) if ping_role else None,
            'message':         '🎬 **{author}** just uploaded a new video!\n**{title}**\n{url}',
            'enabled':         True,
            'last_video_id':   video['id']  # Set current video so we don't post old ones
        }
        save_yt_cfg(gid, cfg)

        em = ok("YouTube Alert Added! 🎬",
            f"Now monitoring **{name or video['author']}**\n"
            f"Alerts → {discord_channel.mention}\n"
            f"Latest video: **{video['title']}**")
        await interaction.followup.send(embed=em, ephemeral=True)

    @yt.command(name="remove", description="Remove a YouTube channel")
    @app_commands.describe(channel_id="YouTube Channel ID to remove")
    @app_commands.default_permissions(administrator=True)
    async def remove(self, interaction: discord.Interaction, channel_id: str):
        gid = str(interaction.guild.id)
        cfg = get_yt_cfg(gid)
        if channel_id in cfg.get('channels', {}):
            name = cfg['channels'][channel_id].get('name', channel_id)
            del cfg['channels'][channel_id]
            save_yt_cfg(gid, cfg)
            await interaction.response.send_message(embed=ok(f"Removed **{name}**"), ephemeral=True)
        else:
            await interaction.response.send_message(embed=err("Channel not found!"), ephemeral=True)

    @yt.command(name="list", description="List all monitored YouTube channels")
    async def list_channels(self, interaction: discord.Interaction):
        gid = str(interaction.guild.id)
        cfg = get_yt_cfg(gid)
        channels = cfg.get('channels', {})
        if not channels:
            return await interaction.response.send_message(
                embed=info("No YouTube Alerts", "Add one with `/youtube add`"), ephemeral=True)

        em = discord.Embed(title="🎬 YouTube Alerts", color=discord.Color.red())
        for cid, ch in channels.items():
            discord_ch = interaction.guild.get_channel(int(ch.get('discord_channel', 0)))
            status = "✅" if ch.get('enabled', True) else "❌"
            em.add_field(
                name=f"{status} {ch.get('name', cid)}",
                value=f"Channel ID: `{cid}`\nAlerts → {discord_ch.mention if discord_ch else 'Not set'}",
                inline=False
            )
        await interaction.response.send_message(embed=em)

    @yt.command(name="test", description="Test YouTube alert for a channel")
    @app_commands.describe(channel_id="YouTube Channel ID to test")
    @app_commands.default_permissions(administrator=True)
    async def test(self, interaction: discord.Interaction, channel_id: str):
        await interaction.response.defer(ephemeral=True)
        gid = str(interaction.guild.id)
        cfg = get_yt_cfg(gid)
        ch_cfg = cfg.get('channels', {}).get(channel_id)
        if not ch_cfg:
            return await interaction.followup.send(embed=err("Channel not found!"), ephemeral=True)
        video = await self.fetch_latest_video(channel_id)
        if not video:
            return await interaction.followup.send(embed=err("Could not fetch video!"), ephemeral=True)
        await self.post_video(interaction.guild, video, ch_cfg)
        await interaction.followup.send(embed=ok("Test alert posted!"), ephemeral=True)

    @yt.command(name="toggle", description="Enable or disable a YouTube alert")
    @app_commands.describe(channel_id="YouTube Channel ID", enabled="True to enable, False to disable")
    @app_commands.default_permissions(administrator=True)
    async def toggle(self, interaction: discord.Interaction, channel_id: str, enabled: bool):
        gid = str(interaction.guild.id)
        cfg = get_yt_cfg(gid)
        if channel_id not in cfg.get('channels', {}):
            return await interaction.response.send_message(embed=err("Channel not found!"), ephemeral=True)
        cfg['channels'][channel_id]['enabled'] = enabled
        save_yt_cfg(gid, cfg)
        name = cfg['channels'][channel_id].get('name', channel_id)
        await interaction.response.send_message(
            embed=ok(f"{'Enabled' if enabled else 'Disabled'} alerts for **{name}**"), ephemeral=True)

async def setup(bot):
    await bot.add_cog(YouTube(bot))
