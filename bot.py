import os
import time
import asyncio
import sqlite3
import threading
import base64
import json
import re
from collections import defaultdict
import random
import logging
from pathlib import Path
from datetime import datetime, timedelta, timezone
import urllib.error
import urllib.parse
import urllib.request
import sys

# When Railway executes this file as bot.py, Python names the running module
# "__main__". The feature modules import "bot", so alias the running module
# before they are imported to prevent Python from creating a second bot module.
sys.modules.setdefault("bot", sys.modules[__name__])

import discord
from discord import app_commands
import uwuify
from discord.ext import tasks

# Keep useful diagnostics in Railway logs without flooding them with Discord HTTP chatter.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logging.getLogger("discord").setLevel(logging.WARN)
logging.getLogger("discord.http").setLevel(logging.ERROR)

# =========================
# CONFIG
# =========================

# Main server id (replacement server)
MAIN_SERVER = 1369556559205630012

# Additional guild where the mini-game suite is enabled.
# This does not replace or alter MAIN_SERVER.
MINI_GAMES_GUILD_ID = 985391650861879337

# One-way role sync targets in the replacement main server.
# The first target is the existing mapped tag role in MAIN_SERVER.
TAG_ROLE_ID = 1560797397314175006

# Independent second-role target. If this role is not present in MAIN_SERVER,
# that mapping safely remains inactive until its replacement role ID is configured.
TAG_ROLE_ID_2 = 1562258640952492213

# Full one-way role-membership sync from the legacy main server.
# It maps by unique role names and never copies permissions to target roles.
LEGACY_ROLE_SYNC_SOURCE_GUILD = 551166126596554775
LEGACY_ROLE_SYNC_SKIP_SOURCE_ROLE_IDS = {1404636843630399488}
LEGACY_ROLE_SYNC_REFRESH_SECONDS = 60
LEGACY_ROLE_SYNC_TARGET_EXCLUSIONS = {TAG_ROLE_ID, TAG_ROLE_ID_2}

# Never assign a synced target role if it could grant staff/moderation privileges.
# Role membership is synced only; permissions are never copied or edited.
ROLE_SYNC_BLOCKED_PERMISSIONS = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "manage_webhooks",
    "kick_members",
    "ban_members",
    "manage_messages",
    "manage_nicknames",
    "moderate_members",
)

# Role ID allowed to use the second-role blacklist slash commands.
# The user must have this role in the MAIN_SERVER.
BLACKLIST_ALLOWED_ROLE_ID = 1369748586753032294  # <-- put the whitelisted role ID here

# Shared role whitelist for all Textify commands (UWUIFY + HOODIFY).
# Both features use this exact same set for slash and prefix commands.
textify_whitelist = {
    1560399751533428827,
    1377468541779050636,
    1369748586753032294,
    1560399779295535164,
    1560403766518480906,
}

# File used to save the second-role blacklist.
# This survives bot restarts.
BLACKLIST_FILE = Path(__file__).with_name("second_role_blacklist.json")

# Combined persistent blacklist for both UWUIFY and HOODIFY targets.
# A member on this list cannot be selected for either mode.
TEXTIFY_BLACKLIST_FILE = Path(__file__).with_name("textify_blacklist.json")
# Backward-compatible aliases used by the existing mode logic.
UWU_USER_BLACKLIST_FILE = TEXTIFY_BLACKLIST_FILE
HOOD_USER_BLACKLIST_FILE = TEXTIFY_BLACKLIST_FILE
TEXTIFY_BAN_FILE = Path(__file__).with_name("textify_ban.json")
SAFECHAT_BAN_FILE = Path(__file__).with_name("safechat_ban.json")

# Members with this role cannot have images or link embeds relayed by
# UWUIFY, HOODIFY, or SafeChat.
IMAGE_EMBED_BAN_ROLE_ID = 1341575221236203610

def has_image_embed_ban_role(member: discord.Member | discord.User) -> bool:
    """Return True when the member is forbidden from relaying images/embeds."""
    role_ids = {
        int(getattr(role, "id", 0))
        for role in getattr(member, "roles", ())
    }
    return IMAGE_EMBED_BAN_ROLE_ID in role_ids

# GitHub persistence for the UWUIFY / HOODIFY user-ID blacklists.
# GITHUB_TOKEN is stored securely in Railway. The repository and branch can
# also be overridden with Railway variables, but default to this bot repo.
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
GITHUB_REPO = os.getenv("GITHUB_REPO", "uhhreurheurh/john-the-bot")
# Runtime JSON data is stored on the database branch so data changes do not redeploy Railway.
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "database")
GITHUB_API_BASE = "https://api.github.com"

# =========================
# REVIEW DATABASE CONFIG
# =========================
GITHUB_DB_PATH = os.getenv("GITHUB_DB_PATH", "reviews.db")
# Keep review database commits off Railway's deployment branch.
GITHUB_DB_BRANCH = os.getenv("GITHUB_DB_BRANCH", "database")
REVIEW_DB_SYNC_MINUTES = 30
REVIEW_DB_SAVE_ROLE_ID = 1369748586753032294
# Roles allowed to manage the review-system blacklist (prefix command).
REVIEW_BLACKLIST_ALLOWED_ROLE_IDS = {
    1560399766527934535,
    1560399751533428827,
    1369748586753032294,
    1560399769359229029,
}
# Roles allowed to actually use /deletereview. The command remains visible to everyone.
DELETE_REVIEW_ALLOWED_ROLE_IDS = {
    1369748586753032294,
    1560399751533428827,
    1560399766527934535,
    1560399769359229029,
}
REVIEW_DB_FILE = Path(__file__).with_name("reviews.db")
REVIEW_APPROVAL_RATINGS = (4, 5)
REVIEW_UPDATE_APPROVAL_CHANNEL_ID = 1561889766104899624
REVIEW_LOG_CHANNEL_ID = 1561889930886520893
# User-ID blacklist for the review system. Blacklisted reviewers cannot submit
# new reviews or update existing reviews. Persisted locally and synced to GitHub.
REVIEW_BLACKLIST_FILE = Path(__file__).with_name("review_blacklist.json")

# Staff strike system.
# Only members with one of these roles may create or manage staff strikes.
STAFF_STRIKE_ALLOWED_ROLE_IDS = {
    1369748586753032294,
    1560399751533428827,
    1560399766527934535,
    1560399769359229029,
    1560399769359229029,
}
STAFF_STRIKES_FILE = Path(__file__).with_name("staff_strikes.json")
STAFF_STRIKE_EXPIRY_CHECK_SECONDS = 60
STAFF_STRIKE_TWO_ACTIVE_CHANNEL_ID = 1560469868632084561
STAFF_STRIKE_EXPIRED_CHANNEL_ID = 1560469823862087741
STAFF_STRIKE_ACTIVE_CHANNEL_ID = 1560469694962597951

# Staff rank order, highest to lowest.
STAFF_ROLE_HIERARCHY = [
    ("Co Owner", 1560399751533428827),
    ("Director", 1560399766527934535),
    ("Staff Manager", 1560399769359229029),
    ("Head Admin", 1560399772378988564),
    ("Admin", 1560399775277514762),
    ("Head Mod", 1560399777093517403),
    ("Mod", 1560399777936707777),
    ("Trial Mod", 1560399778628509726),
]
STAFF_ROLE_IDS = {role_id for _, role_id in STAFF_ROLE_HIERARCHY}

# One-way staff-role sync: main server -> ban appeal server.
BAN_APPEAL_GUILD_ID = 910713544402698321
BAN_APPEAL_STAFF_ROLE_MAPPING = {
    1560399751533428827: 1383174676460863640,  # Co Owner
    1560399766527934535: 1397682605859668059,  # Director
    1560399769359229029: 1383174681502285855,  # Staff Manager
    1560399772378988564: 1383174682626494683,  # Head Admin
    1560399775277514762: 1383174683997896734,  # Admin
    1560399777093517403: 1383174684903739583,  # Head Mod
    1560399777936707777: 1383174685881274429,  # Mod
    1560399778628509726: 1383174687332499557,  # Trial Mod
}

def safechat_ban_allowed(member: discord.Member | discord.User) -> bool:
    """Return True when the member has any configured staff role."""
    role_ids = {role.id for role in getattr(member, "roles", ())}
    return bool(role_ids & STAFF_ROLE_IDS)

# Tag server ids
# Keep this list in the same order as tag_server_role_ids below.
tag_servers = [
    1369543909843275866,
    1369504281404641421,
    1369568362497048647,
    401823090004328459,
    1369566527547772978,
    1175479734239498341,
    551166126596554775,  # legacy main/source server
]

# Specific tag role id for each tag server above.
# tag_servers[0] -> tag_server_role_ids[0], etc.
tag_server_role_ids = [
    1545511630060654592,  # server 1369543909843275866
    1545512468548288594,  # server 1369504281404641421
    1545513302363217952,  # server 1369568362497048647
    1545513671910883338,  # server 401823090004328459
    1545514277190762577,  # server 1369566527547772978
    1545514523924897892,  # server 1175479734239498341
    1404636843630399488,  # server 551166126596554775
]

# Second tag role to check in each tag server.
# Use the server ID as the key, so entries do NOT have to match
# the number/order of tag_servers.
# Set a role ID to 0, or leave a server out, to disable the second-role check.
tag_server_role_ids_2 = {
    # Independent second-role source server -> source role
    985391650861879337: 1471888850510155960,
}

# Source-role appearance updates mirrored to their corresponding main-server roles.
# Only presentation fields are copied; permissions are never copied or changed.
TAG_ROLE_APPEARANCE_MAPPINGS = {
    985391650861879337: {
        1468322662349537322: 1560403455850446989,
        1462050792541261937: 1560403452859916398,
        1503033401635246201: 1560403429057241098,
    },
}

# Keep second-role diagnostics useful without repeating the same warning every
# 30-second role scan.
_second_role_sync_last_diagnostic: str | None = None


def report_second_role_sync_diagnostic(message: str) -> None:
    global _second_role_sync_last_diagnostic
    if message != _second_role_sync_last_diagnostic:
        print(message)
        _second_role_sync_last_diagnostic = message

# =========================
# PROTECTED ROLES
# =========================
# Anyone with ANY of these role IDs will NOT be kicked.
PROTECTED_ROLE_IDS = {
    1369757095553138768,
    1369843161102549062,
    1369550591713611856,
    1372370152242286702,
    1366518196315881616,
    1388941384437989431,
    1372712786810896456,
}

def is_safe_role_sync_target(role: discord.Role | None) -> bool:
    """Fail closed if a mapped target role is missing or has privileged permissions."""
    if role is None or role.is_default() or role.managed:
        return False
    permissions = role.permissions
    return not any(
        bool(getattr(permissions, permission_name, False))
        for permission_name in ROLE_SYNC_BLOCKED_PERMISSIONS
    )


def is_legacy_role_sync_target(role: discord.Role | None) -> bool:
    """Allow safe role targets and the explicitly configured staff hierarchy roles."""
    if role is None or role.is_default() or role.managed:
        return False
    # Staff roles are intentionally allowlisted for membership syncing only.
    # Their permissions are not copied or edited; existing destination permissions apply.
    return role.id in STAFF_ROLE_IDS or is_safe_role_sync_target(role)


# How often to reconcile tag-role membership (seconds). Role changes are handled immediately.
tag_check_time = 30
# How often to refresh source-server member/role data (seconds).
# The role assignment loop remains fast, but source data is not fetched every second.
TAG_SOURCE_REFRESH_SECONDS = 30

# Automated tag-server kicking is disabled. Role syncing remains enabled.
# Set this to True only to re-enable the kick system intentionally.
KICK_SYSTEM_ENABLED = False

# Separate Sidekick join-kick system. This does not affect the legacy tag-server kick loop.
SIDEKICK_GUILD_ID = 1562475782134038558
SIDEKICK_ALLOWED_ROLE_ID = 1565557652069810317
SIDEKICK_INVITE = "https://discord.gg/zGRPbjqpWv"
SIDEKICK_SETTINGS_FILE = Path(__file__).with_name("sidekick_settings.json")


def load_sidekick_enabled() -> bool:
    """Load the Sidekick toggle; default to enabled on first startup."""
    try:
        with SIDEKICK_SETTINGS_FILE.open("r", encoding="utf-8") as file:
            settings = json.load(file)
        return bool(settings.get("enabled", True)) if isinstance(settings, dict) else True
    except (OSError, json.JSONDecodeError, TypeError):
        return True


def save_sidekick_enabled(enabled: bool) -> None:
    """Persist the Sidekick toggle locally across normal process restarts."""
    try:
        with SIDEKICK_SETTINGS_FILE.open("w", encoding="utf-8") as file:
            json.dump({"enabled": bool(enabled)}, file, indent=2)
    except OSError:
        pass


SIDEKICK_ENABLED = load_sidekick_enabled()


# How often to check for users to kick (minutes)
check_time = 10

# Webhook URLs.
# Set these in environment variables.
KICK_WEBHOOK_URL = os.getenv("KICK_WEBHOOK_URL")
ROLE_WEBHOOK_URL = os.getenv("ROLE_WEBHOOK_URL")
# Invite sent to kicked users
MAIN_SERVER_INVITE = "https://discord.gg/bbc"

# Bot token.
# Set BOT_TOKEN in the environment before starting the bot.
BOT_TOKEN = os.getenv("BOT_TOKEN")
# =========================
# AUTOMATIC ROLE REMOVAL
# =========================
# Remove AUTO_REMOVE_ROLE_ID from anyone in MAIN_SERVER who has either:
# - the explicit trigger role below, or
# - any role listed in STAFF_ROLE_HIERARCHY.
AUTO_REMOVE_TRIGGER_ROLE_ID = 1560399779295535164
AUTO_REMOVE_TRIGGER_ROLE_IDS = {
    AUTO_REMOVE_TRIGGER_ROLE_ID,
    *STAFF_ROLE_IDS,
}
AUTO_REMOVE_ROLE_ID = 1561696044952330411


# =========================
# BLACKLIST HELPERS
# =========================

def load_blacklist() -> set[int]:
    """Load the second-role blacklist from disk."""
    if not BLACKLIST_FILE.exists():
        return set()

    try:
        with BLACKLIST_FILE.open("r", encoding="utf-8") as file:
            data = json.load(file)

        if not isinstance(data, list):
            return set()

        return {int(user_id) for user_id in data}

    except (json.JSONDecodeError, ValueError, TypeError, OSError) as e:
        return set()


def save_blacklist(blacklist: set[int]) -> None:
    """Save the second-role blacklist to disk."""
    try:
        with BLACKLIST_FILE.open("w", encoding="utf-8") as file:
            json.dump(sorted(blacklist), file, indent=2)
    except OSError as e:
        pass


second_role_blacklist = load_blacklist()


def load_user_blacklist(path: Path) -> set[int]:
    """Load a persistent user-ID blacklist from local disk."""
    if not path.exists():
        return set()

    try:
        with path.open("r", encoding="utf-8") as file:
            data = json.load(file)

        if not isinstance(data, list):
            return set()

        return {int(user_id) for user_id in data}
    except (json.JSONDecodeError, ValueError, TypeError, OSError):
        return set()


def _save_user_blacklist_local(path: Path, blacklist: set[int]) -> None:
    """Write a user-ID blacklist to the local filesystem as a fallback cache."""
    try:
        with path.open("w", encoding="utf-8") as file:
            json.dump(sorted(blacklist), file, indent=2)
    except OSError:
        pass


# Initialize these before commands or background tasks can reference them.
# UWUIFY and HOODIFY intentionally share the same Textify blacklist.
textify_blacklist = load_user_blacklist(TEXTIFY_BLACKLIST_FILE)
uwu_user_blacklist = textify_blacklist
hood_user_blacklist = textify_blacklist
uwu_hoodify_ban = load_user_blacklist(TEXTIFY_BAN_FILE)
safechat_ban = load_user_blacklist(SAFECHAT_BAN_FILE)
review_blacklist = load_user_blacklist(REVIEW_BLACKLIST_FILE)


def _github_headers() -> dict[str, str]:
    """Build headers for GitHub's REST API."""
    if not GITHUB_TOKEN:
        raise RuntimeError("GITHUB_TOKEN is not configured in Railway.")

    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "john-the-bot",
    }


def _github_blacklist_path(path: Path) -> str:
    return path.name


def _github_contents_url(path: Path) -> str:
    encoded_path = urllib.parse.quote(
        _github_blacklist_path(path),
        safe="",
    )
    return f"{GITHUB_API_BASE}/repos/{GITHUB_REPO}/contents/{encoded_path}"


def _github_request_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict | None = None,
) -> dict:
    """Perform a GitHub JSON API request with useful error messages."""
    request = urllib.request.Request(
        url,
        headers={
            **_github_headers(),
            "Content-Type": "application/json",
        },
        method=method,
    )

    if payload is not None:
        request.data = json.dumps(payload).encode("utf-8")

    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")
        try:
            details = json.loads(body)
            message = details.get("message", body)
        except (json.JSONDecodeError, AttributeError):
            message = body or str(error)

        raise RuntimeError(
            f"GitHub API HTTP {error.code}: {message}"
        ) from error
    except urllib.error.URLError as error:
        raise RuntimeError(
            f"Could not reach GitHub: {error.reason}"
        ) from error

    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError as error:
        raise RuntimeError("GitHub returned invalid JSON.") from error


def _github_load_sidekick_enabled() -> bool | None:
    """Load Sidekick state from the persistent database branch."""
    if not GITHUB_TOKEN:
        return None

    encoded_branch = urllib.parse.quote(GITHUB_BRANCH, safe="")
    url = f"{_github_contents_url(SIDEKICK_SETTINGS_FILE)}?ref={encoded_branch}"
    try:
        payload = _github_request_json(url)
    except RuntimeError as error:
        if str(error).startswith("GitHub API HTTP 404:"):
            return None
        raise

    encoded_content = payload.get("content", "")
    if not encoded_content:
        return None

    data = json.loads(
        base64.b64decode("".join(str(encoded_content).split())).decode("utf-8")
    )
    if isinstance(data, dict) and isinstance(data.get("enabled"), bool):
        return data["enabled"]
    return None


def _github_save_sidekick_enabled(enabled: bool) -> None:
    """Save Sidekick state on the database branch so deploys do not reset it."""
    if not GITHUB_TOKEN:
        raise RuntimeError("GITHUB_TOKEN is not configured.")

    encoded_branch = urllib.parse.quote(GITHUB_BRANCH, safe="")
    url = f"{_github_contents_url(SIDEKICK_SETTINGS_FILE)}?ref={encoded_branch}"
    blob_sha = None
    try:
        existing = _github_request_json(url)
        blob_sha = existing.get("sha")
    except RuntimeError as error:
        if not str(error).startswith("GitHub API HTTP 404:"):
            raise

    serialized = json.dumps({"enabled": bool(enabled)}, indent=2) + "\n"
    payload = {
        "message": "Update sidekick_settings.json",
        "content": base64.b64encode(serialized.encode("utf-8")).decode("ascii"),
        "branch": GITHUB_BRANCH,
    }
    if blob_sha:
        payload["sha"] = blob_sha

    _github_request_json(
        _github_contents_url(SIDEKICK_SETTINGS_FILE),
        method="PUT",
        payload=payload,
    )


def _github_get_user_blacklist(
    path: Path,
) -> tuple[bool, set[int], str | None]:
    """Fetch a blacklist from GitHub.

    Returns (exists, ids, blob_sha).
    """
    encoded_branch = urllib.parse.quote(GITHUB_BRANCH, safe="")
    url = f"{_github_contents_url(path)}?ref={encoded_branch}"

    try:
        payload = _github_request_json(url)
    except RuntimeError as error:
        if str(error).startswith("GitHub API HTTP 404:"):
            return False, set(), None
        raise

    encoded_content = payload.get("content", "")
    if not encoded_content:
        return True, set(), payload.get("sha")

    try:
        decoded = base64.b64decode(
            "".join(str(encoded_content).split())
        ).decode("utf-8")
        data = json.loads(decoded)
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError(
            f"GitHub blacklist file {_github_blacklist_path(path)!r} has invalid JSON."
        ) from error

    if not isinstance(data, list):
        raise RuntimeError(
            f"GitHub blacklist file {_github_blacklist_path(path)!r} must contain a JSON list."
        )

    try:
        ids = {int(user_id) for user_id in data}
    except (ValueError, TypeError) as error:
        raise RuntimeError(
            f"GitHub blacklist file {_github_blacklist_path(path)!r} contains an invalid user ID."
        ) from error

    return True, ids, payload.get("sha")


def _github_save_user_blacklist(
    path: Path,
    blacklist: set[int],
) -> None:
    """Create or update one user-ID blacklist in GitHub."""
    exists, _, blob_sha = _github_get_user_blacklist(path)

    serialized = json.dumps(sorted(blacklist), indent=2) + "\n"
    payload = {
        "message": f"Update {_github_blacklist_path(path)}",
        "content": base64.b64encode(
            serialized.encode("utf-8")
        ).decode("ascii"),
        "branch": GITHUB_BRANCH,
    }

    if exists and blob_sha:
        payload["sha"] = blob_sha

    _github_request_json(
        _github_contents_url(path),
        method="PUT",
        payload=payload,
    )


GITHUB_USER_BLACKLIST_SYNC_LOCK = asyncio.Lock()
github_blacklist_sync_error: str | None = None


async def save_user_blacklist(
    path: Path,
    blacklist: set[int],
) -> bool:
    """Save locally and permanently sync the blacklist to GitHub."""
    global github_blacklist_sync_error

    _save_user_blacklist_local(path, blacklist)

    if not GITHUB_TOKEN:
        github_blacklist_sync_error = (
            "GITHUB_TOKEN is missing from Railway."
        )
        return False

    async with GITHUB_USER_BLACKLIST_SYNC_LOCK:
        try:
            await asyncio.to_thread(
                _github_save_user_blacklist,
                path,
                set(blacklist),
            )
            github_blacklist_sync_error = None
            return True
        except Exception as error:
            github_blacklist_sync_error = str(error)
            return False


async def sync_user_blacklists_from_github() -> bool:
    """Load the Textify blacklist and command-ban list from GitHub."""
    global textify_blacklist, uwu_user_blacklist, hood_user_blacklist, uwu_hoodify_ban, safechat_ban, review_blacklist, second_role_blacklist, github_blacklist_sync_error

    if not GITHUB_TOKEN:
        github_blacklist_sync_error = (
            "GITHUB_TOKEN is missing from Railway."
        )
        return False

    async with GITHUB_USER_BLACKLIST_SYNC_LOCK:
        try:
            for path, name in (
                (TEXTIFY_BLACKLIST_FILE, "textify"),
                (TEXTIFY_BAN_FILE, "ban"),
                (SAFECHAT_BAN_FILE, "safechat_ban"),
                (REVIEW_BLACKLIST_FILE, "review"),
                (BLACKLIST_FILE, "second_role"),
            ):
                exists, github_ids, _ = await asyncio.to_thread(
                    _github_get_user_blacklist,
                    path,
                )

                if exists:
                    target = (
                        textify_blacklist
                        if name == "textify"
                        else uwu_hoodify_ban
                        if name == "ban"
                        else safechat_ban
                        if name == "safechat_ban"
                        else review_blacklist
                        if name == "review"
                        else second_role_blacklist
                    )
                    target.clear()
                    target.update(github_ids)
                    _save_user_blacklist_local(path, target)
                else:
                    # First run: create the file using any local cached IDs.
                    target = (
                        textify_blacklist
                        if name == "textify"
                        else uwu_hoodify_ban
                        if name == "ban"
                        else safechat_ban
                        if name == "safechat_ban"
                        else review_blacklist
                        if name == "review"
                        else second_role_blacklist
                    )
                    await asyncio.to_thread(
                        _github_save_user_blacklist,
                        path,
                        set(target),
                    )

            github_blacklist_sync_error = None
            return True

        except Exception as error:
            github_blacklist_sync_error = str(error)
            return False


async def ensure_user_blacklists_ready() -> None:
    """Refuse activation until GitHub-backed blacklist state is available."""
    global user_blacklists_synced

    if not GITHUB_TOKEN or user_blacklists_synced:
        return

    if await sync_user_blacklists_from_github():
        user_blacklists_synced = True
        return

    raise RuntimeError(
        github_blacklist_sync_error
        or "The GitHub blacklist could not be synchronized."
    )


class UwuUserBlacklisted(Exception):
    """Raised when a member is blocked from using UWUIFY."""


class HoodUserBlacklisted(Exception):
    """Raised when a member is blocked from using HOODIFY."""


class UserBlacklistStorageUnavailable(Exception):
    """Raised when GitHub-backed blacklist state cannot be verified."""


# BOT SETUP
# =========================

intents = discord.Intents.default()
intents.members = True
intents.guilds = True
intents.message_content = True

bot = discord.Client(intents=intents)


class ExternalAppCommandTree(app_commands.CommandTree):
    """Command tree that rejects DMs and commands from servers where the bot is not installed."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        guild = interaction.guild

        # Never allow application commands from DMs.
        if guild is None:
            try:
                if not interaction.response.is_done():
                    await interaction.response.send_message(
                        "❌ John the Bot commands can only be used inside a server.",
                        ephemeral=True,
                    )
            except Exception:
                pass
            return False

        # Do not rely only on the local guild cache. External App interactions
        # can arrive even when the bot itself is not a member of the server.
        # Check the bot member directly, using the cache first and REST as a
        # fallback so legitimate slash commands do not time out.
        bot_member = guild.me
        if bot_member is None and bot.user is not None:
            try:
                bot_member = await guild.fetch_member(bot.user.id)
            except (discord.NotFound, discord.Forbidden):
                bot_member = None
            except discord.HTTPException:
                bot_member = None

        if bot_member is None:
            try:
                if not interaction.response.is_done():
                    await interaction.response.send_message(
                        "❌ John the Bot must be installed in this server to use its commands.",
                        ephemeral=True,
                    )
            except Exception:
                pass
            return False

        return True


tree = ExternalAppCommandTree(bot)


@tree.command(
    name="sidekick",
    description="Enable or disable automatic kicks in the Sidekick server",
    guild=discord.Object(id=SIDEKICK_GUILD_ID),
)
@app_commands.describe(enabled="Turn automatic Sidekick kicks on or off")
async def sidekick_toggle_command(
    interaction: discord.Interaction,
    enabled: bool,
):
    """Toggle the separate Sidekick join-kick system."""
    global SIDEKICK_ENABLED

    if interaction.guild_id != SIDEKICK_GUILD_ID:
        await interaction.response.send_message(
            "This command can only be used in the Sidekick server.",
            ephemeral=True,
        )
        return

    member_role_ids = {
        role.id for role in getattr(interaction.user, "roles", ())
    }
    if SIDEKICK_ALLOWED_ROLE_ID not in member_role_ids:
        await interaction.response.send_message(
            "You do not have permission to manage the Sidekick system.",
            ephemeral=True,
        )
        return

    SIDEKICK_ENABLED = bool(enabled)
    save_sidekick_enabled(SIDEKICK_ENABLED)
    state = "enabled" if SIDEKICK_ENABLED else "disabled"
    response = f"Sidekick automatic kicks are now **{state}**."
    if GITHUB_TOKEN:
        try:
            await asyncio.to_thread(_github_save_sidekick_enabled, SIDEKICK_ENABLED)
        except Exception:
            response += "\n⚠️ The setting was changed for this run, but GitHub persistence failed."
    else:
        response += "\n⚠️ GITHUB_TOKEN is missing, so the setting may reset after a redeploy."
    await interaction.response.send_message(response, ephemeral=True)


@bot.event
async def on_guild_join(guild: discord.Guild):
    """Register the Sidekick command automatically when John joins that server."""
    if guild.id != SIDEKICK_GUILD_ID:
        return
    try:
        await tree.sync(guild=discord.Object(id=SIDEKICK_GUILD_ID))
    except Exception as error:
        print(f"Sidekick slash command sync failed after joining server: {type(error).__name__}: {error}")



commands_synced = False
sidekick_settings_synced = False
user_blacklists_synced = False
review_update_views_registered = False
review_db_restore_checked = False


# =========================
# MESSAGE DELETION HELPER
# =========================

async def delete_original_message(message: discord.Message) -> bool:
    """Delete a user message, retrying once if Discord has not cached it."""
    guild = message.guild
    bot_member = guild.me if guild is not None else None
    channel_permissions = (
        message.channel.permissions_for(bot_member)
        if bot_member is not None
        else None
    )

    if bot_member is not None:
        pass

    try:
        await message.delete()
        return True
    except discord.NotFound as e:
        return True
    except discord.Forbidden as e:
        pass
    except discord.HTTPException as e:
        pass
    except Exception as e:
        pass


    try:
        fresh_message = await message.channel.fetch_message(message.id)
        pass
    except discord.NotFound as e:
        return True
    except discord.Forbidden as e:
        return False
    except discord.HTTPException as e:
        return False
    except Exception as e:
        return False

    try:
        await fresh_message.delete()
        return True
    except discord.NotFound as e:
        return True
    except discord.Forbidden as e:
        return False
    except discord.HTTPException as e:
        return False
    except Exception as e:
        return False


# =========================
# PROXY MESSAGE HELPERS
# =========================

proxy_requests: dict[int, dict] = {}

def is_proxy_bot_message(message: discord.Message) -> bool:
    """Return True when a message came from a configured proxy bot."""
    author = message.author
    if author.id in PROXY_BOT_IDS:
        return True

    author_name = (
        getattr(author, "name", "")
        or getattr(author, "display_name", "")
        or ""
    ).strip().lower()

    return bool(author.bot and author_name in PROXY_BOT_NAMES)


def remember_proxy_request(message: discord.Message, content: str) -> None:
    """Remember a target using a common proxy-bot command.

    We only remember requests from people already selected for UWUIFY/HOODIFY.
    The next matching proxy-bot response in this channel is then relayed
    through the appropriate transformer.
    """
    if message.author.bot or not content:
        return

    mode_match = re.match(
        r"^\s*[,!](uwu(?:ify)?|hood(?:ify)?)\b",
        content,
        flags=re.IGNORECASE,
    )
    if mode_match is None:
        return

    mode = mode_match.group(1).lower()
    if mode.startswith("uwu"):
        if message.author.id in uwu_user_blacklist:
            return
        if message.author.id not in uwu_targets.get(message.channel.id, set()):
            return
        mode = "uwu"
    else:
        if message.author.id in hood_user_blacklist:
            return
        if message.author.id not in hood_targets.get(message.channel.id, set()):
            return
        mode = "hood"

    proxy_requests[message.channel.id] = {
        "target_id": message.author.id,
        "mode": mode,
        "expires": asyncio.get_running_loop().time() + PROXY_REQUEST_TTL_SECONDS,
    }


async def handle_proxy_message(message: discord.Message) -> bool:
    """Relay the next configured proxy-bot response for an active target."""
    if not is_proxy_bot_message(message):
        return False

    request = proxy_requests.pop(message.channel.id, None)
    if request is None:
        return False

    if request["expires"] < asyncio.get_running_loop().time():
        proxy_requests.pop(message.channel.id, None)
        return False

    target_id = request["target_id"]
    mode = request["mode"]

    target = message.guild.get_member(target_id) if message.guild else None
    if target is None:
        proxy_requests.pop(message.channel.id, None)
        return False

    # The proxy message must be deleted after transformation. Do not create a
    # duplicate transformed message when the bot cannot delete the original.
    bot_member = message.guild.me if message.guild is not None else None
    if (
        bot_member is None
        or not message.channel.permissions_for(bot_member).manage_messages
    ):
        return False

    try:
        if mode == "uwu":
            if target.id in uwu_user_blacklist:
                proxy_requests.pop(message.channel.id, None)
                return False
            if target.id not in uwu_targets.get(message.channel.id, set()):
                proxy_requests.pop(message.channel.id, None)
                return False

            await send_uwu_message(
                message.channel,
                target,
                message.content,
                list(message.embeds),
            )

        elif mode == "hood":
            if target.id in hood_user_blacklist:
                proxy_requests.pop(message.channel.id, None)
                return False
            if target.id not in hood_targets.get(message.channel.id, set()):
                proxy_requests.pop(message.channel.id, None)
                return False

            await send_hood_message(
                message.channel,
                target,
                message.content,
            )

        else:
            proxy_requests.pop(message.channel.id, None)
            return False

        proxy_requests.pop(message.channel.id, None)

        # Replace the proxy bot's original output only after the transformed
        # webhook message was successfully sent.
        await delete_original_message(message)
        return True

    except (UwuMessageBlocked, HoodMessageBlocked):
        # Leave the proxy output alone when the configured content blacklist
        # blocks the transformed message.
        proxy_requests.pop(message.channel.id, None)
        return False
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        return False
    except Exception:
        return False


# =========================
# PREFIX COMMANDS
# =========================

# =========================
# PREFIX BLACKLIST HELPERS
# =========================

def prefix_blacklist_allowed(message: discord.Message) -> bool:
    """Return True when a prefix blacklist command may be used."""
    if message.guild is None or message.guild.id != MAIN_SERVER:
        return False

    if not isinstance(message.author, discord.Member):
        return False

    member_role_ids = {role.id for role in message.author.roles}
    if message.content.strip().lower().startswith(",reviewblacklist "):
        return bool(member_role_ids & REVIEW_BLACKLIST_ALLOWED_ROLE_IDS)

    if BLACKLIST_ALLOWED_ROLE_ID == 0:
        return False

    return BLACKLIST_ALLOWED_ROLE_ID in member_role_ids


async def get_safechat_reply_header(message: discord.Message) -> str | None:
    reference = message.reference
    if reference is None or reference.message_id is None:
        return None

    replied_message = reference.resolved
    if not isinstance(replied_message, discord.Message):
        try:
            replied_message = await message.channel.fetch_message(reference.message_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return None

    return (
        f"-# {message.author.mention} replying to "
        f"{replied_message.author.mention}: {replied_message.jump_url}"
    )


async def resolve_textify_prefix_target(message: discord.Message) -> discord.Member | None:
    """Resolve a UWUIFY/HOODIFY target from a mention, ID, or exact member name.

    Proxy/webhook copies of a command may preserve the visible target text but
    omit Discord's parsed message.mentions list. Try the normal parsed mention
    first, then raw Discord mention tokens, then exact cached member names.
    Ambiguous names are rejected rather than targeting the wrong person.
    """
    guild = message.guild
    if guild is None:
        return None

    # Normal user commands should use Discord's parsed mentions when available.
    for mentioned in getattr(message, "mentions", ()):
        member = guild.get_member(mentioned.id)
        if member is not None:
            return member
        if isinstance(mentioned, discord.Member):
            return mentioned
        try:
            return await guild.fetch_member(mentioned.id)
        except discord.DiscordException:
            pass

    # A relayed command may contain the raw <@id> token without a populated
    # message.mentions list. Resolve only user mentions, never role mentions.
    raw_mention_ids = re.findall(r"<@!?(\d+)>", str(getattr(message, "content", "")))
    for raw_id in raw_mention_ids:
        member = guild.get_member(int(raw_id))
        if member is not None:
            return member
        try:
            return await guild.fetch_member(int(raw_id))
        except discord.DiscordException:
            continue

    # Also support exact usernames/display names and numeric IDs. Test the
    # complete remainder first so a display name with spaces can be resolved
    # when no one-time message follows it; then try the first token for the
    # optional UWUIFY/HOODIFY target + message form.
    command_parts = str(getattr(message, "content", "")).strip().split(maxsplit=1)
    if len(command_parts) < 2:
        return None

    remainder = command_parts[1].strip()
    candidates = [remainder]
    first_token = remainder.split(maxsplit=1)[0] if remainder else ""
    if first_token and first_token != remainder:
        candidates.append(first_token)

    cached_members = list(getattr(guild, "members", ()))
    for candidate in candidates:
        candidate = candidate.strip()
        if candidate.startswith("@") and not candidate.startswith("<@"):
            candidate = candidate[1:]
        if not candidate:
            continue

        if candidate.isdecimal():
            member = guild.get_member(int(candidate))
            if member is not None:
                return member
            try:
                return await guild.fetch_member(int(candidate))
            except discord.DiscordException:
                continue

        for attribute in ("name", "global_name", "display_name"):
            matches = [
                member
                for member in cached_members
                if str(getattr(member, attribute, "") or "").casefold()
                == candidate.casefold()
            ]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                # Exact name collision: require a mention or numeric user ID.
                break

    return None


@bot.event
async def on_message(message: discord.Message):
    """Handle comma-prefix commands and automatic UWU replacement.

    Prefix command messages are intentionally kept instead of being deleted.
    Only normal messages from active UWU targets are replaced/deleted.
    """
    # Remove all messages from the specified bot in configured tag servers.
    # This check must run before the normal bot-message early return below.
    if (
        message.guild is not None
        and message.guild.id in tag_servers
        and message.author.id == 1079456745971261591
    ):
        try:
            await message.delete()
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as error:
            print(
                f"Tag-server bot-message deletion failed in guild "
                f"{message.guild.id}, channel {message.channel.id}, "
                f"message {message.id}: {type(error).__name__}: {error}"
            )
        return

    proxy_message = is_proxy_bot_message(message)

    # Ignore normal bot/webhook messages, but allow configured proxy-bot output
    # through the UWUIFY/HOODIFY enforcement path.
    if message.author.bot and not proxy_message:
        return

    if message.webhook_id is not None and not proxy_message:
        return

    # AI chat handles text channels and threads. Run it before the legacy
    # text-channel-only command pipeline returns for thread messages.
    if isinstance(message.channel, (discord.TextChannel, discord.Thread)):
        await ai_chat_feature.handle_message(message)

    if not isinstance(message.channel, discord.TextChannel):
        return

    content = message.content.strip()

    # Owner/admin-only manual reconciliation with an immediate diagnostic report.
    prefix_root = content.split(maxsplit=1)[0].casefold() if content else ""
    if prefix_root == ",synclegacyroles":
        guild = message.guild
        if guild is None or guild.id != MAIN_SERVER:
            await message.reply(
                "Run ,synclegacyroles in the new main server.",
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        is_owner = guild.owner_id == message.author.id
        is_admin = getattr(getattr(message.author, "guild_permissions", None), "administrator", False)
        if not (is_owner or is_admin):
            await message.reply(
                "Only the server owner or an administrator can run this role sync.",
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        status_message = await message.reply(
            "Checking old-server role mappings and reconciling existing members…",
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        bot_member = guild.me
        if bot_member is None:
            try:
                bot_member = await guild.fetch_member(bot.user.id)
            except discord.DiscordException:
                bot_member = None
        if bot_member is None:
            report = "Role sync failed: couldn't load the bot's member record in the new main server."
        else:
            try:
                report = await sync_legacy_roles_periodically(guild, bot_member, force=True)
            except Exception as error:
                report = f"Role sync failed: {type(error).__name__}: {str(error)[:350]}"
        await status_message.edit(
            content=report[:1900],
            allowed_mentions=discord.AllowedMentions.none(),
        )
        return

    # Award eligible chat activity through the existing Client on_message event.
    # The economy handler catches its own errors so rewards never break commands.
    await economy_feature.chat_activity_listener(message)

    # Parse the readable spaced prefix syntax once so all handlers can use it.
    spaced_parts = content.split(maxsplit=2)
    prefix_command_parts = content.lower().split(maxsplit=1)
    prefix_command = prefix_command_parts[0] if prefix_command_parts else ""

    if prefix_command == ",ai":
        await ai_chat_feature.handle_prefix_command(message, spaced_parts)
        return

    # Active text-transform targets MUST be handled before the large prefix
    # command parser below. This keeps ordinary target messages from getting
    # swallowed by unrelated command handlers.
    if not proxy_message and not prefix_command.startswith(","):
        # Read the authoritative live state directly from the feature modules.
        # Do not rely on star-imported copies in this critical message path.
        hood_target_ids = hoodify_feature.hood_targets.get(message.channel.id, set())
        uwu_target_ids = uwuify_feature.uwu_targets.get(message.channel.id, set())
        has_transformable_content = bool(content or message.embeds or message.attachments)

        # Do not generate placeholder text for image-only messages when the
        # target has the image/embed ban role. Image attachments are never
        # relayed through the three Textify modes for these members.
        if (
            has_image_embed_ban_role(message.author)
            and message.embeds
        ):
            # A link that Discord has turned into an embed is not allowed to
            # pass through any of the three relay modes for this role.
            try:
                await delete_original_message(message)
            except Exception:
                pass
            return

        if (
            has_image_embed_ban_role(message.author)
            and message.attachments
            and not content
        ):
            try:
                await delete_original_message(message)
            except Exception:
                pass
            return

        # SAFECHAT relays the original text/name without transforming it.
        safechat_target_ids = safechat_feature.safechat_targets.get(message.channel.id, set())
        if message.author.id in safechat_target_ids and has_transformable_content:
            if message.author.id in safechat_ban:
                await safechat_feature.disable_safechat_for_user(message.author.id)
                return
            bot_member = message.guild.me if message.guild is not None else None
            if bot_member is None:
                return
            permissions = message.channel.permissions_for(bot_member)
            if not permissions.manage_messages or not permissions.manage_webhooks:
                return
            try:
                image_files = []
                for attachment in message.attachments:
                    if attachment.content_type and attachment.content_type.startswith("image/"):
                        image_files.append(await attachment.to_file())
                await safechat_feature.send_safechat_message(
                    message.channel,
                    message.author,
                    content,
                    list(message.embeds),
                    reply_header=await get_safechat_reply_header(message),
                    files=image_files,
                )
                await delete_original_message(message)
            except Exception:
                pass
            return

        # HOODIFY takes precedence over UWUIFY when a user is active in both modes.
        if message.author.id in hood_target_ids and has_transformable_content:
            if message.author.id in hood_user_blacklist:
                await disable_hood_for_user(message.author.id)
                return

            bot_member = message.guild.me if message.guild is not None else None
            if bot_member is None:
                return

            permissions = message.channel.permissions_for(bot_member)
            if not permissions.manage_messages or not permissions.manage_webhooks:
                return

            try:
                await send_hood_message(message.channel, message.author, content, list(message.embeds))
                deleted = await delete_original_message(message)
            except HoodMessageBlocked:
                pass
            except Exception:
                pass
            return

        if message.author.id in uwu_target_ids and has_transformable_content:
            if message.author.id in uwu_user_blacklist:
                await disable_uwu_for_user(message.author.id)
                return

            bot_member = message.guild.me if message.guild is not None else None
            if bot_member is None:
                return

            permissions = message.channel.permissions_for(bot_member)
            if not permissions.manage_messages or not permissions.manage_webhooks:
                return

            try:
                await send_uwu_message(message.channel, message.author, content, list(message.embeds))
                deleted = await delete_original_message(message)
            except UwuMessageBlocked:
                pass
            except Exception:
                pass
            return


    if prefix_command in {
        ",uwuify", ",unuwuify", ",hoodify", ",unhoodify", ",uwu", ",hood"
    } and uwu_hoodify_user_is_banned(message.author):
        await message.reply(
            "❌ You are banned from using UWUIFY and HOODIFY.",
            mention_author=False,
        )
        return

    # Register proxy requests after the operator-ban check. An active target's
    # proxy command is still recorded, while the command message itself
    # continues through the normal UWUIFY/HOODIFY transformation path.
    remember_proxy_request(message, content)

    # Spaced moderation commands.
    # Combined Textify prefix commands.
    # ,textify blacklist @user
    # ,textify unblacklist @user
    # ,textify status @user
    # ,textify ban @user
    # ,textify unban @user
    if len(spaced_parts) >= 2 and spaced_parts[0].lower() == ",textify":
        textify_action = spaced_parts[1].lower()

        if textify_action in {"blacklist", "unblacklist", "status"}:
            if not prefix_blacklist_allowed(message):
                await message.reply("❌ You do not have permission to use this command.", mention_author=False)
                return
            if not message.mentions:
                await message.reply(
                    "Usage: ,textify blacklist @user | ,textify unblacklist @user | ,textify status @user",
                    mention_author=False,
                )
                return

            target = message.mentions[0]
            if textify_action == "blacklist":
                uwu_user_blacklist.add(target.id)
                hood_user_blacklist.add(target.id)
                await save_user_blacklist(TEXTIFY_BLACKLIST_FILE, textify_blacklist)
                removed = (
                    await disable_uwu_for_user(target.id)
                    + await disable_hood_for_user(target.id)
                )
                response = (
                    f"✅ {target.mention} is now blacklisted from both UWUIFY and HOODIFY."
                    + (f" Removed them from **{removed}** active mode(s)." if removed else "")
                )
            elif textify_action == "unblacklist":
                if target.id not in uwu_user_blacklist and target.id not in hood_user_blacklist:
                    response = f"ℹ️ {target.mention} is not currently blacklisted from UWUIFY or HOODIFY."
                else:
                    uwu_user_blacklist.discard(target.id)
                    hood_user_blacklist.discard(target.id)
                    await save_user_blacklist(TEXTIFY_BLACKLIST_FILE, textify_blacklist)
                    response = f"✅ {target.mention} can use UWUIFY and HOODIFY again."
            else:
                uwu_blacklisted = target.id in uwu_user_blacklist
                hood_blacklisted = target.id in hood_user_blacklist
                if uwu_blacklisted and hood_blacklisted:
                    status = "blacklisted from both UWUIFY and HOODIFY"
                elif uwu_blacklisted:
                    status = "blacklisted from UWUIFY"
                elif hood_blacklisted:
                    status = "blacklisted from HOODIFY"
                else:
                    status = "not blacklisted from UWUIFY or HOODIFY"
                response = f"{target.mention} is **{status}**."

            await message.reply(response, mention_author=False)
            return

        if textify_action in {"ban", "unban"}:
            if not prefix_blacklist_allowed(message):
                await message.reply("❌ You do not have permission to use this command.", mention_author=False)
                return
            if not message.mentions:
                await message.reply(
                    "Usage: ,textify ban @user | ,textify unban @user",
                    mention_author=False,
                )
                return

            target = message.mentions[0]
            if textify_action == "ban":
                if target.id in uwu_hoodify_ban:
                    await message.reply(
                        f"ℹ️ {target.mention} is already banned from running UWUIFY and HOODIFY.",
                        mention_author=False,
                    )
                    return
                uwu_hoodify_ban.add(target.id)
                await save_user_blacklist(TEXTIFY_BAN_FILE, uwu_hoodify_ban)
                removed = (
                    await disable_uwu_for_user(target.id)
                    + await disable_hood_for_user(target.id)
                )
                response = f"✅ {target.mention} is now banned from running UWUIFY and HOODIFY."
                if removed:
                    response += f" Removed {removed} active mode(s)."
            else:
                if target.id not in uwu_hoodify_ban:
                    response = f"ℹ️ {target.mention} is not currently banned from running UWUIFY and HOODIFY."
                else:
                    uwu_hoodify_ban.remove(target.id)
                    await save_user_blacklist(TEXTIFY_BAN_FILE, uwu_hoodify_ban)
                    response = f"✅ {target.mention} can run UWUIFY and HOODIFY again."

            await message.reply(response, mention_author=False)
            return

    if spaced_parts and spaced_parts[0].lower() == ",staffpromote":
        if not (
            message.guild is not None
            and message.guild.id == MAIN_SERVER
            and isinstance(message.author, discord.Member)
            and staff_promotion_command_allowed(message.author)
        ):
            await message.reply(
                "❌ Only Staff Manager or higher can use this command in the main server.",
                mention_author=False,
            )
            return

        promote_parts = content.split(maxsplit=2)
        if len(promote_parts) < 3:
            await message.reply(
                "Usage: ,staffpromote @user @staff-role",
                mention_author=False,
            )
            return

        target = message.mentions[0] if message.mentions else None
        target_token = promote_parts[1].strip("<@!>")
        if target is None:
            try:
                target_id = int(target_token)
            except ValueError:
                target_id = 0
            if target_id:
                target = message.guild.get_member(target_id)
                if target is None:
                    try:
                        target = await message.guild.fetch_member(target_id)
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        target = None

        if target is None:
            await message.reply(
                "❌ Mention a valid member or provide their user ID.",
                mention_author=False,
            )
            return

        target_role = message.role_mentions[0] if message.role_mentions else None
        if target_role is None:
            role_token = promote_parts[2].strip()
            try:
                role_id = int(role_token.strip("<@&>"))
            except ValueError:
                role_id = 0
            if role_id:
                target_role = message.guild.get_role(role_id)
            if target_role is None:
                target_role = next(
                    (role for role in message.guild.roles if role.name.casefold() == role_token.casefold()),
                    None,
                )

        if target_role is None:
            await message.reply(
                "❌ Mention a configured staff role or provide its exact name/ID.",
                mention_author=False,
            )
            return

        _, response = await perform_staff_promotion(message.author, target, target_role)
        await message.reply(response, mention_author=False)
        return

    if spaced_parts and spaced_parts[0].lower() == ",strike":
        if not (
            message.guild is not None
            and message.guild.id == MAIN_SERVER
            and isinstance(message.author, discord.Member)
            and staff_strike_command_allowed(message.author)
        ):
            await message.reply(
                "❌ You do not have permission to use the staff strike system.",
                mention_author=False,
            )
            return

        strike_parts = content.split(maxsplit=3)
        if len(strike_parts) < 4:
            await message.reply(
                "Usage: ,strike @user 7 [temporary|permanent] reason",
                mention_author=False,
            )
            return

        target = message.mentions[0] if message.mentions else None
        target_token = strike_parts[1].strip("<@!>")

        if target is None:
            try:
                target_id = int(target_token)
            except ValueError:
                target_id = 0

            if target_id:
                target = message.guild.get_member(target_id)
                if target is None:
                    try:
                        target = await message.guild.fetch_member(target_id)
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        target = None

        if target is None:
            await message.reply(
                "❌ Mention a valid member or provide their user ID.",
                mention_author=False,
            )
            return

        days = parse_staff_strike_duration(strike_parts[2])
        if days is None:
            await message.reply(
                "❌ Strike duration must be between **7d and 40d**.",
                mention_author=False,
            )
            return

        reason_arg = strike_parts[3].strip()
        reason_parts = reason_arg.split(maxsplit=1)
        demotion_value = "temporary"
        if reason_parts and reason_parts[0].lower() in {"temporary", "permanent"}:
            demotion_value = reason_parts[0].lower()
            reason = reason_parts[1].strip() if len(reason_parts) > 1 else ""
        else:
            reason = reason_arg

        if not reason:
            await message.reply(
                "❌ You must provide a reason for the strike.",
                mention_author=False,
            )
            return

        expired = prune_expired_staff_strikes()
        if expired:
            await handle_expired_staff_strikes(expired)
            await save_staff_strikes()

        current_staff_info = get_staff_role_for_member(target)
        if current_staff_info is None:
            await message.reply(
                "❌ The selected member does not have a configured staff role.",
                mention_author=False,
            )
            return

        original_role_id = get_original_staff_role_id(target.id) or current_staff_info[1].id
        active_before = len(get_user_staff_strikes(target.id))
        if demotion_value == "permanent" and active_before + 1 != STAFF_STRIKE_ACTIVATION_THRESHOLD:
            await message.reply(
                "❌ Choose permanent demotion only when this will be the member's second active strike.",
                mention_author=False,
            )
            return
        if is_duplicate_staff_strike_submission(message.author.id, target.id, days, reason):
            await message.reply(
                "⚠️ This looks like a duplicate strike submission. No additional strike was added.",
                mention_author=False,
            )
            return

        strike = create_staff_strike(
            user_id=target.id,
            reason=reason,
            days=days,
            issued_by=message.author.id,
            original_staff_role_id=original_role_id,
        )
        active_count = len(get_user_staff_strikes(target.id))
        if active_count == STAFF_STRIKE_ACTIVATION_THRESHOLD and demotion_value == "permanent":
            register_permanent_staff_demotion(
                target,
                original_role_id=original_role_id,
                issued_by=message.author.id,
                reason=reason,
            )
        consequence = await apply_staff_strike_consequences(
            target,
            active_count=active_count,
            log_two_strikes=(active_count == 2),
            log_three_strikes=(active_count >= 3),
        )
        synced = await save_staff_strikes()

        log_message = await send_staff_strike_log(
            STAFF_STRIKE_ACTIVE_CHANNEL_ID,
            format_staff_strike(target, strike),
        )
        if log_message is not None:
            strike["log_message_id"] = log_message.id
            await save_staff_strikes()

        await message.reply(
            "✅ Strike issued successfully.",
            mention_author=False,
        )
        return

    if spaced_parts and spaced_parts[0].lower() == ",removestrike":
        if not (
            message.guild is not None
            and message.guild.id == MAIN_SERVER
            and isinstance(message.author, discord.Member)
            and staff_strike_command_allowed(message.author)
        ):
            await message.reply(
                "❌ You do not have permission to use the staff strike system.",
                mention_author=False,
            )
            return

        strike_parts = content.split()
        if len(strike_parts) != 3:
            await message.reply(
                "Usage: ,removestrike @user 1",
                mention_author=False,
            )
            return

        target = message.mentions[0] if message.mentions else None
        target_token = strike_parts[1].strip("<@!>")

        if target is None:
            try:
                target_id = int(target_token)
            except ValueError:
                target_id = 0

            if target_id:
                target = message.guild.get_member(target_id)
                if target is None:
                    try:
                        target = await message.guild.fetch_member(target_id)
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        target = None

        if target is None:
            await message.reply(
                "❌ Mention a valid member or provide their user ID.",
                mention_author=False,
            )
            return

        try:
            strike_number = int(strike_parts[2])
        except ValueError:
            strike_number = 0

        if strike_number < 1:
            await message.reply(
                "❌ Strike number must be 1 or higher.",
                mention_author=False,
            )
            return

        expired = prune_expired_staff_strikes()
        if expired:
            await handle_expired_staff_strikes(expired)
            await save_staff_strikes()

        matching = next(
            (
                strike
                for strike in staff_strikes
                if int(strike.get("user_id", 0)) == target.id
                and int(strike.get("strike_number", 0)) == strike_number
            ),
            None,
        )

        if matching is None:
            await message.reply(
                f"❌ {target.mention} does not have an active strike #{strike_number}.",
                mention_author=False,
            )
            return

        original_role_id = (
            int(matching["original_staff_role_id"])
            if matching.get("original_staff_role_id") is not None
            else get_original_staff_role_id(target.id)
        )

        before_info = get_staff_role_for_member(target)
        before_role_name = before_info[0] if before_info is not None else (
            "Suspended" if len(get_user_staff_strikes(target.id)) >= 3 else "No Staff Role"
        )

        staff_strikes.remove(matching)

        active_count = len(get_user_staff_strikes(target.id))
        consequence = await apply_staff_strike_consequences(
            target,
            active_count=active_count,
            original_role_id_override=original_role_id,
        )
        synced = await save_staff_strikes()

        response = (
            f"✅ Removed strike #{strike_number} from "
            f"{target.mention} / {target.id}.\n\n"
            f"Active strikes: **{active_count}**"
        )

        if consequence is not None:
            old_role, new_role = consequence
            response += f"\nRole action: **{old_role} → {new_role}**"
        elif original_role_id is not None:
            refreshed = await resolve_main_guild_member(target.id) or target
            after_info = get_staff_role_for_member(refreshed)
            after_role_name = after_info[0] if after_info is not None else (
                "Suspended" if active_count >= 3 else "No Staff Role"
            )
            if before_role_name != after_role_name:
                response += f"\nRole action: **{before_role_name} → {after_role_name}**"

        if not synced:
            response += "\n⚠️ GitHub sync failed; the strike removal was saved locally."

        await message.reply(response, mention_author=False)
        return

    if len(spaced_parts) >= 2 and spaced_parts[0].lower() == ",reviewblacklist" and spaced_parts[1].lower() in {"add", "remove", "status"}:
        if not prefix_blacklist_allowed(message):
            await message.reply("❌ You do not have permission to use this review blacklist command.", mention_author=False)
            return
        if not message.mentions:
            await message.reply(
                "Usage: ,reviewblacklist add @user | ,reviewblacklist remove @user | ,reviewblacklist status @user",
                mention_author=False,
            )
            return

        target = message.mentions[0]
        action = spaced_parts[1].lower()

        if action == "add":
            if target.id in review_blacklist:
                response = f"ℹ️ {target.mention} is already blacklisted from reviews."
            else:
                review_blacklist.add(target.id)
                synced = await save_review_blacklist()
                response = f"✅ {target.mention} can no longer submit or update reviews."
                if not synced:
                    response += f"\n⚠️ GitHub sync failed: {github_blacklist_sync_error}"
                await log_review_event(
                    "Review Blacklist Updated",
                    f"{message.author.mention} blacklisted {target.mention} from the review system.",
                    fields=[
                        ("Member", f"{target.mention} / {target.id}", True),
                        ("Changed By", f"{message.author.mention} / {message.author.id}", True),
                    ],
                    color=discord.Color.red(),
                )
        elif action == "remove":
            if target.id not in review_blacklist:
                response = f"ℹ️ {target.mention} is not currently blacklisted from reviews."
            else:
                review_blacklist.remove(target.id)
                synced = await save_review_blacklist()
                response = f"✅ {target.mention} can submit and update reviews again."
                if not synced:
                    response += f"\n⚠️ GitHub sync failed: {github_blacklist_sync_error}"
                await log_review_event(
                    "Review Blacklist Updated",
                    f"{message.author.mention} removed {target.mention} from the review blacklist.",
                    fields=[
                        ("Member", f"{target.mention} / {target.id}", True),
                        ("Changed By", f"{message.author.mention} / {message.author.id}", True),
                    ],
                    color=discord.Color.green(),
                )
        else:
            status = target.id in review_blacklist
            response = f"ℹ️ {target.mention} is **{'blacklisted' if status else 'not blacklisted'}** from the review system."

        await message.reply(response, mention_author=False)
        return

    if len(spaced_parts) >= 2 and spaced_parts[0].lower() == ",blacklist" and spaced_parts[1].lower() in {"add", "remove", "status"}:
        if not prefix_blacklist_allowed(message):
            await message.reply("❌ You do not have permission to use this blacklist command.", mention_author=False)
            return
        if not message.mentions:
            await message.reply("Usage: ,blacklist add @user | ,blacklist remove @user | ,blacklist status @user", mention_author=False)
            return
        target = message.mentions[0]
        action = spaced_parts[1].lower()
        if action == "add":
            second_role_blacklist.add(target.id)
            await save_user_blacklist(BLACKLIST_FILE, second_role_blacklist)
            await message.reply(f"✅ {target.mention} has been added to the second-role blacklist.", mention_author=False)
        elif action == "remove":
            if target.id not in second_role_blacklist:
                response = f"ℹ️ {target.mention} is not currently on the second-role blacklist."
            else:
                second_role_blacklist.remove(target.id)
                await save_user_blacklist(BLACKLIST_FILE, second_role_blacklist)
                response = f"✅ {target.mention} has been removed from the second-role blacklist."
            await message.reply(response, mention_author=False)
        else:
            blacklisted = target.id in second_role_blacklist
            await message.reply(f"{target.mention} is **{'blacklisted' if blacklisted else 'not blacklisted'}** for the second main-server role.", mention_author=False)
        return

    if len(spaced_parts) >= 3 and spaced_parts[0].lower() == ",uwuify" and spaced_parts[1].lower() == "hoodify" and spaced_parts[2].lower() in {"ban", "unban"}:
        if not prefix_blacklist_allowed(message):
            await message.reply("❌ You do not have permission to use this command.", mention_author=False)
            return
        if not message.mentions:
            await message.reply("Usage: ,uwuify hoodify ban @user | ,uwuify hoodify unban @user", mention_author=False)
            return
        target = message.mentions[0]
        action = spaced_parts[2].lower()
        if action == "ban":
            if target.id in uwu_hoodify_ban:
                await message.reply(f"ℹ️ {target.mention} is already banned from UWUIFY and HOODIFY.", mention_author=False)
                return
            uwu_hoodify_ban.add(target.id)
            await save_user_blacklist(TEXTIFY_BAN_FILE, uwu_hoodify_ban)
            removed_uwu = await disable_uwu_for_user(target.id)
            removed_hood = await disable_hood_for_user(target.id)
            removed = removed_uwu + removed_hood
            response = f"✅ {target.mention} is now banned from running UWUIFY and HOODIFY."
            if removed:
                response += f" Removed {removed} active mode(s)."
            await message.reply(response, mention_author=False)
        else:
            if target.id not in uwu_hoodify_ban:
                await message.reply(f"ℹ️ {target.mention} is not currently banned from UWUIFY and HOODIFY.", mention_author=False)
                return
            uwu_hoodify_ban.remove(target.id)
            await save_user_blacklist(TEXTIFY_BAN_FILE, uwu_hoodify_ban)
            await message.reply(f"✅ {target.mention} can run UWUIFY and HOODIFY again.", mention_author=False)
        return
    # Textify is the combined UWUIFY + HOODIFY blacklist interface.

    if proxy_message:
        handled = await handle_proxy_message(message)
        if handled:
            return
        return

    # Active targets were handled above, immediately after BOT-L07.
    # Reaching this point means the author was not handled by UWUIFY/HOODIFY.
    # Only non-target users continue into the command parser.
    remember_proxy_request(message, content)


    # Translate readable mode/count prefixes to the existing command parser.
    if len(spaced_parts) >= 2:
        spaced_root = spaced_parts[0].lower()
        spaced_action = spaced_parts[1].lower()
        if spaced_root == ",uwu" and spaced_action == "count":
            content = ",uwucount"
        if spaced_root == ",uwu" and spaced_action == "count":
            content = ",uwucount"
        elif spaced_root == ",uwu" and message.mentions:
            rest = spaced_parts[2] if len(spaced_parts) >= 3 else ""
            content = ",uwuify " + spaced_action + (f" {rest}" if rest else "")
        elif spaced_root == ",hood" and spaced_action == "count":
            content = ",hoodcount"
        elif spaced_root == ",hood" and message.mentions:
            rest = spaced_parts[2] if len(spaced_parts) >= 3 else ""
            content = ",hoodify " + spaced_action + (f" {rest}" if rest else "")

    # Prefix help with pagination.
    # Prefix SafeChat: self-only toggle.
    if content.lower() == ",safechat":
        if message.author.id in safechat_ban:
            await message.reply(
                "❌ You are banned from using SafeChat.",
                mention_author=False,
            )
            return

        if not isinstance(message.channel, discord.TextChannel):
            await message.reply(
                "❌ This command can only be used in a normal text channel.",
                mention_author=False,
            )
            return

        bot_member = message.guild.me if message.guild is not None else None
        permissions = (
            message.channel.permissions_for(bot_member)
            if bot_member is not None
            else None
        )
        if permissions is None or not permissions.manage_messages or not permissions.manage_webhooks:
            await message.reply(
                "❌ I need **Manage Messages** and **Manage Webhooks** permission in this channel.",
                mention_author=False,
            )
            return

        active_targets = safechat_feature.safechat_targets.get(message.channel.id, set())
        if message.author.id in active_targets:
            try:
                removed = await safechat_feature.disable_safechat_for_user(message.author.id)
                await message.reply(
                    "🛑 SafeChat is now disabled for you in this channel."
                    if removed
                    else "ℹ️ SafeChat was not active for you in this channel.",
                    mention_author=False,
                )
            except Exception:
                await message.reply(
                    "❌ SafeChat could not be disabled.",
                    mention_author=False,
                )
            return

        try:
            await safechat_feature.set_safechat_target(message.channel, message.author)
            await message.reply(
                f"✅ SafeChat is now active for {message.author.mention} in this channel.",
                mention_author=False,
            )
        except safechat_feature.SafeChatUserBlacklisted:
            await message.reply(
                "❌ You are blacklisted or banned from SafeChat.",
                mention_author=False,
            )
        except UserBlacklistStorageUnavailable as error:
            await message.reply(
                f"❌ I could not verify the SafeChat blacklist: {error}",
                mention_author=False,
            )
        except safechat_feature.SafeChatUwuConflict:
            await message.reply(
                "❌ You are already being UWUIFIED.",
                mention_author=False,
            )
        except safechat_feature.SafeChatHoodConflict:
            await message.reply(
                "❌ You are already being HOODIFIED.",
                mention_author=False,
            )
        except discord.Forbidden:
            await message.reply(
                "❌ I need **Manage Messages** and **Manage Webhooks** permission in this channel/server.",
                mention_author=False,
            )
        except discord.HTTPException as error:
            await message.reply(
                f"❌ Discord rejected the SafeChat webhook request: {error}",
                mention_author=False,
            )
        except Exception:
            await message.reply(
                "❌ SafeChat could not be enabled.",
                mention_author=False,
            )
        return

    if content.lower().startswith(",safechatban ") and message.mentions:
        if not safechat_ban_allowed(message.author):
            await message.reply("❌ You do not have permission to use this command.", mention_author=False)
            return
        target = message.mentions[0]
        safechat_ban.add(target.id)
        github_synced = await save_user_blacklist(SAFECHAT_BAN_FILE, safechat_ban)
        removed = await safechat_feature.disable_safechat_for_user(target.id)
        response = f"✅ {target.mention} is now banned from SafeChat."
        if removed:
            response += f" Removed them from **{removed}** active channel(s)."
        if not github_synced:
            response += f"\n⚠️ GitHub sync FAILED.\n`{github_blacklist_sync_error}`"
        await message.reply(response, mention_author=False)
        return

    if content.lower().startswith(",safechatunban ") and message.mentions:
        if not safechat_ban_allowed(message.author):
            await message.reply("❌ You do not have permission to use this command.", mention_author=False)
            return
        target = message.mentions[0]
        if target.id not in safechat_ban:
            await message.reply(f"ℹ️ {target.mention} is not currently banned from SafeChat.", mention_author=False)
            return
        safechat_ban.remove(target.id)
        github_synced = await save_user_blacklist(SAFECHAT_BAN_FILE, safechat_ban)
        response = f"✅ {target.mention} can use SafeChat again."
        if not github_synced:
            response += f"\n⚠️ GitHub sync FAILED.\n`{github_blacklist_sync_error}`"
        await message.reply(response, mention_author=False)
        return

    if content.lower() == ",jelp":
        class JelpView(discord.ui.View):
            def __init__(self):
                super().__init__(timeout=300)
                self.page = 0
                self.pages = [
                    ("General", "`,jelp` — Show this help menu\n`,ping` — Check bot latency\n`,safechat` — Toggle SafeChat for yourself"),
                    ("AI Chat", "`,ai on` — Enable idle AI chat (manager only)\n`,ai off` — Disable AI chat\n`,ai status` — View settings\n`,ai channel #channel` — Choose the chat channel"),
                    ("Textify", "`,uwuify @user` — Enable UWUIFY for a member\n`,unuwuify @user` — Disable UWUIFY\n`,uwu count` — Show active UWUIFY count\n\n`,hoodify @user` — Enable HOODIFY for a member\n`,unhoodify @user` — Disable HOODIFY\n`,hood count` — Show active HOODIFY count"),
                    ("Blackjack", "`,blackjack <bet>` — Play Blackjack with Kevin Bucks\n`,balance` — Check your Kevin Bucks balance\n`,daily` — Claim your daily Kevin Bucks\n`,shop` — Browse the Kevin Bucks shop\n`,buy chatboost/dailyboost` — Purchase a shop item\n`,inventory` — Check active boosts"),
                    ("Mines", "`,mines <bet> [mines]` — Play Mines with Kevin Bucks\nUse 1–12 mines; the default is 3."),
                    ("Slots", "`,slots <bet>` — Play Slots with Kevin Bucks\nOnly the person who started the game can use its buttons."),
                     ("Coin Flip Battle", "`,coinflipbattle @user <bet>` — Challenge another player\nThe challenged player must accept; the coin decides the winner."),
                    ("Reviews", "`,review @user` — Leave a review\n`,updatereview @user` — Request a review update\n`,reviews @user` — View reviews\n`,deletereview ID` — Delete a review\n`,leaderboard` — View the review leaderboard\n`,reviewblacklist add/remove/status @user` — Manage the review blacklist"),
                    ("Staff & Management", "`,strike @user <7-40d> <reason>` — Issue a staff strike\n`,removestrike @user <number>` — Remove a staff strike\n`,safechatban @user` — Staff: ban a user from SafeChat\n`,safechatunban @user` — Staff: unban a user from SafeChat\n\n`,textify blacklist/unblacklist/status @user` — Manage the Textify blacklist\n`,textify ban/unban @user` — Ban/unban UWUIFY + HOODIFY\n`,blacklist add/remove/status @user` — Manage the second-role blacklist\n`,savedb` — Save the review database\n`/cleantagmessages` — Staff: clean old messages from the configured tag-server bot"),
                    ("Custom Roles", ",cr create <name> — Create without a color\n,cr create <color> <name> — Create with a color (hex with/without # or color name)\nExamples: ,cr create My Role\n,cr create red My Role\n,cr create #FF00FF My Role\n,cr color <color> [second-color] — Change its color (e.g. d4b3c3 bdb4bb or dark blue)\n,cr random — Random color\n,cr rename <name> — Rename it\n,cr icon <https-url> — Set its icon\n,cr share <username or user ID> — Share with up to 3 other members\n,cr share — List who can use it\n,cr unshare <username or user ID> — Revoke access\n,cr share remove @role — Leave a shared role\n,cr remove — Delete it\nAlias for ,custom role."),
                ]

            def update_buttons(self):
                self.previous.disabled = self.page == 0
                self.next.disabled = self.page == len(self.pages) - 1

            def embed(self):
                name, value = self.pages[self.page]
                embed = discord.Embed(title="John the Bot — Prefix Commands", description=f"Page **{self.page + 1}/{len(self.pages)}**", color=discord.Color.blurple())
                embed.add_field(name=name, value=value, inline=False)
                embed.set_footer(text="Use Previous and Next to browse commands.")
                return embed

            @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
            async def previous(self, interaction: discord.Interaction, button: discord.ui.Button):
                if self.page > 0: self.page -= 1
                self.update_buttons()
                await interaction.response.edit_message(embed=self.embed(), view=self)

            @discord.ui.button(label="Next", style=discord.ButtonStyle.primary)
            async def next(self, interaction: discord.Interaction, button: discord.ui.Button):
                if self.page < len(self.pages) - 1: self.page += 1
                self.update_buttons()
                await interaction.response.edit_message(embed=self.embed(), view=self)

            async def on_timeout(self):
                for item in self.children: item.disabled = True

        view = JelpView()
        view.update_buttons()
        await message.reply(embed=view.embed(), view=view, mention_author=False)
        return
    # Prefix ping.
    if content.lower() == ",ping":
        latency_ms = round(bot.latency * 1000)
        await message.reply(f"🏓 Pong! `{latency_ms}ms`", mention_author=False)
        return

    # Readable spaced prefix aliases are parsed above.

    # Prefix command to show how many people are currently being UWUified.
    if content.lower() == ",uwucount":
        global_count = get_active_uwu_target_count()
        channel_count = len(uwu_targets.get(message.channel.id, set()))
        await message.reply(
            f"🩷 **UWU count**\n"
            f"Global: **{global_count}/{MAX_ACTIVE_UWU_TARGETS}** people\n"
            f"This channel: **{channel_count}** people",
            mention_author=False,
        )
        return

    # ,unuwuify @user disables UWUIFY for only that member.
    if content.lower().startswith(",unuwuify") and message.mentions:
        if not uwu_user_is_whitelisted(message.author):
            await message.reply(
                "❌ You need one of the allowed UWU roles to use this command.",
                mention_author=False,
            )
            return

        target = message.mentions[0]
        disabled_count = await disable_uwu_for_user(target.id)
        await message.reply(
            f"✅ UWU mode disabled for {target.mention}. "
            f"Removed them from **{disabled_count}** active channel(s).",
            mention_author=False,
        )
        return

    # ,unuwuify @user disables UWUIFY for that member across all active channels.
    if content.lower().startswith(",unuwuify"):
        if not uwu_user_is_whitelisted(message.author):
            await message.reply(
                "❌ You need one of the allowed UWU roles to use this command.",
                mention_author=False,
            )
            return

        if not message.mentions:
            await message.reply(
                "Usage: ,unuwuify @user",
                mention_author=False,
            )
            return

        target = message.mentions[0]
        disabled_count = await disable_uwu_for_user(target.id)
        await message.reply(
            f"✅ UWU mode disabled for {target.mention}. "
            f"Removed them from **{disabled_count}** active channel(s).",
            mention_author=False,
        )
        return

    # Prefix UWUIFY enable command.
    # Use ,unuwuify @user to disable a member. The old ,uwuify on/off forms
    # are intentionally removed.
    if content.lower().startswith(",uwuify"):
        if not uwu_user_is_whitelisted(message.author):
            try:
                await message.reply(
                    "❌ You need one of the allowed UWU roles to use this command.",
                    mention_author=False,
                )
            except (discord.Forbidden, discord.HTTPException):
                pass
            return

        parts = content.split(maxsplit=2)
        target = await resolve_textify_prefix_target(message)
        if target is None:
            await message.reply(
                "Usage: `,uwuify @user` (or provide an exact username/user ID)",
                mention_author=False,
            )
            return

        bot_member = message.guild.me if message.guild is not None else None
        if bot_member is None or not (
            message.channel.permissions_for(bot_member).manage_messages
            and message.channel.permissions_for(bot_member).manage_webhooks
        ):
            await message.reply(
                "❌ I need **Manage Messages** and **Manage Webhooks** permission in this channel to replace messages.",
                mention_author=False,
            )
            return

        try:
            await set_uwu_target(message.channel, target)

            if len(parts) >= 3:
                try:
                    await send_uwu_message(message.channel, target, parts[2])
                except UwuMessageBlocked as blocked_error:
                    await message.reply(
                        f"❌ That message was not sent through the UWU webhook because it contains a blacklisted word/phrase: `{blocked_error}`",
                        mention_author=False,
                    )
                    return

            await message.reply(
                f"✅ Uwu mode is active for {target.mention} in this channel. "
                f"Active people: **{get_active_uwu_target_count()}/{MAX_ACTIVE_UWU_TARGETS}**.",
                mention_author=False,
            )
        except UwuUserBlacklisted:
            await message.reply(
                f"❌ {target.mention} is blacklisted from using UWUIFY.",
                mention_author=False,
            )
        except UserBlacklistStorageUnavailable as error:
            await message.reply(
                "❌ I could not verify the UWUIFY blacklist from GitHub, "
                f"so I will not activate this target. Error: `{error}`",
                mention_author=False,
            )
        except UwuHoodifyConflict:
            await message.reply(
                f"❌ {target.mention} is already being HOODIFIED. A person cannot be UWUIFIED and HOODIFIED at the same time.",
                mention_author=False,
            )
        except UwuTargetLimitReached:
            await message.reply(
                f"❌ The global limit of {MAX_ACTIVE_UWU_TARGETS} UWUified people has been reached. "
                "Use `,unuwuify @user` or `/unuwuify @user` to disable UWU for one member.",
                mention_author=False,
            )
        except discord.Forbidden:
            await message.reply(
                "❌ I need **Manage Messages** and **Manage Webhooks** permission in this channel/server.",
                mention_author=False,
            )
        except discord.HTTPException as e:
            await message.reply(
                f"❌ Discord rejected the uwu webhook request: `{e}`",
                mention_author=False,
            )
        except Exception as e:
            await message.reply(
                f"❌ Uwu command failed: `{e}`",
                mention_author=False,
            )
        return
    # -------------------------
    # HOODIFY COMMANDS / AUTOMATIC MODE
    # -------------------------
    if content.lower() in {",hoodcount", ",hood count"}:
        global_count = get_active_hood_target_count()
        channel_count = len(hood_targets.get(message.channel.id, set()))
        await message.reply(
            f"🖤 **HOODIFY count**\n"
            f"Global: **{global_count}/{MAX_ACTIVE_HOOD_TARGETS}** people\n"
            f"This channel: **{channel_count}** people",
            mention_author=False,
        )
        return

    # ,unhoodify @user disables HOODIFY for only that member.
    if content.lower().startswith(",unhoodify") and message.mentions:
        if not hood_user_is_whitelisted(message.author):
            await message.reply(
                "❌ You need one of the allowed HOODIFY roles to use this command.",
                mention_author=False,
            )
            return

        target = message.mentions[0]
        disabled_count = await disable_hood_for_user(target.id)
        await message.reply(
            f"✅ HOODIFY disabled for {target.mention}. "
            f"Removed them from **{disabled_count}** active channel(s).",
            mention_author=False,
        )
        return

    # ,unhoodify @user disables HOODIFY for that member across all active channels.
    if content.lower().startswith(",unhoodify"):
        if not hood_user_is_whitelisted(message.author):
            await message.reply(
                "❌ You need one of the allowed HOODIFY roles to use this command.",
                mention_author=False,
            )
            return

        if not message.mentions:
            await message.reply(
                "Usage: ,unhoodify @user",
                mention_author=False,
            )
            return

        target = message.mentions[0]
        disabled_count = await disable_hood_for_user(target.id)
        await message.reply(
            f"✅ HOODIFY disabled for {target.mention}. "
            f"Removed them from **{disabled_count}** active channel(s).",
            mention_author=False,
        )
        return

    # Prefix HOODIFY enable command.
    # Use ,unhoodify @user to disable a member. The old ,hoodify on/off forms
    # are intentionally removed.
    if content.lower().startswith(",hoodify"):
        if not hood_user_is_whitelisted(message.author):
            try:
                await message.reply(
                    "❌ You need one of the allowed HOODIFY roles to use this command.",
                    mention_author=False,
                )
            except (discord.Forbidden, discord.HTTPException):
                pass
            return

        parts = content.split(maxsplit=2)
        target = await resolve_textify_prefix_target(message)
        if target is None:
            await message.reply(
                "Usage: `,hoodify @user` (or provide an exact username/user ID)",
                mention_author=False,
            )
            return
        bot_member = message.guild.me if message.guild is not None else None
        permissions = (
            message.channel.permissions_for(bot_member)
            if bot_member is not None
            else None
        )
        if (
            permissions is None
            or not permissions.manage_messages
            or not permissions.manage_webhooks
        ):
            await message.reply(
                "❌ I need **Manage Messages** and **Manage Webhooks** permission in this channel.",
                mention_author=False,
            )
            return

        try:
            await set_hood_target(message.channel, target)

            if len(parts) >= 3:
                try:
                    await send_hood_message(message.channel, target, parts[2])
                except HoodMessageBlocked as blocked_error:
                    await message.reply(
                        f"❌ That message was not sent through the HOODIFY webhook because it contains a blacklisted word/phrase: `{blocked_error}`",
                        mention_author=False,
                    )
                    return

            await message.reply(
                f"✅ HOODIFY is active for {target.mention} in this channel. "
                f"Active people: **{get_active_hood_target_count()}/{MAX_ACTIVE_HOOD_TARGETS}**.",
                mention_author=False,
            )
        except HoodUserBlacklisted:
            await message.reply(
                f"❌ {target.mention} is blacklisted from using HOODIFY.",
                mention_author=False,
            )
        except UserBlacklistStorageUnavailable as error:
            await message.reply(
                "❌ I could not verify the HOODIFY blacklist from GitHub, "
                f"so I will not activate this target. Error: `{error}`",
                mention_author=False,
            )
        except HoodUwuConflict:
            await message.reply(
                f"❌ {target.mention} is already being UWUIFIED. A person cannot be UWUIFIED and HOODIFIED at the same time.",
                mention_author=False,
            )
        except HoodTargetLimitReached:
            await message.reply(
                f"❌ The global limit of {MAX_ACTIVE_HOOD_TARGETS} HOODIFIED people has been reached. "
                "Use `,unhoodify @user` or `/unhoodify @user` to disable HOODIFY for one member.",
                mention_author=False,
            )
        except discord.Forbidden:
            await message.reply(
                "❌ I need **Manage Messages** and **Manage Webhooks** permission in this channel/server.",
                mention_author=False,
            )
        except discord.HTTPException as e:
            await message.reply(
                f"❌ Discord rejected the HOODIFY webhook request: `{e}`",
                mention_author=False,
            )
        except Exception as e:
            await message.reply(
                f"❌ HOODIFY command failed: `{e}`",
                mention_author=False,
            )
        return
    # -------------------------
    # SAFECHAT PREFIX COMMANDS
    # -------------------------
    safechat_parts = content.split(maxsplit=2)

    # Staff-only SafeChat ban/unban.
    if len(safechat_parts) >= 2 and safechat_parts[0].lower() == ",safechat" and safechat_parts[1].lower() in {"ban", "unban"}:
        if not isinstance(message.author, discord.Member) or not safechat_ban_allowed(message.author):
            await message.reply("❌ You need a configured staff role to use SafeChat ban/unban.", mention_author=False)
            return
        if not message.mentions:
            await message.reply("Usage: ,safechat ban @user | ,safechat unban @user", mention_author=False)
            return
        target = message.mentions[0]
        action = safechat_parts[1].lower()
        if action == "ban":
            safechat_ban.add(target.id)
            saved = await save_user_blacklist(SAFECHAT_BAN_FILE, safechat_ban)
            removed = await safechat_feature.disable_safechat_for_user(target.id)
            response = f"✅ {target.mention} is now banned from SafeChat." if saved else f"⚠️ {target.mention} is banned from SafeChat locally, but the GitHub save failed."
            if removed:
                response += f" Removed them from **{removed}** active channel(s)."
        else:
            if target.id not in safechat_ban:
                response = f"ℹ️ {target.mention} is not currently banned from SafeChat."
            else:
                safechat_ban.discard(target.id)
                saved = await save_user_blacklist(SAFECHAT_BAN_FILE, safechat_ban)
                response = f"✅ {target.mention} can use SafeChat again." if saved else f"⚠️ {target.mention} was unbanned locally, but the GitHub save failed."
        await message.reply(response, mention_author=False)
        return

    # Kevin Bucks shop and inventory prefix commands.
    if await economy_feature.handle_prefix(message):
        return

    # Kevin Bucks / Blackjack prefix commands.
    if await blackjack_feature.handle_prefix(message):
        return

    # Mines prefix command.
    if await mines_feature.handle_prefix(message):
        return

    # Slots prefix command.
    if await slots_feature.handle_prefix(message):
        return

    # Coin Flip Battle prefix command.
    if await coinflip_feature.handle_prefix(message):
        return

    # Staff-restricted personal custom-role commands.
    if await custom_role_feature.handle_prefix(message):
        return

    # Review, leaderboard, and remaining staff prefix commands.
    try:
        if await handle_prefix_review_command(message, content):
            return
    except (discord.Forbidden, discord.HTTPException):
        return
    except Exception as error:
        print(
            f"Prefix command failed: {type(error).__name__}: {error}"
        )
        try:
            await message.reply(
                "❌ That prefix command could not be completed.",
                mention_author=False,
            )
        except (discord.Forbidden, discord.HTTPException):
            pass
        return


# =========================
# REVIEW / LEADERBOARD / STRIKE PREFIX COMMANDS
# =========================

async def interaction_from_prefix_update_modal(message, target, current_review):
    await message.reply(
        "Click **Update Review** to open the update form.",
        view=PrefixUpdateView(target, current_review),
        mention_author=False,
    )


class PrefixUpdateView(discord.ui.View):
    def __init__(self, target, current_review):
        super().__init__(timeout=120)
        self.target = target
        self.current_review = current_review

    @discord.ui.button(label="Update Review", style=discord.ButtonStyle.primary)
    async def open_modal(self, interaction, button):
        if interaction.user.id != self.current_review["reviewer_id"]:
            await interaction.response.send_message(
                "Only the person who wrote this review can update it.",
                ephemeral=False,
            )
            return
        await interaction.response.send_modal(
            UpdateReviewModal(self.target, self.current_review)
        )


async def send_prefix_leaderboard(message):
    # Render the same sentiment-page leaderboard as the slash command.
    try:
        store = await asyncio.to_thread(reviews_feature._load_shared_review_store)
        stats_by_target, liked, reviewed, neutral, disliked = (
            leaderboard_feature._build_leaderboard_rows(store)
        )
        view = leaderboard_feature.LeaderboardPaginationView(
            message.guild,
            stats_by_target,
            liked,
            reviewed,
            neutral,
            disliked,
        )
        await message.reply(
            embed=await view.make_embed(),
            view=view,
            mention_author=False,
        )
    except Exception as error:
        print(f"Prefix leaderboard failed: {type(error).__name__}: {error}")
        await message.reply(
            "I couldn't load the leaderboard right now. Please try again in a moment.",
            mention_author=False,
        )


async def handle_prefix_review_command(message, content):
    parts = content.split(maxsplit=2)
    command = parts[0].lower() if parts else ""

    # Prefix review commands are restricted to the main server as well.
    review_prefix_commands = {
        ",review",
        ",updatereview",
        ",reviews",
        ",deletereview",
        ",reviewblacklist",
    }
    if command in review_prefix_commands and (
        message.guild is None or message.guild.id != MAIN_SERVER
    ):
        await message.reply(
            "❌ The review system can only be used in the main server.",
            mention_author=False,
        )
        return True

    if command == ",review":
        if not message.mentions:
            await message.reply("Usage: ,review @user", mention_author=False)
            return True
        if review_user_is_blacklisted(message.author.id):
            await message.reply("You are blacklisted from the review system.", mention_author=False)
            return True
        target = message.mentions[0]
        if target.id == message.author.id:
            await message.reply("You can't review yourself.", mention_author=False)
            return True
        if get_user_review(target.id, message.author.id):
            await message.reply("You already reviewed this user. Use ,updatereview @user to request a change.", mention_author=False)
            return True
        await message.reply("**select your star rating:**", view=StarView(target), mention_author=False)
        return True

    if command == ",updatereview":
        if not message.mentions:
            await message.reply("Usage: ,updatereview @user", mention_author=False)
            return True
        if review_user_is_blacklisted(message.author.id):
            await message.reply("You are blacklisted from the review system.", mention_author=False)
            return True
        target = message.mentions[0]
        if target.id == message.author.id:
            await message.reply("You cannot update a review for yourself.", mention_author=False)
            return True
        await refresh_local_review_db_from_github()
        current = get_user_review(target.id, message.author.id)
        if not current:
            await message.reply("You have not reviewed this user yet. Use ,review @user first.", mention_author=False)
            return True
        await interaction_from_prefix_update_modal(message, target, current)
        return True

    if command == ",reviews":
        if not message.mentions:
            await message.reply("Usage: ,reviews @user", mention_author=False)
            return True
        target = message.mentions[0]
        await refresh_local_review_db_from_github()
        review_list = get_reviews(target.id)
        if not review_list:
            await message.reply(f"{target.display_name} has no reviews yet.", mention_author=False)
            return True
        view = ReviewPagination(target=target, reviews=review_list)
        await message.reply(embed=view.make_embed(), view=view, mention_author=False)
        return True

    if command == ",deletereview":
        if len(parts) < 2:
            await message.reply("Usage: ,deletereview 123", mention_author=False)
            return True
        if not isinstance(message.author, discord.Member) or not any(role.id in DELETE_REVIEW_ALLOWED_ROLE_IDS for role in message.author.roles):
            await message.reply("You do not have permission to delete reviews.", mention_author=False)
            return True
        try:
            review_id = int(parts[1])
        except ValueError:
            await message.reply("Review ID must be a number.", mention_author=False)
            return True
        await refresh_local_review_db_from_github()
        review = get_review(review_id)
        if not review:
            await message.reply("Review not found.", mention_author=False)
            return True
        delete_review(review_id)
        asyncio.create_task(sync_review_db_to_github_locked())
        await log_review_event(
            "Review Removed",
            f"{message.author.mention} removed review #{review_id}.",
            fields=[
                ("Review ID", f"Review #{review_id}", True),
                ("Removed By", f"{message.author.mention} / {message.author.id}", False),
                ("Reviewer", f"<@{review['reviewer_id']}> / {review['reviewer_id']}", False),
                ("Target", f"<@{review['target_id']}> / {review['target_id']}", False),
                ("Rating", review_stars(int(review["rating"])), True),
                ("Comment", str(review.get("comment") or "No comment")[:1024], False),
            ],
            color=discord.Color.red(),
        )
        await message.reply(f"Review {review_id} deleted.", mention_author=False)
        return True

    if command in {",leaderboard", ",leaderbored"}:
        await send_prefix_leaderboard(message)
        return True

    if command == ",savedb":
        if not isinstance(message.author, discord.Member) or REVIEW_DB_SAVE_ROLE_ID not in {role.id for role in message.author.roles}:
            await message.reply("You do not have permission to use ,savedb.", mention_author=False)
            return True
        success, error = await sync_review_db_to_github_locked()
        if success:
            await message.reply("The review database was saved to GitHub successfully.", mention_author=False)
        else:
            await message.reply(f"Could not save the review database to GitHub: {error}", mention_author=False)
        return True

    if command == ",strikes":
        if not (message.guild and message.guild.id == MAIN_SERVER and isinstance(message.author, discord.Member) and staff_strike_command_allowed(message.author)):
            await message.reply("You do not have permission to use the staff strike system.", mention_author=False)
            return True
        if not message.mentions:
            await message.reply("Usage: ,strikes @user", mention_author=False)
            return True
        target = message.mentions[0]
        expired = prune_expired_staff_strikes()
        if expired:
            await handle_expired_staff_strikes(expired)
            await save_staff_strikes()
        strikes = get_user_staff_strikes(target.id)
        if not strikes:
            await message.reply(f"{target.mention} / {target.id} has no active strikes.", mention_author=False)
            return True
        await message.reply(
            f"{target.mention} / {target.id}\n\n" + "\n\n".join(f"strike #{int(s['strike_number'])}: {s['reason']}" for s in strikes),
            mention_author=False,
        )
        return True

    return False

# =========================
# WEBHOOK
# =========================

WEBHOOK_DEBUG = os.getenv("WEBHOOK_DEBUG", "1").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}

last_webhook_error: str | None = None


def _report_webhook_error(title, error):
    """Print webhook failures when WEBHOOK_DEBUG is enabled."""
    global last_webhook_error
    last_webhook_error = f"{type(error).__name__}: {error}"

    if not WEBHOOK_DEBUG:
        return

    print(
        f"Webhook failed [{title}]: "
        f"{last_webhook_error}"
    )


def _build_webhook_view(title, description, color, fields=None):
    """Build a Components V2 layout for role/kick event webhooks."""
    view = discord.ui.LayoutView(timeout=None)
    container = discord.ui.Container(accent_color=color)
    container.add_item(
        discord.ui.TextDisplay(content=f"## {title}\n{description}")
    )

    inline_fields = []
    for name, value, inline in fields or []:
        field_text = f"**{name}**: {value}"
        if inline:
            inline_fields.append(field_text)
        else:
            if inline_fields:
                container.add_item(
                    discord.ui.TextDisplay(content="  •  ".join(inline_fields))
                )
                inline_fields.clear()
            container.add_item(discord.ui.TextDisplay(content=field_text))

    if inline_fields:
        container.add_item(
            discord.ui.TextDisplay(content="  •  ".join(inline_fields))
        )

    timestamp = int(discord.utils.utcnow().timestamp())
    container.add_item(
        discord.ui.TextDisplay(content=f"-# Tag Server Bot • <t:{timestamp}:F>")
    )
    view.add_item(container)
    return view


async def send_webhook(
    webhook_url,
    title,
    description,
    color=discord.Color.blurple(),
    fields=None,
    webhook_name="WEBHOOK_URL",
) -> bool:
    """Send a Components V2 message through a Discord webhook."""
    if not webhook_url:
        _report_webhook_error(
            title,
            RuntimeError(f"{webhook_name} is not configured."),
        )
        return False

    webhook_url = webhook_url.strip()

    # Discord can issue webhook URLs on several official Discord hosts,
    # including ptb.discord.com. Validate the webhook path instead of
    # requiring the stable discord.com hostname.
    parsed_webhook_url = urllib.parse.urlparse(webhook_url)
    webhook_host = (parsed_webhook_url.hostname or "").lower()
    valid_discord_host = (
        webhook_host == "discord.com"
        or webhook_host.endswith(".discord.com")
        or webhook_host == "discordapp.com"
        or webhook_host.endswith(".discordapp.com")
    )

    if (
        parsed_webhook_url.scheme != "https"
        or not valid_discord_host
        or not parsed_webhook_url.path.startswith("/api/webhooks/")
    ):
        _report_webhook_error(
            title,
            RuntimeError(
                f"{webhook_name} does not look like a Discord webhook URL."
            ),
        )
        return False

    try:
        # Use the bot client rather than Discord.py's private HTTP session.
        webhook = discord.Webhook.from_url(
            webhook_url.strip(),
            client=bot,
        )
        view = _build_webhook_view(title, description, color, fields)

        # Do not send an empty username override. Discord can reject the
        # request when the override is present but blank.
        await webhook.send(
            view=view,
            allowed_mentions=discord.AllowedMentions(
                everyone=False,
                roles=False,
                users=True,
                replied_user=False,
            ),
            wait=True,
        )
        return True

    except (discord.Forbidden, discord.NotFound, discord.HTTPException) as error:
        _report_webhook_error(title, error)
        return False
    except Exception as error:
        _report_webhook_error(title, error)
        return False

async def send_role_webhook(
    title,
    description,
    color=discord.Color.blurple(),
    fields=None,
) -> bool:
    """Send a role-system event through ROLE_WEBHOOK_URL."""
    return await send_webhook(
        ROLE_WEBHOOK_URL,
        title=title,
        description=description,
        color=color,
        fields=fields,
        webhook_name="ROLE_WEBHOOK_URL",
    )


async def send_kick_webhook(
    title,
    description,
    color=discord.Color.blurple(),
    fields=None,
) -> bool:
    """Send a kick-system event through KICK_WEBHOOK_URL."""
    return await send_webhook(
        KICK_WEBHOOK_URL,
        title=title,
        description=description,
        color=color,
        fields=fields,
        webhook_name="KICK_WEBHOOK_URL",
    )


# =========================
# SLASH COMMAND PERMISSION
# =========================

async def blacklist_command_check(interaction: discord.Interaction) -> bool:
    """Only allow the configured role to use blacklist commands in the main server."""
    if interaction.guild_id != MAIN_SERVER:
        raise app_commands.CheckFailure("This command can only be used in the main server.")

    if BLACKLIST_ALLOWED_ROLE_ID == 0:
        raise app_commands.CheckFailure("BLACKLIST_ALLOWED_ROLE_ID is not configured.")

    if not isinstance(interaction.user, discord.Member):
        raise app_commands.CheckFailure("Could not verify your server roles.")

    if BLACKLIST_ALLOWED_ROLE_ID not in {role.id for role in interaction.user.roles}:
        raise app_commands.CheckFailure(
            "You do not have the role required to use this command."
        )

    return True


def uwu_hoodify_user_is_banned(member: discord.Member | discord.User) -> bool:
    return member.id in uwu_hoodify_ban


# =========================
# SLASH COMMANDS
# =========================

# Slash-command groups. Discord does not allow literal spaces in command names,
# so grouped commands provide the visible spaced layout.
# Legacy groups kept only for backwards-compatible internal handlers.
uwuify_group = app_commands.Group(name="legacy_uwuify", description="Legacy")
uwuify_hoodify_group = app_commands.Group(name="legacy_hoodify", description="Legacy")
uwu_group = app_commands.Group(name="legacy_uwu", description="Legacy")
hood_group = app_commands.Group(name="legacy_hood", description="Legacy")
blacklist_group = app_commands.Group(name="blacklist", description="Manage the second-role blacklist")
textify_group = app_commands.Group(name="textify", description="Manage UWUIFY and HOODIFY controls")
# ============================================================
# REVIEW BLACKLIST HELPERS
# ============================================================

@textify_group.command(
    name="ban",
    description="Prevent a member from running UWUIFY or HOODIFY.",
)
@app_commands.describe(member="The member to ban from UWUIFY and HOODIFY")
@app_commands.check(blacklist_command_check)
async def uwuify_hoodify_ban_command(interaction: discord.Interaction, member: discord.Member):
    await interaction.response.defer(ephemeral=False)
    if member.id in uwu_hoodify_ban:
        await interaction.followup.send(
            f"ℹ️ {member.mention} is already banned from UWUIFY and HOODIFY.",
            ephemeral=False,
        )
        return

    uwu_hoodify_ban.add(member.id)
    await save_user_blacklist(TEXTIFY_BAN_FILE, uwu_hoodify_ban)
    removed_uwu = await disable_uwu_for_user(member.id)
    removed_hood = await disable_hood_for_user(member.id)

    removed = removed_uwu + removed_hood
    await interaction.followup.send(
        f"✅ {member.mention} is now banned from running UWUIFY and HOODIFY."
        + (f" Removed {removed} active mode(s)." if removed else ""),
        ephemeral=False,
    )


@textify_group.command(
    name="unban",
    description="Allow a member to run UWUIFY and HOODIFY again.",
)
@app_commands.describe(member="The member to unban from UWUIFY and HOODIFY")
@app_commands.check(blacklist_command_check)
async def uwuify_hoodify_unban_command(interaction: discord.Interaction, member: discord.Member):
    await interaction.response.defer(ephemeral=False)
    if member.id not in uwu_hoodify_ban:
        await interaction.followup.send(
            f"ℹ️ {member.mention} is not currently banned from UWUIFY and HOODIFY.",
            ephemeral=False,
        )
        return

    uwu_hoodify_ban.remove(member.id)
    await save_user_blacklist(TEXTIFY_BAN_FILE, uwu_hoodify_ban)
    await interaction.followup.send(
        f"✅ {member.mention} can run UWUIFY and HOODIFY again.",
        ephemeral=False,
    )


class SlashJelpView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=300)
        self.page = 0
        self.pages = [
            ("General", "`/jelp` — Show this help menu\n`/ping` — Check bot latency"),
            ("AI Chat", "`/ai on` — Enable idle AI chat (manager only)\n`/ai off` — Disable AI chat\n`/ai status` — View settings\n`/ai channel #channel` — Choose the chat channel"),
            ("Blackjack", "`/blackjack <bet>` — Play Blackjack with Kevin Bucks\n`/balance` — Check your Kevin Bucks balance\n`/daily` — Claim your daily Kevin Bucks"),
            ("Slots", "`/slots <bet>` — Play Slots with Kevin Bucks\nOnly the person who started the game can use its buttons."),
            ("Coin Flip Battle", "`/coinflipbattle @user <bet>` — Challenge another player\nThe challenged player must accept; the coin decides the winner."),
            ("SafeChat", "`/safechat` — Toggle SafeChat for yourself\nSafeChat relays your messages through a temporary webhook and replaces the original message."),
            ("UWUIFY & HOODIFY", "`/uwuify @user` — Enable UWUIFY\n`/unuwuify @user` — Disable UWUIFY\n`/uwucount` — Show active UWUIFY count\n\n`/hoodify @user` — Enable HOODIFY\n`/unhoodify @user` — Disable HOODIFY\n`/hoodcount` — Show active HOODIFY count"),
            ("Reviews", "`/review @user` — Leave a review\n`/updatereview @user` — Request a review update\n`/reviews @user` — View reviews\n`/deletereview ID` — Delete a review\n`/leaderboard` — View the review leaderboard"),
            ("Management", "`/safechat` — Toggle SafeChat for yourself\n`/safechatban @user` — Staff: ban a user from SafeChat\n`/safechatunban @user` — Staff: unban a user from SafeChat\n`/textify blacklist/unblacklist/status @user` — Manage Textify\n`/textify ban/unban @user` — Ban/unban UWUIFY + HOODIFY\n`/blacklist add/remove/status @user` — Manage the second-role blacklist\n`/savedb` — Save the review database\n`/cleantagmessages` — Staff: clean old messages from the configured tag-server bot"),
            ("Custom Roles", "/custom role create <name> <color> [second_color] — Create your role\n/custom role color <color> [second_color] — Change its color\n/custom role random — Random color\n/custom role rename <name> — Rename it\n/custom role icon <url> — Set its icon\n/custom role share [target] — Share by exact username, display name, or numeric user ID; leave blank to list shares\n/custom role unshare <target> — Revoke access using a username or user ID\n/custom role remove — Delete it"),
        ]
    def update_buttons(self):
        self.previous.disabled = self.page == 0
        self.next.disabled = self.page == len(self.pages) - 1
    def embed(self):
        name, value = self.pages[self.page]
        embed = discord.Embed(title="John the Bot — Slash Commands", description=f"Page **{self.page + 1}/{len(self.pages)}**", color=discord.Color.blurple())
        embed.add_field(name=name, value=value, inline=False)
        embed.set_footer(text="Use Previous and Next to browse commands.")
        return embed
    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.page > 0: self.page -= 1
        self.update_buttons()
        await interaction.response.edit_message(embed=self.embed(), view=self)
    @discord.ui.button(label="Next", style=discord.ButtonStyle.primary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.page < len(self.pages) - 1: self.page += 1
        self.update_buttons()
        await interaction.response.edit_message(embed=self.embed(), view=self)
    async def on_timeout(self):
        for item in self.children: item.disabled = True
@tree.command(
    name="jelp",
    description="Show John the Bot's available slash commands.",
)
async def jelp_command(interaction: discord.Interaction):
    view = SlashJelpView()
    await interaction.response.send_message(
        embed=view.embed(),
        view=view,
        ephemeral=False,
    )


@tree.command(
    name="cleantagmessages",
    description="Delete historical messages from the configured tag-server bot.",
)
async def clean_tag_bot_messages_command(interaction: discord.Interaction):
    """Rescan configured tag servers and report progress while removing old messages."""
    guild = interaction.guild
    member = interaction.user
    allowed_role_ids = {
        1560399751533428827,  # Co Owner
        1560399766527934535,  # Director
        1560399769359229029,  # Staff Manager
    }
    member_role_ids = {role.id for role in getattr(member, "roles", ())}
    is_server_owner = guild is not None and guild.owner_id == member.id
    is_admin = bool(getattr(getattr(member, "guild_permissions", None), "administrator", False))

    if interaction.guild_id != MAIN_SERVER:
        await interaction.response.send_message(
            "This command can only be used in the new main server.",
            ephemeral=True,
        )
        return
    if not (is_server_owner or is_admin or (member_role_ids & allowed_role_ids)):
        await interaction.response.send_message(
            "You do not have permission to clean message history across the tag servers.",
            ephemeral=True,
        )
        return

    # Acknowledge immediately instead of leaving Discord's thinking indicator up
    # for the full history scan.
    await interaction.response.send_message(
        "Starting the historical message scan. This message will update with progress.",
        ephemeral=True,
    )

    async def update_status(content: str) -> None:
        try:
            await interaction.edit_original_response(content=content)
        except (discord.NotFound, discord.HTTPException) as error:
            print(
                "Tag-message cleanup status update failed: "
                f"{type(error).__name__}: {error}"
            )

    async def report_progress(stats: dict[str, int]) -> None:
        current = ""
        if stats.get("guild_id") and stats.get("channel_id"):
            current = (
                f"\nCurrently scanning server `{stats['guild_id']}`, "
                f"channel `{stats['channel_id']}`."
            )
        await update_status(
            "Tag-server message cleanup is running.\n"
            f"Deleted **{stats['deleted']}** message(s); scanned "
            f"**{stats['messages_scanned']}** message(s) across "
            f"**{stats['scanned']}** channel(s)."
            f"{current}"
        )

    try:
        result = await cleanup_existing_tag_bot_messages(
            progress_callback=report_progress
        )
        await update_status(
            "✅ Tag-server message cleanup finished.\n"
            f"Deleted **{result['deleted']}** message(s) from bot "
            "`1079456745971261591`.\n"
            f"Scanned **{result['messages_scanned']}** message(s) across "
            f"**{result['scanned']}** channel(s); skipped **{result['skipped']}**; "
            f"errors: **{result['errors']}**; unavailable servers: "
            f"**{result['unavailable_guilds']}**."
        )
    except Exception as error:
        print(
            "Tag-message history cleanup command failed: "
            f"{type(error).__name__}: {error}"
        )
        await update_status(
            "❌ The message-history scan stopped unexpectedly. "
            "The error was logged on Railway; new messages are still removed automatically."
        )


@tree.command(
    name="ping",
    description="Show the bot's current Discord latency.",
)
async def ping_command(interaction: discord.Interaction):
    """Show the bot's current WebSocket latency in milliseconds."""
    latency_ms = round(bot.latency * 1000, 2)
    await interaction.response.send_message(
        f"🏓 Pong! **{latency_ms} ms**"
    )


@textify_group.command(
    name="blacklist",
    description="Block a member from both UWUIFY and HOODIFY.",
)
@app_commands.describe(member="The member to block from UWUIFY and HOODIFY")
@app_commands.check(blacklist_command_check)
async def textify_blacklist_command(interaction: discord.Interaction, member: discord.Member):
    await interaction.response.defer(ephemeral=False)

    uwu_user_blacklist.add(member.id)
    hood_user_blacklist.add(member.id)

    github_synced = await save_user_blacklist(TEXTIFY_BLACKLIST_FILE, textify_blacklist)

    removed = (
        await disable_uwu_for_user(member.id)
        + await disable_hood_for_user(member.id)
    )

    response = (
        f"✅ {member.mention} is now blacklisted from both UWUIFY and HOODIFY."
        + (f" Removed them from **{removed}** active mode(s)." if removed else "")
    )
    if not github_synced:
        response += (
            "\n⚠️ GitHub sync FAILED."
            f"\n`{github_blacklist_sync_error}`"
        )

    await interaction.followup.send(response, ephemeral=False)


@textify_group.command(
    name="unblacklist",
    description="Allow a member to use both UWUIFY and HOODIFY again.",
)
@app_commands.describe(member="The member to remove from the Textify blacklist")
@app_commands.check(blacklist_command_check)
async def textify_unblacklist_command(interaction: discord.Interaction, member: discord.Member):
    await interaction.response.defer(ephemeral=False)

    if member.id not in uwu_user_blacklist and member.id not in hood_user_blacklist:
        await interaction.followup.send(
            f"ℹ️ {member.mention} is not currently blacklisted from UWUIFY or HOODIFY.",
            ephemeral=False,
        )
        return

    uwu_user_blacklist.discard(member.id)
    hood_user_blacklist.discard(member.id)

    github_synced = await save_user_blacklist(TEXTIFY_BLACKLIST_FILE, textify_blacklist)

    response = f"✅ {member.mention} can use UWUIFY and HOODIFY again."
    if not github_synced:
        response += (
            "\n⚠️ GitHub sync FAILED."
            f"\n`{github_blacklist_sync_error}`"
        )

    await interaction.followup.send(response, ephemeral=False)


@textify_group.command(
    name="status",
    description="Check the combined UWUIFY and HOODIFY blacklist.",
)
@app_commands.describe(member="The member to check")
@app_commands.check(blacklist_command_check)
async def textify_status_command(interaction: discord.Interaction, member: discord.Member):
    uwu_blacklisted = member.id in uwu_user_blacklist
    hood_blacklisted = member.id in hood_user_blacklist

    if uwu_blacklisted and hood_blacklisted:
        status = "blacklisted from both UWUIFY and HOODIFY"
    elif uwu_blacklisted:
        status = "blacklisted from UWUIFY"
    elif hood_blacklisted:
        status = "blacklisted from HOODIFY"
    else:
        status = "not blacklisted from UWUIFY or HOODIFY"

    await interaction.response.send_message(
        f"{member.mention} is **{status}**.",
        ephemeral=False,
    )


@uwu_group.command(
    name="blacklist",
    description="Block a member from being UWUified.",
)
@app_commands.describe(member="The member to block from UWUIFY")
@app_commands.check(blacklist_command_check)
async def uwu_blacklist_command(
    interaction: discord.Interaction,
    member: discord.Member,
):
    await interaction.response.defer(ephemeral=False)

    uwu_user_blacklist.add(member.id)
    github_synced = await save_user_blacklist(
        TEXTIFY_BLACKLIST_FILE,
        uwu_user_blacklist,
    )
    removed = await disable_uwu_for_user(member.id)

    response = (
        f"✅ {member.mention} is now blacklisted from UWUIFY."
        + (f" Removed them from **{removed}** active channel(s)." if removed else "")
    )
    if not github_synced:
        response += (
            "\n⚠️ GitHub sync FAILED."
            f"\n`{github_blacklist_sync_error}`"
        )

    await interaction.followup.send(
        response,
        ephemeral=False,
    )


@uwu_group.command(
    name="unblacklist",
    description="Allow a member to be UWUified again.",
)
@app_commands.describe(member="The member to remove from the UWUIFY blacklist")
@app_commands.check(blacklist_command_check)
async def uwu_unblacklist_command(
    interaction: discord.Interaction,
    member: discord.Member,
):
    if member.id not in uwu_user_blacklist:
        await interaction.response.send_message(
            f"ℹ️ {member.mention} is not currently blacklisted from UWUIFY.",
            ephemeral=False,
        )
        return

    await interaction.response.defer(ephemeral=False)

    uwu_user_blacklist.remove(member.id)
    github_synced = await save_user_blacklist(
        TEXTIFY_BLACKLIST_FILE,
        uwu_user_blacklist,
    )

    response = f"✅ {member.mention} can use UWUIFY again."
    if not github_synced:
        response += (
            "\n⚠️ GitHub sync FAILED."
            f"\n`{github_blacklist_sync_error}`"
        )

    await interaction.followup.send(
        response,
        ephemeral=False,
    )


@hood_group.command(
    name="blacklist",
    description="Block a member from being HOODIFIED.",
)
@app_commands.describe(member="The member to block from HOODIFY")
@app_commands.check(blacklist_command_check)
async def hood_blacklist_command(
    interaction: discord.Interaction,
    member: discord.Member,
):
    await interaction.response.defer(ephemeral=False)

    hood_user_blacklist.add(member.id)
    github_synced = await save_user_blacklist(
        TEXTIFY_BLACKLIST_FILE,
        hood_user_blacklist,
    )
    removed = await disable_hood_for_user(member.id)

    response = (
        f"✅ {member.mention} is now blacklisted from HOODIFY."
        + (f" Removed them from **{removed}** active channel(s)." if removed else "")
    )
    if not github_synced:
        response += (
            "\n⚠️ GitHub sync FAILED."
            f"\n`{github_blacklist_sync_error}`"
        )

    await interaction.followup.send(
        response,
        ephemeral=False,
    )


@hood_group.command(
    name="unblacklist",
    description="Allow a member to be HOODIFIED again.",
)
@app_commands.describe(member="The member to remove from the HOODIFY blacklist")
@app_commands.check(blacklist_command_check)
async def hood_unblacklist_command(
    interaction: discord.Interaction,
    member: discord.Member,
):
    if member.id not in hood_user_blacklist:
        await interaction.response.send_message(
            f"ℹ️ {member.mention} is not currently blacklisted from HOODIFY.",
            ephemeral=False,
        )
        return

    await interaction.response.defer(ephemeral=False)

    hood_user_blacklist.remove(member.id)
    github_synced = await save_user_blacklist(
        TEXTIFY_BLACKLIST_FILE,
        hood_user_blacklist,
    )

    response = f"✅ {member.mention} can use HOODIFY again."
    if not github_synced:
        response += (
            "\n⚠️ GitHub sync FAILED."
            f"\n`{github_blacklist_sync_error}`"
        )

    await interaction.followup.send(
        response,
        ephemeral=False,
    )


@blacklist_group.command(
    name="add",
    description="Blacklist a member from receiving the second main-server role.",
)
@app_commands.describe(member="The member to blacklist from the second role")
@app_commands.check(blacklist_command_check)
async def blacklist_command(
    interaction: discord.Interaction,
    member: discord.Member,
):
    """Add a member to the second-role blacklist."""
    await interaction.response.defer(ephemeral=False)
    second_role_blacklist.add(member.id)
    github_synced = await save_user_blacklist(BLACKLIST_FILE, second_role_blacklist)

    # If they already have the second role, remove it so the blacklist
    # takes effect immediately instead of waiting for the next assignment.
    main_guild = interaction.guild
    removed_role = False

    if main_guild is not None and TAG_ROLE_ID_2:
        second_role = main_guild.get_role(TAG_ROLE_ID_2)

        if second_role is not None and second_role in member.roles:
            bot_member = main_guild.me

            if (
                bot_member is not None
                and main_guild.owner_id != member.id
                and member.top_role < bot_member.top_role
                and bot_member.guild_permissions.manage_roles
                and not second_role.managed
                and not second_role.is_default()
                and bot_member.top_role > second_role
            ):
                try:
                    await member.remove_roles(
                        second_role,
                        reason="Member added to second-role blacklist",
                    )
                    removed_role = True
                except discord.HTTPException as e:
                    pass

    role_text = " The second role was also removed." if removed_role else ""

    response = f"✅ {member.mention} has been added to the second-role blacklist.{role_text}"
    if not github_synced:
        response += "\n⚠️ GitHub sync FAILED."
        response += f"\n{github_blacklist_sync_error}"

    await interaction.followup.send(
        response,
        ephemeral=False,
    )

    await send_role_webhook(
        title="🚫 Second Role Blacklisted",
        description=f"{member.mention} was added to the second-role blacklist.",
        color=discord.Color.red(),
        fields=[
            ("User", f"{member} (`{member.id}`)", True),
            ("Added By", f"{interaction.user} (`{interaction.user.id}`)", True),
            ("Second Role", f"`{TAG_ROLE_ID_2}`", True),
            ("Role Removed", "Yes" if removed_role else "No", True),
        ],
    )


@blacklist_group.command(
    name="remove",
    description="Remove a member from the second main-server role blacklist.",
)
@app_commands.describe(member="The member to remove from the blacklist")
@app_commands.check(blacklist_command_check)
async def unblacklist_command(
    interaction: discord.Interaction,
    member: discord.Member,
):
    """Remove a member from the second-role blacklist."""
    await interaction.response.defer(ephemeral=False)
    if member.id not in second_role_blacklist:
        await interaction.followup.send(
            f"ℹ️ {member.mention} is not currently on the second-role blacklist.",
            ephemeral=False,
        )
        return

    second_role_blacklist.remove(member.id)
    github_synced = await save_user_blacklist(BLACKLIST_FILE, second_role_blacklist)

    response = f"✅ {member.mention} has been removed from the second-role blacklist."
    if not github_synced:
        response += "\n⚠️ GitHub sync FAILED."
        response += f"\n{github_blacklist_sync_error}"

    await interaction.followup.send(
        response,
        ephemeral=False,
    )

    await send_role_webhook(
        title="✅ Second Role Blacklist Removed",
        description=f"{member.mention} was removed from the second-role blacklist.",
        color=discord.Color.green(),
        fields=[
            ("User", f"{member} (`{member.id}`)", True),
            ("Removed By", f"{interaction.user} (`{interaction.user.id}`)", True),
            ("Second Role", f"`{TAG_ROLE_ID_2}`", True),
        ],
    )


@blacklist_group.command(
    name="status",
    description="Check whether a member is blacklisted from the second role.",
)
@app_commands.describe(member="The member to check")
@app_commands.check(blacklist_command_check)
async def blacklist_status_command(
    interaction: discord.Interaction,
    member: discord.Member,
):
    """Check a member's second-role blacklist status."""
    blacklisted = member.id in second_role_blacklist

    await interaction.response.send_message(
        f"{member.mention} is **{'blacklisted' if blacklisted else 'not blacklisted'}** "
        "for the second main-server role.",
        ephemeral=False,
    )



# Register grouped slash-command roots.
uwuify_group.add_command(uwuify_hoodify_group)
tree.add_command(textify_group)
tree.add_command(blacklist_group)

@tree.error
async def on_app_command_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError,
):
    if isinstance(error, app_commands.CheckFailure):
        message = str(error) or "You are not allowed to use this command."

        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=False)
        else:
            await interaction.response.send_message(message, ephemeral=False)
        return


    original_error = getattr(error, "original", error)
    print(
        f"Slash command failed: {type(original_error).__name__}: "
        f"{original_error}"
    )

    if interaction.response.is_done():
        await interaction.followup.send(
            "An unexpected error occurred while running the command. "
            f"Error: {original_error}",
            ephemeral=False,
        )
    else:
        await interaction.response.send_message(
            "An unexpected error occurred while running the command. "
            f"Error: {original_error}",
            ephemeral=False,
        )


# =========================
# AUTOMATIC ROLE REMOVAL HELPER
# =========================

async def remove_auto_role_if_needed(member: discord.Member, reason: str) -> bool:
    """Remove the configured role whenever a member has any trigger role."""
    if not AUTO_REMOVE_TRIGGER_ROLE_IDS or not AUTO_REMOVE_ROLE_ID:
        return False

    if member.bot or member.guild.id != MAIN_SERVER:
        return False

    role_ids = {role.id for role in member.roles}

    # Any staff hierarchy role OR the explicit trigger role qualifies.
    if not role_ids.intersection(AUTO_REMOVE_TRIGGER_ROLE_IDS):
        return False

    role_to_remove = member.guild.get_role(AUTO_REMOVE_ROLE_ID)
    if role_to_remove is None or role_to_remove not in member.roles:
        return False

    if member.guild.owner_id == member.id:
        return False

    bot_member = member.guild.me
    if bot_member is None or not bot_member.guild_permissions.manage_roles:
        return False

    # The bot only needs its highest role to be above the role being removed.
    # The member's own highest role does not block removing this specific role.
    if role_to_remove.is_default() or role_to_remove.managed:
        return False

    if bot_member.top_role <= role_to_remove:
        return False

    try:
        await member.remove_roles(
            role_to_remove,
            reason=reason,
        )
        return True
    except (discord.Forbidden, discord.HTTPException):
        return False
    except Exception:
        return False


# =========================
# MEMBER UPDATE EVENT
# =========================

@bot.event
async def on_guild_role_update(before: discord.Role, after: discord.Role):
    """Mirror presentation changes for explicitly mapped source roles."""
    target_role_id = TAG_ROLE_APPEARANCE_MAPPINGS.get(after.guild.id, {}).get(after.id)
    if not target_role_id:
        return

    main_guild = bot.get_guild(MAIN_SERVER)
    if main_guild is None:
        return

    target_role = main_guild.get_role(target_role_id)
    bot_member = main_guild.me
    if bot_member is None or target_role is None:
        return
    if (
        target_role.is_default()
        or target_role.managed
        or bot_member.top_role <= target_role
        or not bot_member.guild_permissions.manage_roles
    ):
        print(
            f"Role appearance sync skipped: bot cannot edit destination role "
            f"{target_role_id} in main server."
        )
        return

    edit_kwargs = {
        "name": after.name,
        "colour": after.colour,
        "hoist": after.hoist,
        "mentionable": after.mentionable,
    }

    # Discord permits either a custom image icon or a Unicode emoji.
    source_icon = after.display_icon
    try:
        if isinstance(source_icon, discord.Asset):
            edit_kwargs["display_icon"] = await source_icon.read()
            edit_kwargs["unicode_emoji"] = None
        elif isinstance(source_icon, str):
            edit_kwargs["display_icon"] = None
            edit_kwargs["unicode_emoji"] = source_icon
        else:
            edit_kwargs["display_icon"] = None
            edit_kwargs["unicode_emoji"] = None

        await target_role.edit(
            **edit_kwargs,
            reason=f"Mirrored appearance update from source role {after.id}",
        )
        print(
            f"Mirrored source role appearance {after.id} -> "
            f"main role {target_role_id}."
        )
    except (discord.Forbidden, discord.HTTPException, TypeError, ValueError) as error:
        print(
            f"Role appearance sync failed for {after.id} -> {target_role_id}: "
            f"{type(error).__name__}: {error}"
        )


@bot.event
async def on_member_update(before: discord.Member, after: discord.Member):
    """Handle staff-role enforcement and source-server tag-role changes."""
    if after.guild.id == BAN_APPEAL_GUILD_ID:
        if after.bot:
            return

        # If any mapped staff role is manually added or removed in the appeal
        # server, immediately reconcile all eight roles against the main server.
        # This removes unauthorized mapped staff roles and restores any roles
        # the member is legitimately entitled to hold.
        appeal_staff_role_ids = set(BAN_APPEAL_STAFF_ROLE_MAPPING.values())
        before_appeal_staff_ids = {
            role.id for role in before.roles
        } & appeal_staff_role_ids
        after_appeal_staff_ids = {
            role.id for role in after.roles
        } & appeal_staff_role_ids

        if before_appeal_staff_ids != after_appeal_staff_ids:
            await sync_ban_appeal_staff_roles(after)
        return

    if after.guild.id == MAIN_SERVER:
        # Enforce the automatic-removal rule for qualifying trigger/staff roles.
        if AUTO_REMOVE_TRIGGER_ROLE_IDS and AUTO_REMOVE_ROLE_ID:
            await remove_auto_role_if_needed(
                after,
                reason="Member has a configured automatic-removal trigger or staff role",
            )

        # A change to any mapped staff role triggers a full eight-role
        # reconciliation for this member in the ban appeal server.
        before_staff_ids = {role.id for role in before.roles} & STAFF_ROLE_IDS
        after_staff_ids = {role.id for role in after.roles} & STAFF_ROLE_IDS
        if before_staff_ids != after_staff_ids:
            appeal_guild = bot.get_guild(BAN_APPEAL_GUILD_ID)
            if appeal_guild is None:
                print(
                    f"Ban appeal staff sync skipped for {after.id}: "
                    f"ban appeal server {BAN_APPEAL_GUILD_ID} is unavailable."
                )
                return

            appeal_member = appeal_guild.get_member(after.id)
            if appeal_member is None:
                try:
                    appeal_member = await appeal_guild.fetch_member(after.id)
                except discord.NotFound:
                    appeal_member = None
                except (discord.Forbidden, discord.HTTPException) as error:
                    print(
                        f"Ban appeal staff sync could not fetch destination member "
                        f"{after.id}: {type(error).__name__}: {error}"
                    )
                    return

            if appeal_member is not None:
                await sync_ban_appeal_staff_roles(appeal_member)
        return

    if after.guild.id == LEGACY_ROLE_SYNC_SOURCE_GUILD and before.roles != after.roles:
        await sync_legacy_role_member(after)

    source_pairs = dict(zip(tag_servers, tag_server_role_ids))
    relevant_role_ids = set()
    if after.guild.id in source_pairs:
        relevant_role_ids.add(source_pairs[after.guild.id])
    if after.guild.id in tag_server_role_ids_2:
        relevant_role_ids.add(tag_server_role_ids_2[after.guild.id])

    if relevant_role_ids:
        before_ids = {role.id for role in before.roles}
        after_ids = {role.id for role in after.roles}
        if any((role_id in before_ids) != (role_id in after_ids) for role_id in relevant_role_ids):
            await sync_tag_roles_for_source_member(after)


async def enforce_sidekick_join(member: discord.Member) -> None:
    """Kick human members who join the configured Sidekick server."""
    if not SIDEKICK_ENABLED or member.bot:
        return

    guild = member.guild
    if guild.id != SIDEKICK_GUILD_ID:
        return

    bot_member = guild.me
    if bot_member is None and bot.user is not None:
        try:
            bot_member = await guild.fetch_member(bot.user.id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return

    if (
        bot_member is None
        or not bot_member.guild_permissions.kick_members
        or member.id == guild.owner_id
        or member.top_role >= bot_member.top_role
    ):
        return

    # Send the invite before removing the member so Discord can still deliver the DM.
    try:
        await member.send(
            "Please join the main community here: "
            f"{SIDEKICK_INVITE}"
        )
    except (discord.Forbidden, discord.HTTPException):
        pass

    try:
        await guild.kick(
            member,
            reason="Automatic Sidekick server join restriction",
        )
    except (discord.Forbidden, discord.HTTPException):
        return


async def sync_ban_appeal_staff_roles(destination_member: discord.Member) -> None:
    """Check all eight main-server staff roles whenever someone joins ban appeals."""
    if destination_member.guild.id != BAN_APPEAL_GUILD_ID or destination_member.bot:
        return

    source_guild = bot.get_guild(MAIN_SERVER)
    if source_guild is None:
        print(
            f"Ban appeal staff sync skipped for {destination_member.id}: "
            f"main server {MAIN_SERVER} is unavailable."
        )
        return

    source_member = source_guild.get_member(destination_member.id)
    if source_member is None:
        try:
            source_member = await source_guild.fetch_member(destination_member.id)
        except discord.NotFound:
            # A confirmed absence from the main server means all mapped appeal staff
            # roles must be removed below. API/permission errors remain non-destructive.
            source_member = None
        except (discord.Forbidden, discord.HTTPException) as error:
            print(
                f"Ban appeal staff sync could not fetch main-server member "
                f"{destination_member.id}: {type(error).__name__}: {error}"
            )
            return

    appeal_guild = destination_member.guild
    bot_member = appeal_guild.me
    if bot_member is None and bot.user is not None:
        try:
            bot_member = await appeal_guild.fetch_member(bot.user.id)
        except discord.DiscordException:
            bot_member = None

    if bot_member is None or not bot_member.guild_permissions.manage_roles:
        print(
            f"Ban appeal staff sync blocked for {destination_member.id}: "
            "bot is missing Manage Roles in the ban appeal server."
        )
        return

    source_role_ids = {role.id for role in source_member.roles} if source_member else set()
    roles_to_add = []
    roles_to_remove = []
    missing_roles = []
    too_high_roles = []

    # Reconcile every configured mapping on every join in both directions.
    # Only these eight mapped appeal roles are ever changed by this sync.
    for source_role_id, appeal_role_id in BAN_APPEAL_STAFF_ROLE_MAPPING.items():
        appeal_role = appeal_guild.get_role(appeal_role_id)
        if appeal_role is None or appeal_role.is_default() or appeal_role.managed:
            missing_roles.append(appeal_role_id)
            continue
        if bot_member.top_role <= appeal_role:
            too_high_roles.append(appeal_role_id)
            continue

        has_source_role = source_role_id in source_role_ids
        has_appeal_role = appeal_role in destination_member.roles
        if has_source_role and not has_appeal_role:
            roles_to_add.append(appeal_role)
        elif not has_source_role and has_appeal_role:
            roles_to_remove.append(appeal_role)

    try:
        if roles_to_add:
            await destination_member.add_roles(
                *roles_to_add,
                reason="Staff role sync from the main server on ban appeal server join",
            )
        if roles_to_remove:
            await destination_member.remove_roles(
                *roles_to_remove,
                reason="Staff role sync: corresponding main-server staff role is absent",
            )
    except (discord.Forbidden, discord.HTTPException) as error:
        print(
            f"Ban appeal staff sync failed for {destination_member.id}: "
            f"{type(error).__name__}: {error}"
        )
        return

    print(
        f"Ban appeal staff sync checked {len(BAN_APPEAL_STAFF_ROLE_MAPPING)} mappings "
        f"for {destination_member.id}: source_staff_roles="
        f"{sum(role_id in source_role_ids for role_id in BAN_APPEAL_STAFF_ROLE_MAPPING)}, "
        f"roles_added={len(roles_to_add)}, roles_removed={len(roles_to_remove)}, "
        f"main_member_present={source_member is not None}, "
        f"missing_destination_roles={missing_roles}, roles_above_bot={too_high_roles}."
    )


@bot.event
async def on_member_join(member: discord.Member):
    if member.guild.id == BAN_APPEAL_GUILD_ID:
        await sync_ban_appeal_staff_roles(member)
        return

    if member.guild.id == SIDEKICK_GUILD_ID:
        await enforce_sidekick_join(member)
        return

    """Reconcile a joining member against each independently configured role source."""
    if member.guild.id == LEGACY_ROLE_SYNC_SOURCE_GUILD:
        # Preserve the existing legacy-source sync behavior.
        await sync_legacy_role_member(member)
        return

    if member.guild.id in tag_server_role_ids_2:
        # The member may join this source server already holding its mapped role.
        # Role-update events will not fire for roles they already had at join time.
        await sync_tag_roles_for_source_member(member)
        return

    if member.guild.id == MAIN_SERVER:
        # Keep legacy role restoration independent: a member need not belong to
        # the legacy source server to qualify for the separate second-tag role.
        legacy_source_guild = bot.get_guild(LEGACY_ROLE_SYNC_SOURCE_GUILD)
        if legacy_source_guild is not None:
            legacy_source_member = legacy_source_guild.get_member(member.id)
            if legacy_source_member is None:
                try:
                    legacy_source_member = await legacy_source_guild.fetch_member(member.id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    legacy_source_member = None

            if legacy_source_member is not None:
                await sync_legacy_role_member(
                    legacy_source_member,
                    destination_member=member,
                )

        # A member can rejoin the main server while retaining a role in the
        # independent second source server. Restore that role immediately too.
        for source_server_id, source_role_id in tag_server_role_ids_2.items():
            if not source_role_id:
                continue
            source_guild = bot.get_guild(source_server_id)
            if source_guild is None:
                continue

            source_member = source_guild.get_member(member.id)
            if source_member is None:
                try:
                    source_member = await source_guild.fetch_member(member.id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    source_member = None

            if source_member is not None:
                await sync_tag_roles_for_source_member(source_member)


# There is intentionally no source-member leave handler for the legacy role sync.
# Roles already copied to MAIN_SERVER are retained if someone leaves the old server.


# =========================
# MEMBER CACHE HELPER
# =========================

async def ensure_guild_members_loaded(guild: discord.Guild) -> bool:
    """Make sure the guild member cache is populated before role checks."""
    try:
        if not guild.chunked:
            await guild.chunk(cache=True)
        return True
    except discord.HTTPException:
        return False
    except Exception:
        return False


# Source-server role/member refresh cache.
# key = guild ID, value = {"expires": monotonic_time, "members": list[discord.Member]}
tag_source_member_cache: dict[int, dict] = {}


async def get_source_members_for_role_check(
    guild: discord.Guild,
) -> list[discord.Member] | None:
    """Return a current-enough member list without hammering Discord's API."""
    now = time.monotonic()
    cached = tag_source_member_cache.get(guild.id)

    if cached is not None and float(cached.get("expires", 0)) > now:
        return list(cached.get("members", []))

    # With the Members intent enabled, use the complete gateway cache when
    # discord.py reports that the guild has finished chunking.
    cached_members = [
        member for member in guild.members
        if not member.bot
    ]
    if guild.chunked:
        tag_source_member_cache[guild.id] = {
            "expires": now + TAG_SOURCE_REFRESH_SECONDS,
            "members": cached_members,
        }
        return cached_members

    # A partial cache must not be treated as the complete member list: doing
    # so can make the kick system incorrectly think somebody is absent from
    # the main server. Ask Discord for the remaining chunks first.
    try:
        await ensure_guild_members_loaded(guild)
    except Exception:
        pass

    cached_members = [
        member for member in guild.members
        if not member.bot
    ]
    if guild.chunked:
        tag_source_member_cache[guild.id] = {
            "expires": now + TAG_SOURCE_REFRESH_SECONDS,
            "members": cached_members,
        }
        return cached_members

    # Last resort for a cold cache: use Discord's REST member endpoint.
    try:
        members = [
            member
            async for member in guild.fetch_members(limit=None)
            if not member.bot
        ]
        tag_source_member_cache[guild.id] = {
            "expires": now + TAG_SOURCE_REFRESH_SECONDS,
            "members": members,
        }
        return members
    except (discord.Forbidden, discord.HTTPException):
        return None
    except Exception:
        return None


async def get_source_role_for_check(
    guild: discord.Guild,
    role_id: int,
) -> discord.Role | None:
    """Get a source role from cache, falling back to Discord when necessary."""
    role = guild.get_role(role_id)
    if role is not None:
        return role

    try:
        roles = await guild.fetch_roles()
        return next((candidate for candidate in roles if candidate.id == role_id), None)
    except (discord.Forbidden, discord.HTTPException):
        return None
    except Exception:
        return None


# =========================
# LEGACY MAIN SERVER: ALL-ROLE SYNC
# =========================

legacy_role_mapping_cache: dict = {"expires": 0.0, "mapping": {}}
legacy_role_sync_last_full_scan = 0.0
# Guard the full reconciliation so it runs only once per bot process.
legacy_role_sync_initial_scan_started = False


def _legacy_role_name_normalized(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _build_legacy_role_mapping(
    source_guild: discord.Guild,
    destination: discord.Guild,
    bot_member: discord.Member,
) -> dict[int, discord.Role]:
    """Map all unambiguous, safe roles to existing destination roles by name."""
    source_roles = [
        role for role in source_guild.roles
        if not role.is_default()
        and not role.managed
        and role.id not in LEGACY_ROLE_SYNC_SKIP_SOURCE_ROLE_IDS
    ]
    destination_roles = [
        role for role in destination.roles
        if not role.is_default()
        and not role.managed
        and role.id not in LEGACY_ROLE_SYNC_TARGET_EXCLUSIONS
        and is_legacy_role_sync_target(role)
        and bot_member.top_role > role
    ]

    source_exact, destination_exact = defaultdict(list), defaultdict(list)
    source_normalized, destination_normalized = defaultdict(list), defaultdict(list)
    for role in source_roles:
        source_exact[role.name.casefold().strip()].append(role)
        normalized = _legacy_role_name_normalized(role.name)
        if normalized:
            source_normalized[normalized].append(role)
    for role in destination_roles:
        destination_exact[role.name.casefold().strip()].append(role)
        normalized = _legacy_role_name_normalized(role.name)
        if normalized:
            destination_normalized[normalized].append(role)

    mapping = {}
    for source_role in source_roles:
        name = source_role.name.casefold().strip()
        if len(source_exact[name]) != 1:
            continue
        exact_targets = destination_exact.get(name, [])
        if len(exact_targets) == 1:
            mapping[source_role.id] = exact_targets[0]
            continue
        if exact_targets:
            continue
        normalized = _legacy_role_name_normalized(source_role.name)
        if (
            normalized
            and len(source_normalized.get(normalized, [])) == 1
            and len(destination_normalized.get(normalized, [])) == 1
        ):
            mapping[source_role.id] = destination_normalized[normalized][0]
    return mapping


def _get_legacy_role_mapping(
    source_guild: discord.Guild,
    destination: discord.Guild,
    bot_member: discord.Member,
) -> dict[int, discord.Role]:
    now = time.monotonic()
    cached = legacy_role_mapping_cache
    if (
        cached.get("expires", 0) > now
        and cached.get("source_guild_id") == source_guild.id
        and cached.get("destination_guild_id") == destination.id
    ):
        return cached["mapping"]

    mapping = _build_legacy_role_mapping(source_guild, destination, bot_member)
    legacy_role_mapping_cache.clear()
    legacy_role_mapping_cache.update({
        "expires": now + LEGACY_ROLE_SYNC_REFRESH_SECONDS,
        "source_guild_id": source_guild.id,
        "destination_guild_id": destination.id,
        "mapping": mapping,
    })
    return mapping


async def sync_legacy_role_member(
    source_member: discord.Member,
    *,
    destination_member: discord.Member | None = None,
    role_mapping: dict[int, discord.Role] | None = None,
    allow_fetch: bool = True,
) -> tuple[int, int, bool]:
    """Mirror safe role membership only; return (added, removed, API-success)."""
    if source_member.guild.id != LEGACY_ROLE_SYNC_SOURCE_GUILD or source_member.bot:
        return 0, 0, False

    source_guild = bot.get_guild(LEGACY_ROLE_SYNC_SOURCE_GUILD)
    destination = bot.get_guild(MAIN_SERVER)
    if source_guild is None or destination is None:
        return 0, 0, False

    bot_member = destination.me
    if bot_member is None or not bot_member.guild_permissions.manage_roles:
        return 0, 0, False

    if destination_member is None:
        destination_member = destination.get_member(source_member.id)
    if destination_member is None and allow_fetch:
        try:
            destination_member = await destination.fetch_member(source_member.id)
        except discord.NotFound:
            return 0, 0, False
        except (discord.Forbidden, discord.HTTPException) as error:
            print(
                f"Legacy role sync could not fetch destination member {source_member.id}: "
                f"{type(error).__name__}: {error}"
            )
            return 0, 0, False
    if (
        destination_member is None
        or destination_member.bot
        or destination_member.id == destination.owner_id
    ):
        return 0, 0, False

    if role_mapping is None:
        role_mapping = _get_legacy_role_mapping(source_guild, destination, bot_member)

    source_role_ids = {role.id for role in source_member.roles}
    current_role_map = {
        role.id: role for role in destination_member.roles
        if not role.is_default()
    }
    desired_role_map = dict(current_role_map)
    for source_role_id, destination_role in role_mapping.items():
        if source_role_id in source_role_ids:
            desired_role_map[destination_role.id] = destination_role
        else:
            desired_role_map.pop(destination_role.id, None)

    roles_added = set(desired_role_map) - set(current_role_map)
    roles_removed = set(current_role_map) - set(desired_role_map)
    if not roles_added and not roles_removed:
        return 0, 0, True

    try:
        # One member-role PATCH per changed member; preserve unrelated existing roles.
        await destination_member.edit(
            roles=list(desired_role_map.values()),
            reason="Legacy main server role membership sync",
        )
        return len(roles_added), len(roles_removed), True
    except (discord.Forbidden, discord.HTTPException) as error:
        print(
            f"Legacy role sync API failure for member {source_member.id} -> "
            f"{destination_member.id}: {type(error).__name__}: {error}"
        )
        return 0, 0, False


async def sync_legacy_roles_periodically(
    destination: discord.Guild,
    bot_member: discord.Member,
    *,
    force: bool = False,
) -> str:
    """Reconcile legacy role membership and report mapping/assignment diagnostics."""
    global legacy_role_sync_last_full_scan
    now = time.monotonic()
    if not force and now - legacy_role_sync_last_full_scan < LEGACY_ROLE_SYNC_REFRESH_SECONDS:
        return "Sync skipped: the previous reconciliation is still within its refresh interval."

    source_guild = bot.get_guild(LEGACY_ROLE_SYNC_SOURCE_GUILD)
    if source_guild is None:
        return f"Sync failed: source server {LEGACY_ROLE_SYNC_SOURCE_GUILD} is not available to the bot."
    if not bot_member.guild_permissions.manage_roles:
        return "Sync failed: the bot is missing Manage Roles permission in the destination server."

    source_members = await get_source_members_for_role_check(source_guild)
    if source_members is None:
        return (
            "Sync failed: the source member list could not be loaded. Check that the bot is in the "
            "old server and that the Server Members Intent is enabled in both code and the Discord Developer Portal."
        )

    role_mapping = _get_legacy_role_mapping(source_guild, destination, bot_member)
    eligible_source_roles = [
        role for role in source_guild.roles
        if not role.is_default()
        and not role.managed
        and role.id not in LEGACY_ROLE_SYNC_SKIP_SOURCE_ROLE_IDS
    ]
    eligible_destination_roles = [
        role for role in destination.roles
        if not role.is_default()
        and not role.managed
        and role.id not in LEGACY_ROLE_SYNC_TARGET_EXCLUSIONS
        and is_legacy_role_sync_target(role)
        and bot_member.top_role > role
    ]
    mapped_source_ids = set(role_mapping)
    unmapped_names = [
        role.name for role in eligible_source_roles
        if role.id not in mapped_source_ids
    ]
    legacy_role_sync_last_full_scan = now

    checked_destination_members = 0
    missing_destination_members = 0
    updated_members = 0
    roles_added = 0
    roles_removed = 0
    api_failures = 0

    for source_member in source_members:
        destination_member = destination.get_member(source_member.id)
        if destination_member is None:
            missing_destination_members += 1
            continue
        checked_destination_members += 1
        added, removed, success = await sync_legacy_role_member(
            source_member,
            destination_member=destination_member,
            role_mapping=role_mapping,
            allow_fetch=False,
        )
        roles_added += added
        roles_removed += removed
        if added or removed:
            updated_members += 1
        if not success:
            api_failures += 1

    # Keep scan output compact but useful enough to diagnose zero-change runs.
    report = (
        f"Legacy role sync scan: source={source_guild.name} ({source_guild.id}); "
        f"source_members={len(source_members)}; destination_members_checked={checked_destination_members}; "
        f"not_in_destination={missing_destination_members}; "
        f"source_roles={len(eligible_source_roles)}; destination_roles_eligible={len(eligible_destination_roles)}; "
        f"role_pairs_matched={len(role_mapping)}; members_updated={updated_members}; "
        f"roles_added={roles_added}; roles_removed={roles_removed}; api_failures={api_failures}."
    )
    if unmapped_names:
        shown = ", ".join(repr(name[:35]) for name in unmapped_names[:6])
        if len(unmapped_names) > 6:
            shown += f", plus {len(unmapped_names) - 6} more"
        report += f" Unmapped source roles ({len(unmapped_names)}): {shown}."
    print(report)
    return report


async def run_initial_legacy_role_sync_once() -> None:
    """Run the all-member legacy sync once at startup; later syncs are member-specific."""
    global legacy_role_sync_initial_scan_started

    destination = bot.get_guild(MAIN_SERVER)
    if destination is None:
        legacy_role_sync_initial_scan_started = False
        return

    bot_member = destination.me
    if bot_member is None and bot.user is not None:
        try:
            bot_member = await destination.fetch_member(bot.user.id)
        except discord.DiscordException:
            bot_member = None

    if bot_member is None:
        legacy_role_sync_initial_scan_started = False
        return

    try:
        report = await sync_legacy_roles_periodically(
            destination,
            bot_member,
            force=True,
        )
        if report.startswith("Sync failed:"):
            legacy_role_sync_initial_scan_started = False
            print(report)
    except Exception as error:
        legacy_role_sync_initial_scan_started = False
        print(
            "Initial legacy role sync failed: "
            f"{type(error).__name__}: {str(error)[:350]}"
        )


# ============================================================
# TAG-SERVER ROLE EVENT SYNC
# ============================================================

async def sync_tag_roles_for_source_member(source_member: discord.Member) -> None:
    """Immediately reconcile main-server tag roles for a source-server member."""
    if source_member.bot:
        return

    main_guild = bot.get_guild(MAIN_SERVER)
    if main_guild is None:
        return

    bot_member = main_guild.me
    if bot_member is None:
        try:
            bot_member = await main_guild.fetch_member(bot.user.id)
        except (discord.NotFound, discord.HTTPException):
            bot_member = None

    if bot_member is None or not bot_member.guild_permissions.manage_roles:
        print("Role sync skipped: bot does not currently have Manage Roles.")
        return

    main_member = main_guild.get_member(source_member.id)
    if main_member is None:
        try:
            main_member = await main_guild.fetch_member(source_member.id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return

    if main_member.guild.owner_id == main_member.id:
        return

    source_role_ids = {role.id for role in source_member.roles}
    source_pairs = dict(zip(tag_servers, tag_server_role_ids))

    current_source_role_id = source_pairs.get(source_member.guild.id)
    if current_source_role_id:
        first_main_role = main_guild.get_role(TAG_ROLE_ID)
        if (
            first_main_role is not None
            and not first_main_role.managed
            and not first_main_role.is_default()
            and bot_member.top_role > first_main_role
        ):
            has_current_source_role = current_source_role_id in source_role_ids

            if has_current_source_role and first_main_role not in main_member.roles:
                try:
                    await main_member.add_roles(
                        first_main_role,
                        reason="Configured tag-server source role detected",
                    )
                    await send_role_webhook(
                        title="🏷️ Tag Role Added",
                        description=f"{main_member.mention} was given the main tag role.",
                        color=discord.Color.green(),
                        fields=[
                            ("User", f"{main_member} ({main_member.id})", True),
                            ("Role", f"{first_main_role.mention} ({first_main_role.id})", True),
                            ("Reason", "Configured tag-server source role detected.", False),
                        ],
                    )
                except (discord.Forbidden, discord.HTTPException) as error:
                    print(
                        "Immediate first tag-role assignment failed for "
                        f"{main_member} ({main_member.id}) -> role {first_main_role.id}: "
                        f"{type(error).__name__}: {error}"
                    )

            elif not has_current_source_role and first_main_role in main_member.roles:
                still_qualified = False
                for server_id, role_id in source_pairs.items():
                    if server_id == source_member.guild.id:
                        continue
                    other_guild = bot.get_guild(server_id)
                    if other_guild is None:
                        continue
                    other_member = other_guild.get_member(source_member.id)
                    if other_member is None:
                        try:
                            other_member = await other_guild.fetch_member(source_member.id)
                        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                            other_member = None

                    if (
                        other_member is not None
                        and role_id in {r.id for r in other_member.roles}
                    ):
                        still_qualified = True
                        break

                if not still_qualified:
                    try:
                        await main_member.remove_roles(
                            first_main_role,
                            reason="Configured source role was removed",
                        )
                        await send_role_webhook(
                            title="🏷️ Tag Role Removed",
                            description=f"{main_member.mention} lost the main tag role because the configured source role was removed.",
                            color=discord.Color.orange(),
                            fields=[
                                ("User", f"{main_member} ({main_member.id})", True),
                                ("Role", f"{first_main_role.mention} ({first_main_role.id})", True),
                                ("Reason", "Configured source role was removed.", False),
                            ],
                        )
                    except (discord.Forbidden, discord.HTTPException):
                        pass

    second_source_role_id = tag_server_role_ids_2.get(source_member.guild.id)
    if not second_source_role_id or not TAG_ROLE_ID_2:
        return

    second_main_role = main_guild.get_role(TAG_ROLE_ID_2)
    if (
        second_main_role is None
        or second_main_role.managed
        or second_main_role.is_default()
        or bot_member.top_role <= second_main_role
    ):
        return

    has_second_source_role = second_source_role_id in source_role_ids
    is_blacklisted = main_member.id in second_role_blacklist

    try:
        if is_blacklisted:
            if second_main_role in main_member.roles:
                await main_member.remove_roles(
                    second_main_role,
                    reason="Member is on the second-role blacklist",
                )
                await send_role_webhook(
                    title="🚫 Second Tag Role Removed",
                    description=f"{main_member.mention} lost the second main tag role because they are blacklisted.",
                    color=discord.Color.red(),
                    fields=[
                        ("User", f"{main_member} ({main_member.id})", True),
                        ("Role", f"{second_main_role.mention} ({second_main_role.id})", True),
                        ("Reason", "Member is on the second-role blacklist.", False),
                    ],
                )
            return

        if has_second_source_role and second_main_role not in main_member.roles:
            await main_member.add_roles(
                second_main_role,
                reason="Configured second tag-server source role detected",
            )
            await send_role_webhook(
                title="🏷️ Second Tag Role Added",
                description=f"{main_member.mention} was given the second main tag role.",
                color=discord.Color.green(),
                fields=[
                    ("User", f"{main_member} ({main_member.id})", True),
                    ("Role", f"{second_main_role.mention} ({second_main_role.id})", True),
                    ("Reason", "Configured second tag-server source role detected.", False),
                ],
            )
        elif not has_second_source_role and second_main_role in main_member.roles:
            await main_member.remove_roles(
                second_main_role,
                reason="Configured second tag-server source role was removed",
            )
            await send_role_webhook(
                title="🏷️ Second Tag Role Removed",
                description=f"{main_member.mention} lost the second main tag role because the configured source role was removed.",
                color=discord.Color.orange(),
                fields=[
                    ("User", f"{main_member} ({main_member.id})", True),
                    ("Role", f"{second_main_role.mention} ({second_main_role.id})", True),
                    ("Reason", "Configured second tag-server source role was removed.", False),
                ],
            )
    except (discord.Forbidden, discord.HTTPException) as error:
        print(
            "Immediate second tag-role sync failed for "
            f"{main_member} ({main_member.id}) -> role {second_main_role.id}: "
            f"{type(error).__name__}: {error}"
        )

# ============================================================
# HELPERS
# ============================================================

# =========================
# REVIEW DATABASE SYNC LOOP + MANUAL SAVE
# =========================

review_db_auto_sync_task: asyncio.Task | None = None
staff_strike_expiry_task: asyncio.Task | None = None


# =========================

# =========================
# FEATURE MODULES
# =========================
# Prevent a member from being active in UWUIFY and HOODIFY at the same time.
TEXTIFY_MODE_LOCK = asyncio.Lock()

import hoodify_feature
import safechat_feature
import uwuify_feature
import reviews as reviews_feature
import leaderboard as leaderboard_feature
import staff_strikes as staff_strikes_feature
import blackjack as blackjack_feature
import economy as economy_feature
import mines as mines_feature
import slots as slots_feature
import coinflip as coinflip_feature
import custom_role as custom_role_feature
import murder_mystery as murder_mystery_feature
import ai_chat_feature
from hoodify_feature import *
from safechat_feature import *
from uwuify_feature import *
from reviews import *
from reviews import (
    _ensure_review_db_schema,
    _ensure_shared_review_store,
    _review_db_has_reviews,
    _load_shared_review_store,
)
from leaderboard import *
from staff_strikes import *
from blackjack import *
from economy import shop_command, buy_command, inventory_command
from mines import *
from slots import *
from coinflip import *

# =========================
# SAFECHAT SLASH COMMANDS
# =========================

@tree.command(
    name="safechat",
    description="Toggle SafeChat for yourself in this channel.",
)
async def safechat_command(interaction: discord.Interaction):
    if interaction.user.id in safechat_ban:
        await interaction.response.send_message(
            "❌ You are banned from using SafeChat.",
            ephemeral=False,
        )
        return

    if not isinstance(interaction.channel, discord.TextChannel):
        await interaction.response.send_message(
            "❌ This command can only be used in a normal text channel.",
            ephemeral=False,
        )
        return

    bot_member = interaction.guild.me if interaction.guild is not None else None
    permissions = (
        interaction.channel.permissions_for(bot_member)
        if bot_member is not None
        else None
    )
    if permissions is None or not permissions.manage_messages or not permissions.manage_webhooks:
        await interaction.response.send_message(
            "❌ I need **Manage Messages** and **Manage Webhooks** permission in this channel.",
            ephemeral=False,
        )
        return

    active_targets = safechat_feature.safechat_targets.get(interaction.channel.id, set())
    if interaction.user.id in active_targets:
        try:
            removed = await safechat_feature.disable_safechat_for_user(interaction.user.id)
            await interaction.response.send_message(
                "🛑 SafeChat is now disabled for you in this channel."
                if removed
                else "ℹ️ SafeChat was not active for you in this channel.",
                ephemeral=False,
            )
        except Exception:
            await interaction.response.send_message(
                "❌ SafeChat could not be disabled.",
                ephemeral=False,
            )
        return

    await interaction.response.defer(ephemeral=False)
    try:
        await safechat_feature.set_safechat_target(interaction.channel, interaction.user)
        await interaction.followup.send(
            f"✅ SafeChat is now active for {interaction.user.mention} in this channel.",
            ephemeral=False,
        )
    except safechat_feature.SafeChatUserBlacklisted:
        await interaction.followup.send(
            "❌ You are blacklisted or banned from SafeChat.",
            ephemeral=False,
        )
    except UserBlacklistStorageUnavailable as error:
        await interaction.followup.send(
            f"❌ I could not verify the SafeChat blacklist: {error}",
            ephemeral=False,
        )
    except safechat_feature.SafeChatUwuConflict:
        await interaction.followup.send(
            "❌ You are already being UWUIFIED.",
            ephemeral=False,
        )
    except safechat_feature.SafeChatHoodConflict:
        await interaction.followup.send(
            "❌ You are already being HOODIFIED.",
            ephemeral=False,
        )
    except discord.Forbidden:
        await interaction.followup.send(
            "❌ I need **Manage Messages** and **Manage Webhooks** permission in this channel/server.",
            ephemeral=False,
        )
    except discord.HTTPException as error:
        await interaction.followup.send(
            f"❌ Discord rejected the SafeChat webhook request: {error}",
            ephemeral=False,
        )
    except Exception:
        await interaction.followup.send(
            "❌ SafeChat could not be enabled.",
            ephemeral=False,
        )


@tree.command(
    name="safechatban",
    description="Ban a member from using SafeChat.",
)
@app_commands.describe(member="The member to ban from SafeChat")
async def safechatban_command(interaction: discord.Interaction, member: discord.Member):
    if not safechat_ban_allowed(interaction.user):
        await interaction.response.send_message(
            "❌ You do not have permission to use this command.",
            ephemeral=False,
        )
        return

    await interaction.response.defer(ephemeral=False)
    safechat_ban.add(member.id)
    github_synced = await save_user_blacklist(SAFECHAT_BAN_FILE, safechat_ban)
    removed = await safechat_feature.disable_safechat_for_user(member.id)

    response = f"✅ {member.mention} is now banned from SafeChat."
    if removed:
        response += f" Removed them from **{removed}** active channel(s)."
    if not github_synced:
        response += f"\n⚠️ GitHub sync FAILED.\n`{github_blacklist_sync_error}`"

    await interaction.followup.send(response, ephemeral=False)


@tree.command(
    name="safechatunban",
    description="Unban a member from using SafeChat.",
)
@app_commands.describe(member="The member to unban from SafeChat")
async def safechatunban_command(interaction: discord.Interaction, member: discord.Member):
    if not safechat_ban_allowed(interaction.user):
        await interaction.response.send_message(
            "❌ You do not have permission to use this command.",
            ephemeral=False,
        )
        return

    await interaction.response.defer(ephemeral=False)
    if member.id not in safechat_ban:
        await interaction.followup.send(
            f"ℹ️ {member.mention} is not currently banned from SafeChat.",
            ephemeral=False,
        )
        return

    safechat_ban.remove(member.id)
    github_synced = await save_user_blacklist(SAFECHAT_BAN_FILE, safechat_ban)

    response = f"✅ {member.mention} can use SafeChat again."
    if not github_synced:
        response += f"\n⚠️ GitHub sync FAILED.\n`{github_blacklist_sync_error}`"

    await interaction.followup.send(response, ephemeral=False)


# BOT READY
# =========================

# Tracks whether the one allowed terminal status line has been shown.
terminal_status_printed = False

# Restore the shared economy database as soon as the Discord gateway connects.
# This runs before the longer on_ready sync sequence and never reloads over
# active balances after a successful restore.
economy_restore_lock = asyncio.Lock()
economy_restore_ready = False


async def restore_kevin_bucks_on_startup() -> bool:
    global economy_restore_ready
    async with economy_restore_lock:
        if economy_restore_ready:
            return True
        print("Starting shared Kevin Bucks database restore.", flush=True)
        economy_restore_ready = await blackjack_feature.initialize()
        return economy_restore_ready



# Serialize command registration across gateway reconnects.
command_sync_lock = asyncio.Lock()


async def sync_application_commands() -> bool:
    """Register the command tree in the main guild, retrying on reconnect."""
    global commands_synced
    if commands_synced:
        return True

    async with command_sync_lock:
        if commands_synced:
            return True

        main_guild_object = discord.Object(id=MAIN_SERVER)
        try:
            feature_commands = (
                globals().get("uwu_command"),
                globals().get("unuwuify_command"),
                globals().get("uwucount_root_command"),
                globals().get("hoodify_command"),
                globals().get("unhoodify_command"),
                globals().get("hoodcount_root_command"),
                globals().get("blackjack_command"),
                globals().get("balance_command"),
                globals().get("daily_command"),
                globals().get("shop_command"),
                globals().get("buy_command"),
                globals().get("inventory_command"),
                globals().get("slots_command"),
            )
            registered_names = {command.name for command in tree.get_commands()}
            for command in feature_commands:
                if isinstance(command, app_commands.Command) and command.name not in registered_names:
                    tree.add_command(command)
                    registered_names.add(command.name)

            feature_groups = (
                globals().get("review_blacklist_group"),
                murder_mystery_feature.murder_group,
                ai_chat_feature.ai_group,
            )
            registered_names = {command.name for command in tree.get_commands()}
            for group in feature_groups:
                if isinstance(group, app_commands.Group) and group.name not in registered_names:
                    tree.add_command(group)
                    registered_names.add(group.name)

            # Publish guild commands immediately, without waiting for guild cache loading.
            tree.clear_commands(guild=main_guild_object)
            tree.copy_global_to(guild=main_guild_object)
            synced_commands = await tree.sync(guild=main_guild_object)

            # Keep commands guild-only and remove stale global registrations.
            current_commands = list(tree.get_commands())
            tree.clear_commands(guild=None)
            await tree.sync()
            for command in current_commands:
                tree.add_command(command)

            # Publish only the mini-game command set in the additional guild.
            # The main-server command sync above remains unchanged.
            try:
                mini_games_guild_object = discord.Object(id=MINI_GAMES_GUILD_ID)
                mini_game_names = {
                    "blackjack",
                    "balance",
                    "mines",
                    "slots",
                    "coinflipbattle",
                    "murder",
                }
                registered_mini_game_names = {
                    command.name
                    for command in tree.get_commands(guild=mini_games_guild_object)
                }
                for command in tree.get_commands():
                    if (
                        command.name in mini_game_names
                        and command.name not in registered_mini_game_names
                    ):
                        tree.add_command(command, guild=mini_games_guild_object)
                        registered_mini_game_names.add(command.name)

                mini_game_synced_commands = await tree.sync(
                    guild=mini_games_guild_object
                )
                mini_game_synced_names = {
                    command.name for command in mini_game_synced_commands
                }
                required_mini_game_commands = mini_game_names
                if not required_mini_game_commands.issubset(mini_game_synced_names):
                    missing = sorted(required_mini_game_commands - mini_game_synced_names)
                    raise RuntimeError(
                        "Mini-game guild sync is missing: " + ", ".join(missing)
                    )
                print(
                    "Mini-game guild commands synced for "
                    f"{MINI_GAMES_GUILD_ID}: "
                    + ", ".join(sorted(mini_game_synced_names)),
                    flush=True,
                )
            except Exception as error:
                commands_synced = False
                print(
                    "Mini-game guild command sync failed for "
                    f"{MINI_GAMES_GUILD_ID}: "
                    f"{type(error).__name__}: {error}",
                    flush=True,
                )
                return False

            # Sidekick is separate; its failure must not block main-server commands.
            try:
                sidekick_guild_object = discord.Object(id=SIDEKICK_GUILD_ID)
                sidekick_synced_commands = await tree.sync(guild=sidekick_guild_object)
                if "sidekick" not in {command.name for command in sidekick_synced_commands}:
                    print("Sidekick slash command was not registered.", flush=True)
            except Exception as error:
                print(
                    "Sidekick slash command sync failed: "
                    f"{type(error).__name__}: {error}",
                    flush=True,
                )

            synced_names = {command.name for command in synced_commands}
            defined_names = {command.name for command in tree.get_commands()}
            print(
                "Guild command sync: "
                f"{len(synced_names)} synced / {len(defined_names)} defined",
                flush=True,
            )
            required_commands = {
                "uwuify", "blackjack", "balance", "daily", "shop", "buy",
                "inventory", "unuwuify", "uwucount", "hoodify", "unhoodify", "ai",
                "hoodcount", "slots", "murder", "cleantagmessages",
            }

            if required_commands.issubset(synced_names):
                commands_synced = True
                print(
                    "Slash commands synced: " + ", ".join(sorted(synced_names)),
                    flush=True,
                )
            else:
                commands_synced = False
                print(
                    "Slash command sync incomplete. Missing: "
                    + ", ".join(sorted(required_commands - synced_names)),
                    flush=True,
                )
        except Exception as error:
            commands_synced = False
            print(
                "Slash command sync failed: "
                f"{type(error).__name__}: {error}",
                flush=True,
            )
            return False

        return commands_synced


@bot.event
async def on_connect():
    await restore_kevin_bucks_on_startup()
    # Register commands as soon as the gateway connects; do not wait for
    # every guild/member cache to finish loading before publishing commands.
    await sync_application_commands()


async def cleanup_existing_tag_bot_messages(progress_callback=None) -> dict[str, int]:
    """Delete historical messages from the configured bot in configured tag servers."""
    target_bot_id = 1079456745971261591
    total_deleted = 0
    channels_scanned = 0
    channels_skipped = 0
    errors = 0
    unavailable_guilds = 0
    messages_scanned = 0
    last_progress_at = time.monotonic()

    async def report_progress(guild_id=None, channel_id=None, force=False):
        nonlocal last_progress_at
        if progress_callback is None:
            return

        now = time.monotonic()
        if not force and now - last_progress_at < 8:
            return
        last_progress_at = now

        try:
            await progress_callback({
                "deleted": total_deleted,
                "scanned": channels_scanned,
                "skipped": channels_skipped,
                "errors": errors,
                "unavailable_guilds": unavailable_guilds,
                "messages_scanned": messages_scanned,
                "guild_id": guild_id,
                "channel_id": channel_id,
            })
        except Exception as error:
            # A failed progress edit must not interrupt the cleanup itself.
            print(
                "Tag-message cleanup progress callback failed: "
                f"{type(error).__name__}: {error}"
            )

    for guild_id in tag_servers:
        guild = bot.get_guild(guild_id)
        if guild is None:
            unavailable_guilds += 1
            print(f"Tag-message history cleanup skipped: guild {guild_id} is unavailable.")
            await report_progress(guild_id=guild_id)
            continue

        # Include regular text channels and currently active threads.
        channels = list(guild.text_channels) + list(guild.threads)
        for channel in channels:
            permissions = channel.permissions_for(guild.me) if guild.me else None
            if permissions is None or not permissions.view_channel or not permissions.read_message_history:
                channels_skipped += 1
                print(
                    f"Tag-message history cleanup skipped channel {channel.id} "
                    f"in guild {guild.id}: missing View Channel or Read Message History."
                )
                await report_progress(guild_id=guild.id, channel_id=channel.id)
                continue
            if not permissions.manage_messages:
                channels_skipped += 1
                print(
                    f"Tag-message history cleanup cannot delete in channel {channel.id} "
                    f"of guild {guild.id}: missing Manage Messages."
                )
                await report_progress(guild_id=guild.id, channel_id=channel.id)
                continue

            channels_scanned += 1
            channel_deleted = 0
            try:
                async for old_message in channel.history(limit=None, oldest_first=True):
                    messages_scanned += 1
                    if old_message.author.id == target_bot_id:
                        try:
                            await old_message.delete()
                            channel_deleted += 1
                            total_deleted += 1
                        except discord.NotFound:
                            pass
                        except (discord.Forbidden, discord.HTTPException) as error:
                            errors += 1
                            print(
                                f"Tag-message history deletion failed in guild {guild.id}, "
                                f"channel {channel.id}, message {old_message.id}: "
                                f"{type(error).__name__}: {error}"
                            )

                    if messages_scanned % 100 == 0:
                        await report_progress(guild_id=guild.id, channel_id=channel.id)
            except (discord.Forbidden, discord.HTTPException) as error:
                errors += 1
                print(
                    f"Tag-message history scan failed in guild {guild.id}, "
                    f"channel {channel.id}: {type(error).__name__}: {error}"
                )

            if channel_deleted:
                print(
                    f"Tag-message history cleanup deleted {channel_deleted} "
                    f"message(s) in guild {guild.id}, channel {channel.id}."
                )
            await report_progress(guild_id=guild.id, channel_id=channel.id)

    print(f"Tag-message history cleanup finished; deleted {total_deleted} message(s).")
    await report_progress(force=True)
    return {
        "deleted": total_deleted,
        "scanned": channels_scanned,
        "skipped": channels_skipped,
        "errors": errors,
        "unavailable_guilds": unavailable_guilds,
        "messages_scanned": messages_scanned,
    }


@bot.event
async def on_ready():
    global commands_synced, terminal_status_printed, review_db_restore_checked, staff_strike_expiry_task
    global legacy_role_sync_initial_scan_started, SIDEKICK_ENABLED, sidekick_settings_synced
    await restore_kevin_bucks_on_startup()

    if not sidekick_settings_synced:
        try:
            remote_sidekick_enabled = await asyncio.to_thread(_github_load_sidekick_enabled)
            if remote_sidekick_enabled is not None:
                SIDEKICK_ENABLED = remote_sidekick_enabled
                save_sidekick_enabled(SIDEKICK_ENABLED)
        except Exception as error:
            print(f"Sidekick settings restore failed: {type(error).__name__}: {error}")
        sidekick_settings_synced = True

    if not terminal_status_printed:
        print("Bot is alive")
        terminal_status_printed = True

    # Retry command registration here if the early gateway sync failed.
    await sync_application_commands()

    if not review_db_restore_checked:
        restored = await restore_review_db_from_github()
        if restored or _review_db_has_reviews() or not GITHUB_TOKEN:
            review_db_restore_checked = True

    # Always ensure the restored database has the review schema.
    _ensure_review_db_schema()
    try:
        await asyncio.to_thread(_ensure_shared_review_store)
    except Exception as error:
        print(f"Review store initialization failed: {type(error).__name__}: {error}")

    global review_update_views_registered
    if not review_update_views_registered:
        await register_pending_review_update_views()
        review_update_views_registered = True

    global review_db_auto_sync_task
    if review_db_auto_sync_task is None or review_db_auto_sync_task.done():
        try:
            success, error = await sync_review_db_to_github_locked()
            if not success:
                print(f"Review database initial save failed: {error}")
        except Exception as error:
            print(f"Review database initial save crashed: {type(error).__name__}: {error}")

        review_db_auto_sync_task = asyncio.create_task(
            review_db_auto_sync_worker()
        )

    if GITHUB_TOKEN and staff_strikes_feature.staff_strike_github_sync_error is None:
        try:
            await sync_staff_strikes_from_github()
        except Exception:
            pass

    startup_expired = prune_expired_staff_strikes()
    if startup_expired:
        await handle_expired_staff_strikes(startup_expired)
        await save_staff_strikes()

    # Backfill expiry labels for old strike messages whose IDs were never stored.
    # This also repairs historical messages after their strike records were pruned.
    try:
        await staff_strikes_feature.reconcile_expired_staff_strike_log_messages()
    except Exception as error:
        print(
            "Staff strike log reconciliation crashed: "
            f"{type(error).__name__}: {error}"
        )

    if staff_strike_expiry_task is None or staff_strike_expiry_task.done():
        staff_strike_expiry_task = asyncio.create_task(
            staff_strike_expiry_worker()
        )

    global user_blacklists_synced
    if not user_blacklists_synced:
        if await sync_user_blacklists_from_github():
            user_blacklists_synced = True


    await ai_chat_feature.restore_settings()
    ai_chat_feature.start_worker()

    # Purchased custom-role access is temporary; keep expired user IDs out of
    # the authorization list even when nobody runs a custom-role command.
    custom_role_feature.start_access_expiry_cleanup()

    if KICK_SYSTEM_ENABLED and not kick_loop.is_running():
        kick_loop.start()

    # Run the broad all-member role sync once per process. Subsequent joins and
    # source-role changes are handled by member-specific event handlers.
    if not legacy_role_sync_initial_scan_started:
        legacy_role_sync_initial_scan_started = True
        asyncio.create_task(run_initial_legacy_role_sync_once())

    if not tag_role_loop.is_running():
        tag_role_loop.start()

    if not uwu_webhook_cleanup_loop.is_running():
        uwu_webhook_cleanup_loop.start()

    if not hood_webhook_cleanup_loop.is_running():
        hood_webhook_cleanup_loop.start()



# KICK LOOP
# =========================

@tasks.loop(minutes=check_time)
async def kick_loop():
    # Safety guard: no kick actions while the system is disabled.
    if not KICK_SYSTEM_ENABLED:
        return

    main_guild = bot.get_guild(MAIN_SERVER)

    if main_guild is None:
        return

    # Refresh the main-server member list so the bot does not rely on a stale
    # cache when deciding whether someone is still in the main server.
    main_source_members = await get_source_members_for_role_check(main_guild)
    if main_source_members is None:
        print("Kick check skipped: could not refresh main-server members.")
        return

    main_members = {
        member.id
        for member in main_source_members
        if not member.bot
    }

    for server_id in tag_servers:
        guild = bot.get_guild(server_id)

        if guild is None:
            print(f"Kick check skipped: source server {server_id} is not available.")
            continue

        bot_member = guild.me
        if bot_member is None or not bot_member.guild_permissions.kick_members:
            print(
                f"Kick check skipped for {guild.name}: "
                "bot does not have Kick Members permission."
            )
            continue

        # Use a fresh member list for the tag server as well.
        source_members = await get_source_members_for_role_check(guild)
        if source_members is None:
            print(
                f"Kick check skipped for {guild.name}: "
                "could not refresh source-server members."
            )
            continue

        for member in source_members:
            if member.bot:
                continue

            # Anyone with ANY protected role will never be kicked.
            if any(role.id in PROTECTED_ROLE_IDS for role in member.roles):
                continue

            if member.id in main_members:
                continue

            # Discord hierarchy applies to kicks. The bot must be above the
            # member it is trying to kick, and the owner can never be kicked.
            if guild.owner_id == member.id:
                print(
                    f"Kick skipped for {member} ({member.id}) in {guild.name}: "
                    "member is the server owner."
                )
                continue

            if member.top_role >= bot_member.top_role:
                print(
                    f"Kick skipped for {member} ({member.id}) in {guild.name}: "
                    f"member top role {member.top_role.id}/{member.top_role.position} "
                    f"is not below bot top role "
                    f"{bot_member.top_role.id}/{bot_member.top_role.position}."
                )
                continue

            try:
                try:
                    await member.send(
                        f"Hey {member.mention}, you were kicked from **{guild.name}** "
                        f"because you are not in the main server.\n\n"
                        f"Please join the main server here: {MAIN_SERVER_INVITE}"
                    )
                except Exception:
                    pass

                await guild.kick(
                    member,
                    reason="not in main server",
                )

                await send_kick_webhook(
                    title="🚫 Member Kicked",
                    description=(
                        f"{member.mention} was kicked from a tag server "
                        "because they are not in the main server."
                    ),
                    color=discord.Color.red(),
                    fields=[
                        ("User", f"{member} ({member.id})", True),
                        ("Tag Server", f"{guild.name}\n{guild.id}", True),
                        ("Reason", "Not a member of the main server", False),
                    ],
                )

            except (discord.Forbidden, discord.HTTPException) as error:
                print(
                    f"Kick failed for {member} ({member.id}) in {guild.name}: "
                    f"{type(error).__name__}: {error}"
                )
                await send_kick_webhook(
                    title="⚠️ Kick Failed",
                    description=(
                        f"Failed to kick {member.mention} "
                        f"from **{guild.name}**."
                    ),
                    color=discord.Color.orange(),
                    fields=[
                        ("User", f"{member} ({member.id})", True),
                        ("Server", f"{guild.name}\n{guild.id}", True),
                        ("Reason", "Discord rejected the kick request.", False),
                        ("Error", f"{error}", False),
                    ],
                )
            except Exception as error:
                print(
                    f"Unexpected kick error for {member} ({member.id}) in {guild.name}: "
                    f"{type(error).__name__}: {error}"
                )

            await asyncio.sleep(1)

# =========================
# TAG ROLE LOOP
# =========================

@tasks.loop(seconds=tag_check_time)
async def tag_role_loop():
    main_guild = bot.get_guild(MAIN_SERVER)
    if main_guild is None:
        return

    # Keep enforcing the automatic role-removal rule for the explicit
    # trigger role and every configured staff hierarchy role.
    if AUTO_REMOVE_TRIGGER_ROLE_IDS and AUTO_REMOVE_ROLE_ID:
        for member in main_guild.members:
            if member.bot:
                continue
            await remove_auto_role_if_needed(
                member,
                reason="Periodic automatic-role-removal check",
            )

    # Reuse the cached bot member; only fetch on a cold cache.
    bot_member = main_guild.me
    if bot_member is None:
        try:
            bot_member = await main_guild.fetch_member(bot.user.id)
        except (discord.NotFound, discord.HTTPException):
            bot_member = None

    if bot_member is None or not bot_member.guild_permissions.manage_roles:
        print("Role sync skipped: bot does not currently have Manage Roles.")
        return

    # The one-time full legacy role reconciliation runs from on_ready.
    # Do not rescan every source member from this recurring tag-role loop.
    # First main-server tag role.
    tag_role = main_guild.get_role(TAG_ROLE_ID)
    first_role_ready = (
        is_safe_role_sync_target(tag_role)
        and bot_member.top_role > tag_role
    )

    # Second main-server tag role is completely independent from the first.
    tag_role_2 = main_guild.get_role(TAG_ROLE_ID_2) if TAG_ROLE_ID_2 else None
    second_role_ready = False
    if tag_role_2 is None:
        report_second_role_sync_diagnostic(
            f"Second tag-role sync blocked: destination role {TAG_ROLE_ID_2} "
            f"was not found in main server {MAIN_SERVER}."
        )
    elif tag_role_2.managed or tag_role_2.is_default():
        report_second_role_sync_diagnostic(
            f"Second tag-role sync blocked: destination role {tag_role_2.id} "
            "is managed or is the @everyone role."
        )
    else:
        blocked_permissions = [
            permission_name
            for permission_name in ROLE_SYNC_BLOCKED_PERMISSIONS
            if bool(getattr(tag_role_2.permissions, permission_name, False))
        ]
        if blocked_permissions:
            report_second_role_sync_diagnostic(
                f"Second tag-role sync blocked: destination role {tag_role_2.id} "
                "has protected permissions: " + ", ".join(blocked_permissions)
            )
        elif bot_member.top_role <= tag_role_2:
            report_second_role_sync_diagnostic(
                f"Second tag-role sync blocked: bot top role "
                f"{bot_member.top_role.id}/{bot_member.top_role.position} must be "
                f"above destination role {tag_role_2.id}/{tag_role_2.position}."
            )
        else:
            second_role_ready = True
            report_second_role_sync_diagnostic(
                f"Second tag-role sync ready: destination role {tag_role_2.id}; "
                f"configured source mappings={len(tag_server_role_ids_2)}."
            )

    tagged_users: set[int] = set()
    tagged_users_2: set[int] = set()

    # -------------------------
    # CHECK ALL FIRST-ROLE TAG SERVERS
    # -------------------------
    if first_role_ready:
        first_role_check_failed = False
        tagged_users: set[int] = set()

        if len(tag_servers) != len(tag_server_role_ids):
            first_role_check_failed = True

        for server_id, tag_server_role_id in zip(tag_servers, tag_server_role_ids):
            # Never treat the destination main server as one of its own sources.
            if server_id == MAIN_SERVER:
                first_role_check_failed = True
                continue
            guild = bot.get_guild(server_id)
            if guild is None:
                first_role_check_failed = True
                continue

            tag_server_role = await get_source_role_for_check(guild, tag_server_role_id)
            if tag_server_role is None:
                first_role_check_failed = True
                continue

            source_members = await get_source_members_for_role_check(guild)
            if source_members is None:
                first_role_check_failed = True
                continue

            for source_member in source_members:
                if tag_server_role.id in {role.id for role in source_member.roles}:
                    tagged_users.add(source_member.id)

        # Add immediately when at least one source server confirms the role.
        for member in main_guild.members:
            if member.bot or member.id not in tagged_users:
                continue
            if member.id == main_guild.owner_id:
                continue
            if tag_role not in member.roles:
                try:
                    await member.add_roles(
                        tag_role,
                        reason="User has a configured first tag role in a tag server",
                    )
                    await send_role_webhook(
                        title="🏷️ Tag Role Added",
                        description=f"{member.mention} was given the main tag role.",
                        color=discord.Color.green(),
                        fields=[
                            ("User", f"{member} (`{member.id}`)", True),
                            ("Role", f"{tag_role.mention}\n`{tag_role.id}`", True),
                            ("Reason", "User has a configured tag role in a tag server.", False),
                        ],
                    )
                except (discord.Forbidden, discord.HTTPException) as error:
                    print(
                        "First tag-role assignment failed for "
                        f"{member} ({member.id}) -> role {tag_role.id} "
                        f"(bot top role: {bot_member.top_role.id}/{bot_member.top_role.position}, "
                        f"member top role: {member.top_role.id}/{member.top_role.position}, "
                        f"target role: {tag_role.id}/{tag_role.position}): "
                        f"{type(error).__name__}: {error}"
                    )

        # Only remove the main role when every configured source was checked.
        if not first_role_check_failed:
            for member in main_guild.members:
                if member.bot or member.id in tagged_users:
                    continue
                if member.id == main_guild.owner_id:
                    continue
                if member.top_role >= bot_member.top_role:
                    continue

                if tag_role in member.roles:
                    try:
                        await member.remove_roles(
                            tag_role,
                            reason="User no longer has the configured first tag role",
                        )
                        await send_role_webhook(
                            title="🏷️ Tag Role Removed",
                            description=f"{member.mention} no longer has the configured first tag role in any tag server.",
                            color=discord.Color.orange(),
                            fields=[
                                ("User", f"{member} (`{member.id}`)", True),
                                ("Role", f"{tag_role.mention}\n`{tag_role.id}`", True),
                                ("Reason", "User no longer has a configured tag role.", False),
                            ],
                        )
                    except (discord.Forbidden, discord.HTTPException):
                        pass

    # -------------------------
    # CHECK SECOND-ROLE SOURCE SERVERS
    # -------------------------
    if second_role_ready:
        second_role_check_failed = False
        tagged_users_2: set[int] = set()
        checked_source_servers = 0
        checked_source_members = 0

        for source_server_id, source_role_id in tag_server_role_ids_2.items():
            if not source_role_id:
                continue
            # Never use the destination main server as a source for itself.
            if source_server_id == MAIN_SERVER:
                second_role_check_failed = True
                report_second_role_sync_diagnostic(
                    f"Second tag-role sync blocked: source server {source_server_id} "
                    "matches the destination main server."
                )
                continue

            source_guild = bot.get_guild(source_server_id)
            if source_guild is None:
                second_role_check_failed = True
                report_second_role_sync_diagnostic(
                    f"Second tag-role sync blocked: bot cannot access source server "
                    f"{source_server_id}."
                )
                continue

            source_role = await get_source_role_for_check(source_guild, source_role_id)
            if source_role is None:
                second_role_check_failed = True
                report_second_role_sync_diagnostic(
                    f"Second tag-role sync blocked: source role {source_role_id} "
                    f"was not found in source server {source_server_id}."
                )
                continue

            source_members = await get_source_members_for_role_check(source_guild)
            if source_members is None:
                second_role_check_failed = True
                report_second_role_sync_diagnostic(
                    f"Second tag-role sync blocked: could not load members from "
                    f"source server {source_server_id}; check the Server Members "
                    "Intent and bot access."
                )
                continue

            checked_source_servers += 1
            checked_source_members += len(source_members)
            for source_member in source_members:
                if source_role.id in {role.id for role in source_member.roles}:
                    tagged_users_2.add(source_member.id)

        if not second_role_check_failed:
            destination_member_ids = {
                member.id for member in main_guild.members if not member.bot
            }
            matching_destination_ids = tagged_users_2 & destination_member_ids
            blacklisted_matches = matching_destination_ids & second_role_blacklist
            report_second_role_sync_diagnostic(
                f"Second tag-role scan: source_servers={checked_source_servers}; "
                f"source_members={checked_source_members}; "
                f"members_with_source_role={len(tagged_users_2)}; "
                f"matching_main_server_members={len(matching_destination_ids)}; "
                f"blacklisted_matches={len(blacklisted_matches)}; "
                f"target_role={TAG_ROLE_ID_2}."
            )

        # Add whenever the configured second source confirms the member.
        for member in main_guild.members:
            if member.bot:
                continue

            has_tag_2 = member.id in tagged_users_2
            has_role_2 = tag_role_2 in member.roles
            is_blacklisted = member.id in second_role_blacklist

            if is_blacklisted:
                if has_role_2 and member.id != main_guild.owner_id:
                    try:
                        await member.remove_roles(
                            tag_role_2,
                            reason="Member is on the second-role blacklist",
                        )
                    except (discord.Forbidden, discord.HTTPException):
                        pass
                continue

            if has_tag_2 and not has_role_2:
                if member.id == main_guild.owner_id:
                    continue
                try:
                    await member.add_roles(
                        tag_role_2,
                        reason="User has the configured second tag role in a tag server",
                    )
                    await send_role_webhook(
                        title="🏷️ Second Tag Role Added",
                        description=f"{member.mention} was given the second main tag role.",
                        color=discord.Color.green(),
                        fields=[
                            ("User", f"{member} (`{member.id}`)", True),
                            ("Role", f"{tag_role_2.mention}\n`{tag_role_2.id}`", True),
                            ("Reason", "User has the configured second tag role in a tag server.", False),
                        ],
                    )
                except (discord.Forbidden, discord.HTTPException) as error:
                    print(
                        "Second tag-role assignment failed for "
                        f"{member} ({member.id}) -> role {tag_role_2.id} "
                        f"(bot top role: {bot_member.top_role.id}/{bot_member.top_role.position}, "
                        f"member top role: {member.top_role.id}/{member.top_role.position}, "
                        f"target role: {tag_role_2.id}/{tag_role_2.position}): "
                        f"{type(error).__name__}: {error}"
                    )

        # Only remove when all configured second-role sources were checked.
        if not second_role_check_failed:
            for member in main_guild.members:
                if member.bot or member.id in tagged_users_2:
                    continue
                if member.id == main_guild.owner_id:
                    continue

                if tag_role_2 in member.roles and member.id not in second_role_blacklist:
                    try:
                        await member.remove_roles(
                            tag_role_2,
                            reason="User no longer has the configured second tag role",
                        )
                        await send_role_webhook(
                            title="🏷️ Second Tag Role Removed",
                            description=f"{member.mention} no longer has the configured second tag role in any tag server.",
                            color=discord.Color.orange(),
                            fields=[
                                ("User", f"{member} (`{member.id}`)", True),
                                ("Role", f"{tag_role_2.mention}\n`{tag_role_2.id}`", True),
                                ("Reason", "User no longer has a configured second tag role.", False),
                            ],
                        )
                    except (discord.Forbidden, discord.HTTPException):
                        pass
# =========================
# LOOP ERROR HANDLERS
# =========================

@kick_loop.error
async def kick_loop_error(error):
    # A single unexpected exception should not permanently stop the kick loop.
    await asyncio.sleep(5)

    if not bot.is_closed() and not kick_loop.is_running():
        kick_loop.restart()


@tag_role_loop.error
async def tag_role_loop_error(error):
    # Make loop failures visible because global Python logging is disabled.
    print(f"Tag-role loop failed: {type(error).__name__}: {error}")
    await asyncio.sleep(5)

    if not bot.is_closed() and not tag_role_loop.is_running():
        tag_role_loop.restart()


# =========================
# LOOP STARTUP
# =========================

@tag_role_loop.before_loop
async def before_tag_role():
    await bot.wait_until_ready()


@kick_loop.before_loop
async def before_kick():
    await bot.wait_until_ready()


if not BOT_TOKEN:
    raise RuntimeError(
        "BOT_TOKEN is not configured. "
        "Set the BOT_TOKEN environment variable before starting the bot."
    )


# Stable pre-merge process lifecycle: discord.py owns one asyncio event loop.
# Railway will restart the process if the worker exits.
bot.run(BOT_TOKEN)

