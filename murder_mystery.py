"""
Button-driven Murder Mystery game for John the Bot.

All game state and UI live in this module. The main bot only imports
murder_group and registers it with its existing command tree.
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field

import discord
from discord import app_commands

import bot as bot_module


MIN_PLAYERS = 3
MAX_PLAYERS = 12
LOBBY_TIMEOUT = 900
GAME_TIMEOUT = 1800

CASES = [
    ("The Midnight Museum", ["The Gallery", "The Security Office", "The Egyptian Wing", "The Courtyard"]),
    ("Murder at Blackwood Manor", ["The Library", "The Kitchen", "The Conservatory", "The Ballroom"]),
    ("The Last Train", ["The Dining Car", "The Sleeper Car", "The Engine Room", "The Baggage Car"]),
]

PROFILE_CLUE_KEYS = (
    "username_letter",
    "custom_avatar",
    "account_age",
    "server_tenure",
    "display_name_length",
)


def _profile_clue(member: discord.Member, clue_key: str) -> str:
    """Describe a true, publicly visible Discord profile detail without naming the player."""
    username = member.name
    display_name = member.display_name
    now = discord.utils.utcnow()

    if clue_key == "username_letter":
        return f"The murderer’s Discord username begins with the letter **{username[0].upper()}**."
    if clue_key == "custom_avatar":
        detail = "has a custom profile picture" if member.avatar else "uses Discord’s default profile picture"
        return f"The murderer {detail}."
    if clue_key == "account_age":
        years = max(0, (now - member.created_at).days // 365)
        if years == 0:
            detail = "created their Discord account less than a year ago"
        elif years == 1:
            detail = "has had their Discord account for at least 1 year"
        else:
            detail = f"has had their Discord account for at least {years} years"
        return f"The murderer {detail}."
    if clue_key == "server_tenure":
        if member.joined_at is None:
            return "The murderer’s server join date is unavailable."
        days = max(0, (now - member.joined_at).days)
        if days < 30:
            detail = "joined this server within the last month"
        elif days < 365:
            detail = "has been in this server for at least a month, but less than a year"
        else:
            detail = f"has been in this server for at least {days // 365} years"
        return f"The murderer {detail}."
    length = len(display_name)
    if length <= 5:
        detail = "has a short display name (5 characters or fewer)"
    elif length <= 10:
        detail = "has a display name between 6 and 10 characters"
    else:
        detail = "has a display name longer than 10 characters"
    return f"The murderer {detail}."


@dataclass
class MurderGame:
    guild_id: int
    channel_id: int
    host_id: int
    case_name: str
    locations: list[str]
    players: dict[int, discord.Member] = field(default_factory=dict)
    roles: dict[int, str] = field(default_factory=dict)
    alive: set[int] = field(default_factory=set)
    votes: dict[int, int] = field(default_factory=dict)
    clues: list[str] = field(default_factory=list)
    profile_clues_given: set[str] = field(default_factory=set)
    round_number: int = 0
    phase: str = "lobby"
    killed_this_round: bool = False
    next_kill_round: int = 1
    message: discord.Message | None = None


games: dict[int, MurderGame] = {}


def _game_for(interaction: discord.Interaction) -> MurderGame | None:
    return games.get(interaction.channel_id or 0)


def _player_list(game: MurderGame) -> str:
    if not game.players:
        return "No players have joined yet."
    return "\n".join(
        f"{'🟢' if uid in game.alive else '⚫'} {member.mention}"
        for uid, member in game.players.items()
    )


def _lobby_content(game: MurderGame) -> str:
    players = "\n".join(
        f"🟢 {member.mention}"
        for uid, member in game.players.items()
    ) or "_Waiting for the first player…_"
    return (
        f"# 🕵️ Murder Mystery\n## {game.case_name}\n"
        "A crime has taken place. Gather your friends and uncover the murderer.\n\n"
        "---\n"
        f"### Players · {len(game.players)}/{MAX_PLAYERS}\n{players}\n\n"
        "---\n### How to play\n"
        "Join the lobby, then the host starts the investigation. Use the Join Game button or /murder join.\n\n"
        f"-# At least {MIN_PLAYERS} players are required · Maximum {MAX_PLAYERS}"
    )


def _round_content(game: MurderGame, message: str | None = None) -> str:
    parts = [f"# 🔎 {game.case_name}", f"## Round {game.round_number}"]
    if message:
        parts.append(message)
    parts.extend([f"### Players alive · {len(game.alive)}", _player_list(game), f"**Evidence discovered:** {len(game.clues)}"])
    if game.clues:
        parts.append("### Public evidence\n" + "\n".join(f"• {clue}" for clue in game.clues[-4:]))
    parts.append("-# Investigate privately, then cast your vote.")
    return "\n\n".join(parts)[:4000]


async def _finish_game(game: MurderGame, channel: discord.abc.Messageable, winner: str, reason: str):
    game.phase = "finished"
    murderer_id = next((uid for uid, role in game.roles.items() if role == "Murderer"), None)
    murderer = game.players.get(murderer_id) if murderer_id else None
    result = f"# 🏁 {winner} win!\n{reason}\n\n**The murderer was:** {murderer.mention if murderer else 'Unknown'}\n\n### Final survivors\n{_player_list(game)}"
    finished = discord.ui.LayoutView(timeout=60)
    finished.add_item(discord.ui.Container(discord.ui.TextDisplay(result[:4000])))
    await channel.send(view=finished)
    games.pop(game.channel_id, None)


async def _start_game(interaction: discord.Interaction, game: MurderGame):
    if interaction.user.id != game.host_id:
        await interaction.response.send_message("Only the player who created this lobby can start the game.", ephemeral=True)
        return
    if game.phase != "lobby":
        await interaction.response.send_message("This game has already started.", ephemeral=True)
        return
    if len(game.players) < MIN_PLAYERS:
        await interaction.response.send_message(f"You need at least {MIN_PLAYERS} players to begin.", ephemeral=True)
        return

    ids = list(game.players)
    random.shuffle(ids)
    game.roles = {uid: "Innocent" for uid in ids}
    game.roles[ids[0]] = "Murderer"
    if len(ids) >= 5:
        game.roles[ids[1]] = "Detective"
    game.alive = set(ids)
    game.phase = "playing"
    game.round_number = 1
    game.votes.clear()

    # Acknowledge the interaction immediately. Sending several role DMs can
    # otherwise exceed Discord's 3-second interaction response deadline.
    await interaction.response.defer()

    async def send_role_dm(uid: int, member: discord.Member) -> str | None:
        role = game.roles[uid]
        private_text = (
            f"Your secret role in **{game.case_name}** is **{role}**. "
            "Keep it secret!"
        )
        if role == "Murderer":
            private_text += " Blend in, mislead the others, and avoid being voted out."
        elif role == "Detective":
            private_text += " Pay close attention to clues and help the group find the murderer."
        try:
            await member.send(private_text)
            return None
        except (discord.Forbidden, discord.HTTPException):
            return member.mention

    dm_results = await asyncio.gather(
        *(send_role_dm(uid, member) for uid, member in game.players.items())
    )
    dm_failures = [mention for mention in dm_results if mention]

    view = RoundView(game, "The investigation begins. Check your DMs for your secret role.")
    await interaction.edit_original_response(content=None, embed=None, view=view)
    if dm_failures:
        await interaction.followup.send(
            "I couldn't DM these players their secret roles: " + ", ".join(dm_failures)
            + ". They may need to allow DMs from server members.",
            ephemeral=True,
        )


async def _resolve_votes(game: MurderGame, channel: discord.abc.Messageable):
    if not game.votes:
        return
    counts: dict[int, int] = {}
    for target in game.votes.values():
        counts[target] = counts.get(target, 0) + 1
    highest = max(counts.values())
    leaders = [uid for uid, count in counts.items() if count == highest]

    if len(leaders) == 1:
        eliminated = leaders[0]
        game.alive.discard(eliminated)
        member = game.players[eliminated]
        if game.roles.get(eliminated) == "Murderer":
            await _finish_game(game, channel, "The Innocents", f"The group voted out {member.mention}, who was the murderer.")
            return
        result = f"The group voted out {member.mention}. They were an **{game.roles.get(eliminated, 'Innocent')}**, not the murderer."
    else:
        result = "The vote was tied. Nobody was eliminated."

    murderer_id = next(uid for uid, role in game.roles.items() if role == "Murderer")
    if murderer_id not in game.alive:
        await _finish_game(game, channel, "The Innocents", result)
        return
    if len(game.alive) <= 2:
        await _finish_game(game, channel, "The Murderer", result + "\\nThe murderer has reached parity with the remaining players.")
        return

    # Completing the vote advances the round, including rounds where the
    # Murderer did not use the kill action.
    game.round_number += 1
    game.votes.clear()
    game.killed_this_round = False

    # The Murderer gets a separate private kill action. Voting never silently
    # eliminates a second player.
    await channel.send(view=RoundView(game, f"{result}\\nRound {game.round_number} begins."))


class JoinButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Join Game", style=discord.ButtonStyle.success, emoji="🕵️")

    async def callback(self, interaction: discord.Interaction):
        game = _game_for(interaction)
        if not game or game.phase != "lobby":
            await interaction.response.send_message("This lobby is no longer open.", ephemeral=True)
            return
        if not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Join from inside the server.", ephemeral=True)
            return
        if interaction.user.id in game.players:
            await interaction.response.send_message("You're already in this game.", ephemeral=True)
            return
        if len(game.players) >= MAX_PLAYERS:
            await interaction.response.send_message("This game is full.", ephemeral=True)
            return
        game.players[interaction.user.id] = interaction.user
        # Acknowledge before rebuilding the Components V2 layout.
        await interaction.response.defer()
        updated_view = LobbyView(game)
        updated_view.message_id = interaction.message.id
        await interaction.message.edit(view=updated_view)


class StartButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Begin Game", style=discord.ButtonStyle.primary, emoji="▶️")

    async def callback(self, interaction: discord.Interaction):
        game = _game_for(interaction)
        if not game:
            await interaction.response.send_message("This game no longer exists.", ephemeral=True)
            return
        await _start_game(interaction, game)


class LobbyView(discord.ui.LayoutView):
    def __init__(self, game: MurderGame):
        super().__init__(timeout=LOBBY_TIMEOUT)
        self.add_item(discord.ui.Container(discord.ui.TextDisplay(_lobby_content(game))))
        self.add_item(discord.ui.ActionRow(JoinButton(), StartButton()))

    async def on_timeout(self):
        for game in list(games.values()):
            if game.phase == "lobby" and game.message and game.message.id == getattr(self, "message_id", None):
                games.pop(game.channel_id, None)


class InvestigateButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Investigate", style=discord.ButtonStyle.secondary, emoji="🔍")

    async def callback(self, interaction: discord.Interaction):
        game = _game_for(interaction)
        if not game or game.phase != "playing" or interaction.user.id not in game.alive:
            await interaction.response.send_message("You can't investigate in this game.", ephemeral=True)
            return
        murderer_id = next(uid for uid, role in game.roles.items() if role == "Murderer")
        murderer = game.players[murderer_id]
        available = [key for key in PROFILE_CLUE_KEYS if key not in game.profile_clues_given]
        if not available:
            await interaction.response.send_message(
                "You've uncovered all available profile clues about the murderer. Share what you know with the group.",
                ephemeral=True,
            )
            return

        clue_key = random.choice(available)
        game.profile_clues_given.add(clue_key)
        clue = _profile_clue(murderer, clue_key)
        game.clues.append(clue)
        await interaction.response.send_message(
            f"**Profile clue discovered:**\n{clue}\n\nThis clue is private to you. Share it with the group if you think it matters.",
            ephemeral=True,
        )


class VoteSelect(discord.ui.Select):
    def __init__(self, game: MurderGame, voter_id: int):
        options = [
            discord.SelectOption(label=member.display_name[:100], value=str(uid))
            for uid, member in game.players.items()
            if uid in game.alive and uid != voter_id
        ]
        super().__init__(placeholder="Choose who you think is the murderer...", min_values=1, max_values=1, options=options)
        self.game = game

    async def callback(self, interaction: discord.Interaction):
        game = _game_for(interaction)
        if not game or game.phase != "playing" or interaction.user.id not in game.alive:
            await interaction.response.send_message("You can't vote in this game.", ephemeral=True)
            return
        if interaction.user.id in game.votes:
            await interaction.response.send_message("You've already voted this round.", ephemeral=True)
            return
        target_id = int(self.values[0])
        game.votes[interaction.user.id] = target_id
        await interaction.response.send_message("Your vote has been recorded privately.", ephemeral=True)
        if len(game.votes) >= len(game.alive):
            channel = interaction.channel
            if channel:
                await _resolve_votes(game, channel)


class VoteView(discord.ui.View):
    def __init__(self, game: MurderGame, voter_id: int):
        super().__init__(timeout=120)
        self.add_item(VoteSelect(game, voter_id))


class VoteButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Vote / Accuse", style=discord.ButtonStyle.danger, emoji="⚖️")

    async def callback(self, interaction: discord.Interaction):
        game = _game_for(interaction)
        if not game or game.phase != "playing" or interaction.user.id not in game.alive:
            await interaction.response.send_message("You can't vote in this game.", ephemeral=True)
            return
        if interaction.user.id in game.votes:
            await interaction.response.send_message("You've already voted this round.", ephemeral=True)
            return
        await interaction.response.send_message("Select the person you believe is the murderer:", view=VoteView(game, interaction.user.id), ephemeral=True)


class KillSelect(discord.ui.Select):
    def __init__(self, game: MurderGame):
        options = [
            discord.SelectOption(label=member.display_name[:100], value=str(uid))
            for uid, member in game.players.items()
            if uid in game.alive and game.roles.get(uid) != "Murderer"
        ]
        super().__init__(
            placeholder="Choose a player to eliminate...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        game = _game_for(interaction)
        if not game or game.phase != "playing":
            await interaction.response.send_message("This game is no longer active.", ephemeral=True)
            return
        if game.roles.get(interaction.user.id) != "Murderer" or interaction.user.id not in game.alive:
            await interaction.response.send_message("Only the living Murderer can use this action.", ephemeral=True)
            return
        if game.round_number < game.next_kill_round:
            await interaction.response.send_message(
                f"You must wait until round {game.next_kill_round} before you can kill again.",
                ephemeral=True,
            )
            return
        if game.killed_this_round:
            await interaction.response.send_message("You've already eliminated someone this round.", ephemeral=True)
            return

        target_id = int(self.values[0])
        if target_id not in game.alive or game.roles.get(target_id) == "Murderer":
            await interaction.response.send_message("That player is no longer a valid target.", ephemeral=True)
            return

        game.alive.discard(target_id)
        game.killed_this_round = True
        game.next_kill_round = game.round_number + 2
        victim = game.players[target_id]
        await interaction.response.send_message(
            f"You eliminated **{victim.display_name}**. Your action is complete.",
            ephemeral=True,
        )

        channel = interaction.channel
        if channel is None:
            return
        notice = discord.ui.LayoutView(timeout=60)
        notice.add_item(discord.ui.Container(discord.ui.TextDisplay(f"## ☠️ Player eliminated\n**{victim.display_name}** was found during the night.")))
        await channel.send(view=notice)

        murderer_id = next(uid for uid, role in game.roles.items() if role == "Murderer")
        if murderer_id not in game.alive:
            await _finish_game(game, channel, "The Innocents", "The murderer has been eliminated.")
            return
        if len(game.alive) <= 2:
            await _finish_game(game, channel, "The Murderer", "The murderer has reached parity with the remaining players.")
            return

        game.round_number += 1
        game.votes.clear()
        game.killed_this_round = False
        await channel.send(view=RoundView(game, f"Round {game.round_number} begins. Investigate and vote again."))


class KillView(discord.ui.View):
    def __init__(self, game: MurderGame):
        super().__init__(timeout=60)
        self.add_item(KillSelect(game))


class KillButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Kill Player (Murderer Only)", style=discord.ButtonStyle.danger, emoji="🗡️")

    async def callback(self, interaction: discord.Interaction):
        game = _game_for(interaction)
        if not game or game.phase != "playing":
            await interaction.response.send_message("This game is no longer active.", ephemeral=True)
            return
        if game.roles.get(interaction.user.id) != "Murderer" or interaction.user.id not in game.alive:
            await interaction.response.send_message("Only the living Murderer can use this button.", ephemeral=True)
            return
        if game.round_number < game.next_kill_round:
            await interaction.response.send_message(
                f"You cannot kill this round. Your next kill is available in round {game.next_kill_round}.",
                ephemeral=True,
            )
            return
        if game.killed_this_round:
            await interaction.response.send_message("You've already eliminated someone this round.", ephemeral=True)
            return
        if len(game.alive) <= 1:
            await interaction.response.send_message("There are no valid targets left.", ephemeral=True)
            return
        await interaction.response.send_message(
            "Choose who to eliminate. This selection is private:",
            view=KillView(game),
            ephemeral=True,
        )


class StatusButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Game Status", style=discord.ButtonStyle.secondary, emoji="📋")

    async def callback(self, interaction: discord.Interaction):
        game = _game_for(interaction)
        if not game:
            await interaction.response.send_message("This game has ended.", ephemeral=True)
            return
        status = discord.ui.LayoutView(timeout=60)
        status.add_item(discord.ui.Container(discord.ui.TextDisplay(
            f"## Game status\n**Round:** {game.round_number}\n**Alive:** {len(game.alive)}\n**Votes cast:** {len(game.votes)}/{len(game.alive)}\n**Your role:** {game.roles.get(interaction.user.id, 'Not a player')}"
        )))
        await interaction.response.send_message(view=status, ephemeral=True)


class RoundView(discord.ui.LayoutView):
    def __init__(self, game: MurderGame, message: str | None = None):
        super().__init__(timeout=GAME_TIMEOUT)
        self.add_item(discord.ui.Container(discord.ui.TextDisplay(_round_content(game, message))))
        self.add_item(discord.ui.ActionRow(InvestigateButton(), VoteButton(), KillButton(), StatusButton()))


murder_group = app_commands.Group(name="murder", description="Play a button-driven Murder Mystery game.")


@murder_group.command(name="start", description="Create a new Murder Mystery lobby.")
@app_commands.guild_only()
async def murder_start(interaction: discord.Interaction):
    if interaction.guild is None or interaction.channel is None:
        await interaction.response.send_message("Start a game in a server channel.", ephemeral=True)
        return
    if interaction.channel_id in games:
        await interaction.response.send_message("There's already a Murder Mystery game in this channel.", ephemeral=True)
        return
    # Defer immediately so Discord does not expire the slash-command interaction
    # while the lobby's Components V2 view is being constructed and sent.
    await interaction.response.defer()
    case_name, locations = random.choice(CASES)
    game = MurderGame(interaction.guild.id, interaction.channel_id, interaction.user.id, case_name, locations)
    if isinstance(interaction.user, discord.Member):
        game.players[interaction.user.id] = interaction.user
    games[interaction.channel_id] = game
    view = LobbyView(game)
    game.message = await interaction.followup.send(view=view, wait=True)
    view.message_id = game.message.id


@murder_group.command(name="join", description="Join the open Murder Mystery lobby in this channel.")
@app_commands.guild_only()
async def murder_join(interaction: discord.Interaction):
    game = _game_for(interaction)
    if not game or game.phase != "lobby":
        await interaction.response.send_message("There isn't an open lobby in this channel. Use `/murder start`.", ephemeral=True)
        return
    if not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message("Join from inside the server.", ephemeral=True)
        return
    if interaction.user.id in game.players:
        await interaction.response.send_message("You're already in the lobby.", ephemeral=True)
        return
    if len(game.players) >= MAX_PLAYERS:
        await interaction.response.send_message("This lobby is full.", ephemeral=True)
        return
    game.players[interaction.user.id] = interaction.user
    await interaction.response.send_message("You joined the Murder Mystery lobby.", ephemeral=True)
    if game.message:
        updated_view = LobbyView(game)
        updated_view.message_id = game.message.id
        await game.message.edit(view=updated_view)


@murder_group.command(name="begin", description="Start the lobby you created.")
@app_commands.guild_only()
async def murder_begin(interaction: discord.Interaction):
    game = _game_for(interaction)
    if not game:
        await interaction.response.send_message("There isn't a game in this channel.", ephemeral=True)
        return
    await _start_game(interaction, game)


@murder_group.command(name="status", description="Check the current Murder Mystery game.")
@app_commands.guild_only()
async def murder_status(interaction: discord.Interaction):
    game = _game_for(interaction)
    if not game:
        await interaction.response.send_message("There isn't a game in this channel.", ephemeral=True)
        return
    if game.phase == "lobby":
        await interaction.response.send_message(view=LobbyView(game), ephemeral=True)
    else:
        role = game.roles.get(interaction.user.id, "Not a player")
        await interaction.response.send_message(
            f"**Case:** {game.case_name}\n**Round:** {game.round_number}\n**Alive:** {len(game.alive)}\n**Your secret role:** {role}",
            ephemeral=True,
        )


@murder_group.command(name="end", description="End the current Murder Mystery game (host only).")
@app_commands.guild_only()
async def murder_end(interaction: discord.Interaction):
    game = _game_for(interaction)
    if not game:
        await interaction.response.send_message("There isn't a game in this channel.", ephemeral=True)
        return
    if interaction.user.id != game.host_id:
        await interaction.response.send_message("Only the lobby host can end this game.", ephemeral=True)
        return
    games.pop(game.channel_id, None)
    await interaction.response.send_message("The Murder Mystery game has been ended.", ephemeral=False)
