"""Private, password-protected lookup of messages visible to the requesting member."""
import hmac
import os
import re
import time

import discord
from discord import app_commands
from discord.ext import commands

SNOWFLAKE_PATTERN = re.compile(r'^[0-9]{17,20}$')
MAX_PASSWORD_ATTEMPTS = 3
PASSWORD_LOCKOUT_SECONDS = 900


def valid_snowflake(value):
    return bool(SNOWFLAKE_PATTERN.fullmatch(value))


def shorten(value, limit):
    return value if len(value) <= limit else value[:limit - 1] + '…'


def message_embed(message):
    author = message.author
    author_name = getattr(author, 'global_name', None) or getattr(author, 'display_name', author.name)
    embed = discord.Embed(
        title='Message details',
        description=shorten(message.content or '(No text content)', 3000),
        color=discord.Color.blurple(),
        timestamp=message.created_at,
    )
    embed.add_field(
        name='Sender',
        value=shorten(
            f'{author_name} ({author})\nID: `{author.id}`\nBot account: {"Yes" if author.bot else "No"}',
            1024,
        ),
        inline=False,
    )
    embed.add_field(
        name='Message',
        value=f'ID: `{message.id}`\nChannel: {message.channel.mention} (`{message.channel.id}`)\n'
              f'Type: {message.type.name}',
        inline=False,
    )
    if message.edited_at:
        embed.add_field(name='Edited', value=discord.utils.format_dt(message.edited_at, style='F'), inline=False)
    if message.webhook_id:
        embed.add_field(
            name='Webhook',
            value=f'Webhook ID: `{message.webhook_id}`. Discord does not expose the person operating it.',
            inline=False,
        )
    if message.attachments:
        attachments = '\n'.join(
            f'[{shorten(attachment.filename, 100)}]({attachment.url})'
            for attachment in message.attachments[:10]
        )
        if len(message.attachments) > 10:
            attachments += f'\n…and {len(message.attachments) - 10} more.'
        embed.add_field(name=f'Attachments ({len(message.attachments)})', value=shorten(attachments, 1024), inline=False)
    embed.add_field(name='Open in Discord', value=f'[Jump to message]({message.jump_url})', inline=False)
    if getattr(author, 'display_avatar', None):
        embed.set_thumbnail(url=author.display_avatar.url)
    return embed


class LookupPasswordModal(discord.ui.Modal, title='Verify message lookup'):
    password = discord.ui.TextInput(
        label='Password',
        placeholder='Enter the lookup password',
        min_length=1,
        max_length=100,
        required=True,
    )

    def __init__(self, bot, guild_id, channel_id, message_id):
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.message_id = message_id

    async def on_submit(self, interaction):
        expected_password = os.getenv('MESSAGE_LOOKUP_PASSWORD')
        if not expected_password:
            return await interaction.response.send_message(
                '🔒 Message lookup is disabled: configure `MESSAGE_LOOKUP_PASSWORD` for the bot.',
                ephemeral=True,
            )

        cog = self.bot.get_cog('MessageLookup')
        if cog is None:
            return await interaction.response.send_message('Message lookup is unavailable right now.', ephemeral=True)

        retry_after = cog.lockout_remaining(interaction.user.id)
        if retry_after:
            return await interaction.response.send_message(
                f'🔒 Too many incorrect attempts. Try again in {retry_after} seconds.',
                ephemeral=True,
            )
        if not hmac.compare_digest(str(self.password.value), expected_password):
            retry_after = cog.record_failed_attempt(interaction.user.id)
            if retry_after:
                return await interaction.response.send_message(
                    f'❌ Incorrect password. Lookup is locked for {retry_after} seconds.',
                    ephemeral=True,
                )
            return await interaction.response.send_message('❌ Incorrect password.', ephemeral=True)

        cog.clear_attempts(interaction.user.id)
        await cog.send_lookup(interaction, self.guild_id, self.channel_id, self.message_id)


class MessageLookupCog(commands.Cog, name='MessageLookup'):
    def __init__(self, bot):
        self.bot = bot
        self.failed_attempts = {}

    def lockout_remaining(self, user_id):
        entry = self.failed_attempts.get(user_id)
        if not entry:
            return 0
        attempts, locked_until = entry
        now = time.monotonic()
        if locked_until > now:
            return max(1, int(locked_until - now))
        if locked_until:
            self.failed_attempts.pop(user_id, None)
            return 0
        return 0 if attempts < MAX_PASSWORD_ATTEMPTS else PASSWORD_LOCKOUT_SECONDS

    def record_failed_attempt(self, user_id):
        attempts, _ = self.failed_attempts.get(user_id, (0, 0))
        attempts += 1
        locked_until = time.monotonic() + PASSWORD_LOCKOUT_SECONDS if attempts >= MAX_PASSWORD_ATTEMPTS else 0
        self.failed_attempts[user_id] = (attempts, locked_until)
        return PASSWORD_LOCKOUT_SECONDS if locked_until else 0

    def clear_attempts(self, user_id):
        self.failed_attempts.pop(user_id, None)

    async def send_lookup(self, interaction, guild_id, channel_id, message_id):
        guild = interaction.guild
        if guild is None or guild.id != guild_id:
            return await interaction.response.send_message('❌ Run this command in the server containing the message.', ephemeral=True)

        channel = guild.get_channel_or_thread(channel_id)
        if channel is None or not hasattr(channel, 'fetch_message'):
            return await interaction.response.send_message('❌ I could not find that channel in this server.', ephemeral=True)

        user_permissions = channel.permissions_for(interaction.user)
        bot_member = guild.me
        bot_permissions = channel.permissions_for(bot_member) if bot_member else None
        if not user_permissions.view_channel or not user_permissions.read_message_history:
            return await interaction.response.send_message(
                '❌ You need permission to view this channel and its message history.',
                ephemeral=True,
            )
        if not bot_permissions or not bot_permissions.view_channel or not bot_permissions.read_message_history:
            return await interaction.response.send_message(
                '❌ I need permission to view this channel and read its message history.',
                ephemeral=True,
            )

        try:
            message = await channel.fetch_message(message_id)
        except discord.NotFound:
            return await interaction.response.send_message('❌ No message with that ID was found in that channel.', ephemeral=True)
        except discord.Forbidden:
            return await interaction.response.send_message('❌ I am not allowed to read that message.', ephemeral=True)
        except discord.HTTPException:
            return await interaction.response.send_message('❌ Discord could not retrieve that message. Try again later.', ephemeral=True)

        await interaction.response.send_message(
            embed=message_embed(message),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @app_commands.command(name='slookup', description='Privately inspect a message you can already access.')
    @app_commands.describe(
        message_id='Message ID (usually 19 digits)',
        channel_id='ID of the text channel or thread containing the message',
    )
    @app_commands.guild_only()
    async def lookup(self, interaction: discord.Interaction, message_id: str, channel_id: str | None = None):
        channel_id = channel_id or str(interaction.channel_id or '')
        if not valid_snowflake(message_id) or not valid_snowflake(channel_id):
            return await interaction.response.send_message(
                '❌ Message and channel IDs must be numeric Discord IDs (usually 19 digits). Run this in the message channel or provide its channel ID.',
                ephemeral=True,
            )
        if not os.getenv('MESSAGE_LOOKUP_PASSWORD'):
            return await interaction.response.send_message(
                '🔒 Message lookup is disabled: configure `MESSAGE_LOOKUP_PASSWORD` for the bot.',
                ephemeral=True,
            )
        await interaction.response.send_modal(
            LookupPasswordModal(self.bot, interaction.guild_id, int(channel_id), int(message_id))
        )


async def setup(bot):
    await bot.add_cog(MessageLookupCog(bot))
