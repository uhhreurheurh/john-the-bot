"""
Personal custom-role commands inspired by Bleed's custom role sharing flow.

Slash commands: /custom role create, color, random, rename, icon, remove, share, unshare
Prefix equivalents: ,cr create, color, random, rename, icon, remove, share, unshare
Custom role icons accept Unicode emoji, custom Discord emoji from other servers, or a direct HTTPS PNG/JPEG URL.
A custom role can be shared with up to three other members.
"""

from __future__ import annotations

import asyncio
import base64
import json
import random
import re
import shlex
import urllib.parse
import urllib.request
from pathlib import Path
from datetime import datetime, timezone

import discord
from discord import app_commands

import bot as bot_module
import blackjack as blackjack_feature


ALLOWED_ROLE_IDS = {
    1306082718060384399,
    1341594605686358047,
    1369748586753032294,
}
REGISTRY_FILE = Path(__file__).with_name("custom_roles.json")
SHARES_FILE = Path(__file__).with_name("custom_role_shares.json")
MAX_SHARED_MEMBERS = 3
# New custom roles are placed immediately above this existing server role.
CUSTOM_ROLE_ANCHOR_ROLE_ID = 1354259084114661509
# Never let custom-role commands touch staff roles, even if the persisted
# registry is stale or corrupted. Keep this list in sync with the server's
# staff hierarchy.
PROTECTED_STAFF_ROLE_IDS = {
    1369748586753032294,  # Additional Staff Manager+-authorized role
    1560399751533428827,  # Co-owner
    1560399766527934535,  # Director
    1560399769359229029,  # Staff manager
    1560399772378988564,  # Head admin
    1560399775277514762,  # Admin
    1560399777093517403,  # Head mod
    1560399777936707777,  # Mod
    1560399778628509726,  # Trial mod
}
MAX_ICON_BYTES = 256 * 1024

_role_registry: dict[int, int] = {}
_registry_loaded = False
_registry_load_lock = asyncio.Lock()
_role_mutation_lock = asyncio.Lock()
_registry_sync_error: str | None = None
_role_shares: dict[int, set[int]] = {}
_shares_loaded = False
_shares_load_lock = asyncio.Lock()
_shares_sync_error: str | None = None


class CustomRoleError(Exception):
    """A safe, user-facing custom-role error."""


def _custom_role_access_until(user_id: int) -> datetime | None:
    access = blackjack_feature.data.get("custom_role_access", {})
    if not isinstance(access, dict):
        return None
    raw = access.get(str(user_id))
    if not raw:
        return None
    try:
        expires_at = datetime.fromisoformat(str(raw))
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        return expires_at.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _member_is_authorized(member: discord.Member | discord.User) -> bool:
    role_ids = {role.id for role in getattr(member, "roles", ())}
    if role_ids & ALLOWED_ROLE_IDS:
        return True
    expires_at = _custom_role_access_until(getattr(member, "id", 0))
    return expires_at is not None and expires_at > datetime.now(timezone.utc)


async def _snapshot_expired_custom_role(
    user_id: int,
    role: discord.Role,
) -> None:
    """Persist enough safe role styling to recreate it after the owner renews."""
    snapshots = blackjack_feature.data.setdefault("expired_custom_roles", {})
    if not isinstance(snapshots, dict):
        snapshots = {}
        blackjack_feature.data["expired_custom_roles"] = snapshots

    secondary = getattr(role, "secondary_colour", None)
    snapshot = {
        "name": role.name,
        "colour": int(getattr(role, "colour", discord.Colour.default()).value),
        "secondary_colour": int(secondary.value) if secondary is not None else None,
        "hoist": bool(role.hoist),
        "mentionable": bool(role.mentionable),
        "shared_with": sorted(_role_shares.get(user_id, set()))[:MAX_SHARED_MEMBERS],
        "icon": None,
    }

    icon = getattr(role, "display_icon", None)
    if isinstance(icon, str):
        snapshot["icon"] = {"type": "unicode", "value": icon}
    elif icon is not None:
        # Upload-backed role icons are exposed as Discord assets. Store their
        # small image bytes before deleting the role, if Discord permits reading.
        try:
            icon_bytes = await icon.read()
            if icon_bytes and len(icon_bytes) <= MAX_ICON_BYTES:
                snapshot["icon"] = {
                    "type": "bytes",
                    "value": base64.b64encode(icon_bytes).decode("ascii"),
                }
        except (discord.HTTPException, OSError, AttributeError):
            pass

    snapshots[str(user_id)] = snapshot
    # Save the snapshot to the shared Kevin Bucks database before the actual
    # Discord role deletion, so a restart cannot lose the information.
    await blackjack_feature.save_data()


async def _delete_expired_member_custom_role(user_id: int) -> bool:
    """Delete only the expired buyer's registered custom role, then clean its metadata."""
    await _ensure_registry_loaded()
    await _ensure_shares_loaded()

    async with _role_mutation_lock:
        # The cleanup worker may have queued this user as expired just before
        # they renewed. Recheck under the role lock before deleting anything.
        current_expiry = _custom_role_access_until(user_id)
        if current_expiry is not None and current_expiry > datetime.now(timezone.utc):
            return False

        role_id = _role_registry.get(user_id)
        guild = bot_module.bot.get_guild(bot_module.MAIN_SERVER)

        # If the registry says this member owns a role but the main guild is not
        # available yet, leave the expired entry for the next retry.
        if role_id is not None and guild is None:
            return False

        if role_id is not None and guild is not None:
            role = guild.get_role(role_id)
            if role is not None:
                try:
                    # Fail closed: expiry cleanup must never delete a staff role
                    # or a role that no longer passes the custom-role safeguards.
                    role = await _validate_custom_role_safety(
                        guild,
                        role,
                        repair_permissions=False,
                    )
                    bot_member = await _bot_member_with_role_permission(guild)
                    if (
                        role.managed
                        or role.is_default()
                        or bot_member.top_role <= role
                    ):
                        return False

                    await _snapshot_expired_custom_role(user_id, role)
                    await role.delete(
                        reason=f"Purchased custom role access expired for user {user_id}",
                    )
                except (CustomRoleError, discord.Forbidden, discord.HTTPException):
                    # Keep the expired pass record so the worker retries the
                    # deletion if permissions or the role hierarchy are fixed.
                    return False

        had_registry_entry = user_id in _role_registry
        had_share_entry = user_id in _role_shares
        previous_shares = set(_role_shares.get(user_id, set()))

        _role_registry.pop(user_id, None)
        _role_shares.pop(user_id, None)

        # A missing Discord role is already effectively deleted. Persist the
        # registry cleanup, and let periodic retries repair temporary GitHub sync.
        if had_registry_entry:
            await _persist_registry()

        if had_share_entry:
            try:
                await _persist_shares()
            except OSError:
                # Restore the in-memory share entry so the next expiry pass retries
                # persisting its cleanup. The Discord role itself is already gone.
                _role_shares[user_id] = previous_shares
                return False

        return True


async def restore_expired_custom_role(user_id: int) -> bool:
    """Recreate a previous custom role after its owner buys access again."""
    snapshots = blackjack_feature.data.setdefault("expired_custom_roles", {})
    if not isinstance(snapshots, dict):
        snapshots = {}
        blackjack_feature.data["expired_custom_roles"] = snapshots
    snapshot = snapshots.get(str(user_id))
    if not isinstance(snapshot, dict):
        return False

    guild = bot_module.bot.get_guild(bot_module.MAIN_SERVER)
    if guild is None:
        return False

    member = guild.get_member(user_id)
    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return False

    await _ensure_registry_loaded()
    await _ensure_shares_loaded()

    async with _role_mutation_lock:
        # Avoid making duplicates if an existing registered role is still alive.
        existing_id = _role_registry.get(user_id)
        if existing_id is not None and guild.get_role(existing_id) is not None:
            return False

        bot_member = await _bot_member_with_role_permission(guild)
        anchor_role = await _find_anchor_role(guild)
        if anchor_role is None:
            return False
        if bot_member.top_role <= anchor_role:
            return False

        name = _validate_name(str(snapshot.get("name") or member.name))
        try:
            primary_value = int(snapshot.get("colour", 0))
        except (TypeError, ValueError):
            primary_value = 0
        primary = discord.Colour(max(0, min(primary_value, 0xFFFFFF)))

        secondary = None
        raw_secondary = snapshot.get("secondary_colour")
        if raw_secondary is not None and "ENHANCED_ROLE_COLORS" in guild.features:
            try:
                secondary_value = int(raw_secondary)
                if 0 <= secondary_value <= 0xFFFFFF:
                    secondary = discord.Colour(secondary_value)
            except (TypeError, ValueError):
                secondary = None

        role = await guild.create_role(
            name=name,
            permissions=discord.Permissions.none(),
            colour=primary,
            secondary_colour=secondary,
            hoist=bool(snapshot.get("hoist", False)),
            mentionable=bool(snapshot.get("mentionable", False)),
            reason=f"Restoring purchased custom role for {member} ({member.id})",
        )

        try:
            role = await _place_role_above_anchor(
                guild,
                role,
                required=True,
                reason=f"Restoring custom role above reference role {CUSTOM_ROLE_ANCHOR_ROLE_ID}",
            )
            role = await _validate_custom_role_safety(
                guild,
                role,
                repair_permissions=False,
            )

            icon_snapshot = snapshot.get("icon")
            if isinstance(icon_snapshot, dict):
                icon_type = icon_snapshot.get("type")
                icon_value = icon_snapshot.get("value")
                icon_data = None
                if icon_type == "unicode" and isinstance(icon_value, str):
                    icon_data = icon_value
                elif icon_type == "bytes" and isinstance(icon_value, str):
                    try:
                        decoded_icon = base64.b64decode(icon_value, validate=True)
                        if decoded_icon and len(decoded_icon) <= MAX_ICON_BYTES:
                            icon_data = decoded_icon
                    except (ValueError, TypeError):
                        icon_data = None

                if icon_data is not None and "ROLE_ICONS" in guild.features:
                    try:
                        role = await role.edit(
                            display_icon=icon_data,
                            reason="Restoring the owner's previous custom role icon",
                        )
                    except (discord.Forbidden, discord.HTTPException, TypeError, ValueError):
                        # Keep the role if icon restoration is unavailable.
                        pass

            await member.add_roles(
                role,
                reason="Restoring the owner's previous custom role after repurchase",
            )
        except (CustomRoleError, discord.Forbidden, discord.HTTPException, TypeError, ValueError):
            try:
                await role.delete(reason="Rolling back an incomplete custom role restoration")
            except (discord.Forbidden, discord.HTTPException):
                pass
            return False

        _role_registry[user_id] = role.id

        shared_ids = set()
        for raw_id in snapshot.get("shared_with", []):
            try:
                shared_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            if shared_id != user_id and shared_id > 0:
                shared_ids.add(shared_id)
            if len(shared_ids) >= MAX_SHARED_MEMBERS:
                break

        if shared_ids:
            _role_shares[user_id] = shared_ids
            for shared_id in sorted(shared_ids):
                shared_member = guild.get_member(shared_id)
                if shared_member is None:
                    try:
                        shared_member = await guild.fetch_member(shared_id)
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        continue
                if shared_member.bot:
                    continue
                try:
                    await shared_member.add_roles(
                        role,
                        reason=f"Restoring the shared custom role for owner {user_id}",
                    )
                except (discord.Forbidden, discord.HTTPException):
                    # Keep the persisted share entry; the owner can retry sharing
                    # later to reapply the role to that member.
                    pass
        else:
            _role_shares.pop(user_id, None)

        await _persist_registry()
        try:
            await _persist_shares()
        except OSError:
            pass

        # economy.py persists this removal together with the repurchase.
        snapshots.pop(str(user_id), None)
        return True


async def cleanup_expired_custom_role_access() -> int:
    """Delete roles for expired passes, then remove those users from the access list."""
    access = blackjack_feature.data.setdefault("custom_role_access", {})
    if not isinstance(access, dict):
        access = {}
        blackjack_feature.data["custom_role_access"] = access

    now = datetime.now(timezone.utc)
    expired_ids: list[str] = []
    stale_ids: list[str] = []

    for user_id, raw_expiry in list(access.items()):
        expiry = (
            _custom_role_access_until(int(user_id))
            if str(user_id).isdigit()
            else None
        )
        if expiry is None:
            # Invalid expiry data must not grant access, but do not delete a role
            # unless there is a valid timestamp proving its pass has expired.
            stale_ids.append(str(user_id))
        elif expiry <= now:
            expired_ids.append(str(user_id))

    removed_ids: list[str] = []
    for user_id in expired_ids:
        try:
            removed = await _delete_expired_member_custom_role(int(user_id))
        except Exception:
            removed = False
        if removed:
            removed_ids.append(user_id)

    for user_id in stale_ids:
        access.pop(user_id, None)

    # Do not erase a pass renewed while Discord role deletion was in progress.
    for user_id in removed_ids:
        latest_expiry = (
            _custom_role_access_until(int(user_id))
            if user_id.isdigit()
            else None
        )
        if latest_expiry is None or latest_expiry <= datetime.now(timezone.utc):
            access.pop(user_id, None)

    if stale_ids or removed_ids:
        await blackjack_feature.save_data()

    return len(removed_ids) + len(stale_ids)


_access_expiry_task: asyncio.Task | None = None


async def _restore_saved_roles_for_active_access() -> None:
    """Retry restoring saved roles when an active pass exists but a prior attempt failed."""
    access = blackjack_feature.data.get("custom_role_access", {})
    snapshots = blackjack_feature.data.get("expired_custom_roles", {})
    if not isinstance(access, dict) or not isinstance(snapshots, dict):
        return

    now = datetime.now(timezone.utc)
    for raw_user_id in list(snapshots):
        if not str(raw_user_id).isdigit():
            continue
        expiry = _custom_role_access_until(int(raw_user_id))
        if expiry is None or expiry <= now:
            continue
        try:
            await restore_expired_custom_role(int(raw_user_id))
        except Exception:
            # Retry on the next worker tick; the snapshot remains saved.
            continue


async def _custom_role_access_expiry_worker() -> None:
    while not bot_module.bot.is_closed():
        try:
            await cleanup_expired_custom_role_access()
            await _restore_saved_roles_for_active_access()
        except Exception:
            # A temporary persistence issue must not stop future expiry checks.
            pass
        await asyncio.sleep(10)


def start_access_expiry_cleanup() -> None:
    """Start one background worker to prune expired purchased custom-role access."""
    global _access_expiry_task
    if _access_expiry_task is None or _access_expiry_task.done():
        _access_expiry_task = asyncio.create_task(_custom_role_access_expiry_worker())


def _authorization_error(
    guild: discord.Guild | None,
    member: discord.Member | discord.User,
) -> str | None:
    if guild is None or guild.id != bot_module.MAIN_SERVER:
        return "❌ Custom roles can only be managed in the main server."
    if not isinstance(member, discord.Member) or not _member_is_authorized(member):
        return "❌ You do not have permission to use custom role commands."
    return None


def _local_registry_read() -> dict[int, int]:
    try:
        with REGISTRY_FILE.open("r", encoding="utf-8") as file:
            payload = json.load(file)
        if not isinstance(payload, dict):
            return {}
        result: dict[int, int] = {}
        for member_id, role_id in payload.items():
            try:
                result[int(member_id)] = int(role_id)
            except (ValueError, TypeError):
                continue
        return result
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        return {}


def _local_registry_write(registry: dict[int, int]) -> None:
    with REGISTRY_FILE.open("w", encoding="utf-8") as file:
        json.dump(
            {str(member_id): role_id for member_id, role_id in sorted(registry.items())},
            file,
            indent=2,
        )
        file.write("\n")


def _github_registry_read() -> tuple[dict[int, int] | None, str | None]:
    branch = urllib.parse.quote(bot_module.GITHUB_BRANCH, safe="")
    url = f"{bot_module._github_contents_url(REGISTRY_FILE)}?ref={branch}"
    try:
        payload = bot_module._github_request_json(url)
    except RuntimeError as error:
        if str(error).startswith("GitHub API HTTP 404:"):
            return None, None
        raise

    encoded_content = payload.get("content", "")
    if not encoded_content:
        return {}, payload.get("sha")

    try:
        raw = base64.b64decode(
            "".join(str(encoded_content).split())
        ).decode("utf-8")
        content = json.loads(raw)
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError("custom_roles.json on GitHub contains invalid JSON.") from error

    if not isinstance(content, dict):
        raise RuntimeError("custom_roles.json on GitHub must contain a JSON object.")

    registry: dict[int, int] = {}
    for member_id, role_id in content.items():
        try:
            registry[int(member_id)] = int(role_id)
        except (ValueError, TypeError):
            continue
    return registry, payload.get("sha")


def _github_registry_write(registry: dict[int, int]) -> None:
    _, blob_sha = _github_registry_read()
    serialized = json.dumps(
        {str(member_id): role_id for member_id, role_id in sorted(registry.items())},
        indent=2,
    ) + "\n"
    payload = {
        "message": "Update custom role registry",
        "content": base64.b64encode(serialized.encode("utf-8")).decode("ascii"),
        "branch": bot_module.GITHUB_BRANCH,
    }
    if blob_sha:
        payload["sha"] = blob_sha
    bot_module._github_request_json(
        bot_module._github_contents_url(REGISTRY_FILE),
        method="PUT",
        payload=payload,
    )


async def _ensure_registry_loaded() -> None:
    global _registry_loaded, _registry_sync_error

    if _registry_loaded:
        return

    async with _registry_load_lock:
        if _registry_loaded:
            return

        local_registry = await asyncio.to_thread(_local_registry_read)
        if not bot_module.GITHUB_TOKEN:
            _role_registry.update(local_registry)
            _registry_sync_error = "GITHUB_TOKEN is not configured; the role registry cannot be backed up to GitHub."
            _registry_loaded = True
            return

        try:
            remote_registry, _ = await asyncio.to_thread(_github_registry_read)
            if remote_registry is not None:
                _role_registry.clear()
                _role_registry.update(remote_registry)
                await asyncio.to_thread(_local_registry_write, _role_registry)
            else:
                _role_registry.update(local_registry)
                if local_registry:
                    await asyncio.to_thread(_github_registry_write, _role_registry)
            _registry_sync_error = None
        except Exception as error:
            _role_registry.update(local_registry)
            _registry_sync_error = str(error)

        _registry_loaded = True


async def _persist_registry() -> bool:
    global _registry_sync_error

    try:
        await asyncio.to_thread(_local_registry_write, _role_registry)
    except OSError as error:
        _registry_sync_error = f"Could not save custom_roles.json locally: {error}"
        return False

    if not bot_module.GITHUB_TOKEN:
        _registry_sync_error = "GITHUB_TOKEN is not configured; the role registry only saved locally."
        return False

    try:
        await asyncio.to_thread(_github_registry_write, dict(_role_registry))
        _registry_sync_error = None
        return True
    except Exception as error:
        _registry_sync_error = str(error)
        return False


def _local_shares_read() -> dict[int, set[int]]:
    try:
        with SHARES_FILE.open("r", encoding="utf-8") as file:
            payload = json.load(file)
        if not isinstance(payload, dict):
            return {}
        result: dict[int, set[int]] = {}
        for owner_id, member_ids in payload.items():
            if not isinstance(member_ids, list):
                continue
            try:
                parsed_owner_id = int(owner_id)
            except (ValueError, TypeError):
                continue
            parsed_members: set[int] = set()
            for member_id in member_ids:
                try:
                    parsed_member_id = int(member_id)
                except (ValueError, TypeError):
                    continue
                if parsed_member_id != parsed_owner_id:
                    parsed_members.add(parsed_member_id)
            if parsed_members:
                result[parsed_owner_id] = parsed_members
        return result
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        return {}


def _local_shares_write(shares: dict[int, set[int]]) -> None:
    with SHARES_FILE.open("w", encoding="utf-8") as file:
        json.dump(
            {
                str(owner_id): sorted(member_ids - {owner_id})
                for owner_id, member_ids in sorted(shares.items())
                if member_ids - {owner_id}
            },
            file,
            indent=2,
        )
        file.write("\n")


def _github_shares_read() -> tuple[dict[int, set[int]] | None, str | None]:
    branch = urllib.parse.quote(bot_module.GITHUB_BRANCH, safe="")
    url = f"{bot_module._github_contents_url(SHARES_FILE)}?ref={branch}"
    try:
        payload = bot_module._github_request_json(url)
    except RuntimeError as error:
        if str(error).startswith("GitHub API HTTP 404:"):
            return None, None
        raise

    encoded_content = payload.get("content", "")
    if not encoded_content:
        return {}, payload.get("sha")

    try:
        raw = base64.b64decode(
            "".join(str(encoded_content).split())
        ).decode("utf-8")
        content = json.loads(raw)
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError("custom_role_shares.json on GitHub contains invalid JSON.") from error

    if not isinstance(content, dict):
        raise RuntimeError("custom_role_shares.json on GitHub must contain a JSON object.")

    shares: dict[int, set[int]] = {}
    for owner_id, member_ids in content.items():
        if not isinstance(member_ids, list):
            continue
        try:
            parsed_owner_id = int(owner_id)
        except (ValueError, TypeError):
            continue
        parsed_members: set[int] = set()
        for member_id in member_ids:
            try:
                parsed_member_id = int(member_id)
            except (ValueError, TypeError):
                continue
            if parsed_member_id != parsed_owner_id:
                parsed_members.add(parsed_member_id)
        if parsed_members:
            shares[parsed_owner_id] = parsed_members
    return shares, payload.get("sha")


def _github_shares_write(shares: dict[int, set[int]]) -> None:
    _, blob_sha = _github_shares_read()
    serialized = json.dumps(
        {
            str(owner_id): sorted(member_ids - {owner_id})
            for owner_id, member_ids in sorted(shares.items())
            if member_ids - {owner_id}
        },
        indent=2,
    ) + "\n"
    payload = {
        "message": "Update custom role shares",
        "content": base64.b64encode(serialized.encode("utf-8")).decode("ascii"),
        "branch": bot_module.GITHUB_BRANCH,
    }
    if blob_sha:
        payload["sha"] = blob_sha
    bot_module._github_request_json(
        bot_module._github_contents_url(SHARES_FILE),
        method="PUT",
        payload=payload,
    )


async def _ensure_shares_loaded() -> None:
    global _shares_loaded, _shares_sync_error

    if _shares_loaded:
        return
    async with _shares_load_lock:
        if _shares_loaded:
            return

        local_shares = await asyncio.to_thread(_local_shares_read)
        if not bot_module.GITHUB_TOKEN:
            _role_shares.update(local_shares)
            _shares_sync_error = "GITHUB_TOKEN is not configured; role shares cannot be backed up to GitHub."
            _shares_loaded = True
            return

        try:
            remote_shares, _ = await asyncio.to_thread(_github_shares_read)
            if remote_shares is not None:
                _role_shares.clear()
                _role_shares.update(remote_shares)
                await asyncio.to_thread(_local_shares_write, _role_shares)
            else:
                _role_shares.update(local_shares)
                if local_shares:
                    await asyncio.to_thread(_github_shares_write, _role_shares)
            _shares_sync_error = None
        except Exception as error:
            _role_shares.update(local_shares)
            _shares_sync_error = str(error)
        _shares_loaded = True


async def _persist_shares() -> bool:
    global _shares_sync_error

    # A local write failure raises so the Discord role change can be rolled back.
    await asyncio.to_thread(_local_shares_write, _role_shares)
    if not bot_module.GITHUB_TOKEN:
        _shares_sync_error = "GITHUB_TOKEN is not configured; role shares only saved locally."
        return False

    try:
        await asyncio.to_thread(_github_shares_write, {
            owner_id: set(member_ids) for owner_id, member_ids in _role_shares.items()
        })
        _shares_sync_error = None
        return True
    except Exception as error:
        _shares_sync_error = str(error)
        return False


# Common color names accepted by prefix and slash commands.
NAMED_COLOR_HEX = {
    "black": "#000000", "white": "#FFFFFF", "red": "#FF0000",
    "green": "#008000", "lime": "#00FF00", "lime green": "#32CD32",
    "blue": "#0000FF", "navy": "#000080", "navy blue": "#000080",
    "dark blue": "#00008B", "light blue": "#ADD8E6", "sky blue": "#87CEEB",
    "royal blue": "#4169E1", "steel blue": "#4682B4",
    "cornflower blue": "#6495ED", "midnight blue": "#191970",
    "yellow": "#FFFF00", "gold": "#FFD700", "goldenrod": "#DAA520",
    "orange": "#FFA500", "dark orange": "#FF8C00", "coral": "#FF7F50",
    "tomato": "#FF6347", "pink": "#FFC0CB", "light pink": "#FFB6C1",
    "hot pink": "#FF69B4", "deep pink": "#FF1493", "purple": "#800080",
    "dark purple": "#301934", "violet": "#EE82EE", "indigo": "#4B0082",
    "lavender": "#E6E6FA", "plum": "#DDA0DD", "orchid": "#DA70D6",
    "magenta": "#FF00FF", "fuchsia": "#FF00FF", "cyan": "#00FFFF",
    "aqua": "#00FFFF", "teal": "#008080", "turquoise": "#40E0D0",
    "dark cyan": "#008B8B", "olive": "#808000", "olive green": "#808000",
    "dark green": "#006400", "forest green": "#228B22", "sea green": "#2E8B57",
    "light green": "#90EE90", "spring green": "#00FF7F",
    "mint green": "#98FF98", "emerald": "#50C878", "brown": "#A52A2A",
    "chocolate": "#D2691E", "tan": "#D2B48C", "beige": "#F5F5DC",
    "khaki": "#F0E68C", "peach": "#FFE5B4", "rose": "#FF007F",
    "crimson": "#DC143C", "maroon": "#800000", "dark red": "#8B0000",
    "firebrick": "#B22222", "salmon": "#FA8072", "silver": "#C0C0C0",
    "grey": "#808080", "gray": "#808080", "dark grey": "#A9A9A9",
    "dark gray": "#A9A9A9", "light grey": "#D3D3D3", "light gray": "#D3D3D3",
    "slate grey": "#708090", "slate gray": "#708090", "charcoal": "#36454F",
    "periwinkle": "#CCCCFF", "blurple": "#5865F2", "brand green": "#57F287",
}


def _normalize_color_name(value: str) -> str:
    return " ".join(value.strip().lower().replace("-", " ").replace("_", " ").split())


def _parse_color(value: str | None) -> discord.Colour | None:
    if not value:
        return None

    candidate = value.strip()
    normalized = _normalize_color_name(candidate)
    bare_hex = candidate.removeprefix("#").removeprefix("0x").removeprefix("0X")
    if re.fullmatch(r"[0-9a-fA-F]{6}", bare_hex):
        return discord.Colour(int(bare_hex, 16))
    if normalized in NAMED_COLOR_HEX:
        return discord.Colour.from_str(NAMED_COLOR_HEX[normalized])

    factory = getattr(discord.Colour, normalized.replace(" ", "_"), None)
    if callable(factory):
        try:
            return factory()
        except (TypeError, ValueError):
            pass

    try:
        return discord.Colour.from_str(candidate)
    except (TypeError, ValueError):
        return None


def _parse_color_prefix(
    parts: list[str],
    start_index: int,
    *,
    max_words: int = 3,
) -> tuple[discord.Colour | None, int]:
    """Parse a color from the longest recognized prefix of command arguments."""
    available = min(max_words, len(parts) - start_index)
    for word_count in range(available, 0, -1):
        candidate = " ".join(parts[start_index:start_index + word_count])
        parsed = _parse_color(candidate)
        if parsed is not None:
            return parsed, word_count
    return None, 0


def _is_explicit_color_token(value: str) -> bool:
    return _parse_color(value) is not None


async def _bot_member_with_role_permission(guild: discord.Guild) -> discord.Member:
    bot_member = guild.me
    if bot_member is None and bot_module.bot.user is not None:
        try:
            bot_member = await guild.fetch_member(bot_module.bot.user.id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            bot_member = None

    if bot_member is None or not bot_member.guild_permissions.manage_roles:
        raise CustomRoleError("❌ I need the Manage Roles permission to manage custom roles.")
    return bot_member


async def _find_anchor_role(guild: discord.Guild) -> discord.Role | None:
    anchor_role = guild.get_role(CUSTOM_ROLE_ANCHOR_ROLE_ID)
    if anchor_role is not None:
        return anchor_role

    try:
        fetched_roles = await guild.fetch_roles()
    except (discord.Forbidden, discord.HTTPException):
        return None
    return next(
        (candidate for candidate in fetched_roles if candidate.id == CUSTOM_ROLE_ANCHOR_ROLE_ID),
        None,
    )


async def _place_role_above_anchor(
    guild: discord.Guild,
    role: discord.Role,
    *,
    required: bool = False,
    reason: str = "Keeping a custom role above its reference role",
) -> discord.Role:
    """Position a custom role directly above the reference role and verify it."""
    try:
        fetched_roles = await guild.fetch_roles()
    except (discord.Forbidden, discord.HTTPException) as error:
        if required:
            raise CustomRoleError(
                "❌ I couldn't check the server's role order. Please try again."
            ) from error
        return role

    anchor_role = next(
        (candidate for candidate in fetched_roles if candidate.id == CUSTOM_ROLE_ANCHOR_ROLE_ID),
        None,
    )
    fresh_role = next((candidate for candidate in fetched_roles if candidate.id == role.id), None)

    if anchor_role is None:
        if required:
            raise CustomRoleError(
                f"❌ I couldn't find the required reference role ({CUSTOM_ROLE_ANCHOR_ROLE_ID})."
            )
        return fresh_role or role

    if fresh_role is not None and fresh_role > anchor_role:
        return fresh_role

    bot_member = await _bot_member_with_role_permission(guild)
    if bot_member.top_role <= anchor_role:
        raise CustomRoleError(
            f"❌ Move my highest role above <@&{CUSTOM_ROLE_ANCHOR_ROLE_ID}> "
            "so I can place custom roles above it."
        )

    # Use a relative move rather than a numeric position, which can be stale
    # while Discord is still assigning the newly-created role's position.
    for _attempt in range(2):
        moving_role = guild.get_role(role.id) or fresh_role or role
        current_anchor = guild.get_role(CUSTOM_ROLE_ANCHOR_ROLE_ID) or anchor_role
        try:
            await moving_role.move(
                below=current_anchor,
                reason=reason,
            )
        except (discord.Forbidden, discord.HTTPException, TypeError, ValueError) as error:
            raise CustomRoleError(
                "❌ Discord wouldn't move the custom role above the reference role. "
                "Check my Manage Roles permission and role hierarchy."
            ) from error

        try:
            fetched_roles = await guild.fetch_roles()
        except (discord.Forbidden, discord.HTTPException) as error:
            raise CustomRoleError(
                "❌ I moved the role but couldn't verify its position. Please try again."
            ) from error

        anchor_role = next(
            (candidate for candidate in fetched_roles if candidate.id == CUSTOM_ROLE_ANCHOR_ROLE_ID),
            None,
        )
        fresh_role = next((candidate for candidate in fetched_roles if candidate.id == role.id), None)
        if anchor_role is None or fresh_role is None:
            if required:
                raise CustomRoleError("❌ I couldn't verify the custom role's new position.")
            return fresh_role or role
        if fresh_role > anchor_role:
            return fresh_role

    raise CustomRoleError(
        f"❌ Discord did not place the role above <@&{CUSTOM_ROLE_ANCHOR_ROLE_ID}>. "
        "Please check my role hierarchy."
    )


async def _validate_custom_role_safety(
    guild: discord.Guild,
    role: discord.Role,
    *,
    repair_permissions: bool = True,
) -> discord.Role:
    """Fail closed if a registered custom role could grant elevated access."""
    if role.id in PROTECTED_STAFF_ROLE_IDS or role.id == CUSTOM_ROLE_ANCHOR_ROLE_ID:
        raise CustomRoleError("❌ Security check blocked this action: that is a protected server role.")

    # Custom roles must never carry permissions. Repair unexpected permissions
    # to prevent Administrator or other elevated permissions from persisting.
    if role.permissions.value != 0:
        if not repair_permissions:
            raise CustomRoleError("❌ Security check blocked this action because the role has permissions.")
        try:
            role = await role.edit(
                permissions=discord.Permissions.none(),
                reason="Security safeguard: remove permissions from a custom role",
            )
        except (discord.Forbidden, discord.HTTPException) as error:
            raise CustomRoleError(
                "❌ Security check blocked this action because I could not remove permissions from the custom role."
            ) from error
        if role.permissions.value != 0:
            raise CustomRoleError("❌ Security check blocked this action because the role still has permissions.")

    protected_roles = [
        guild.get_role(role_id)
        for role_id in PROTECTED_STAFF_ROLE_IDS
    ]
    for protected in protected_roles:
        if protected is not None and role.position >= protected.position:
            raise CustomRoleError(
                "❌ Security check blocked this action: custom roles must stay below all staff roles. "
                "Please move the reference role lower than the staff hierarchy."
            )
    return role


async def _owned_role(
    guild: discord.Guild,
    member: discord.Member,
    *,
    ensure_position: bool = False,
) -> discord.Role | None:
    await _ensure_registry_loaded()
    role_id = _role_registry.get(member.id)
    if role_id is None:
        return None

    role = guild.get_role(role_id)
    if role is not None:
        # Never let a bad registry entry turn a staff role into a "custom" role.
        if role.id in PROTECTED_STAFF_ROLE_IDS or role.id == CUSTOM_ROLE_ANCHOR_ROLE_ID:
            raise CustomRoleError(
                "❌ Security check blocked this action because your registry points to a protected server role."
            )
        role = await _validate_custom_role_safety(guild, role)
        if ensure_position:
            role = await _place_role_above_anchor(
                guild,
                role,
                required=False,
                reason=f"Correcting custom role position for {member} ({member.id})",
            )
            role = await _validate_custom_role_safety(guild, role)
        return role

    _role_registry.pop(member.id, None)
    await _persist_registry()
    return None


def _validate_name(name: str) -> str:
    cleaned = discord.utils.escape_mentions(name).strip()
    if not cleaned:
        raise CustomRoleError("❌ Please provide a name for your custom role.")
    if len(cleaned) > 100:
        raise CustomRoleError("❌ Custom role names cannot be longer than 100 characters.")
    return cleaned


def _validate_gradient(guild: discord.Guild, secondary: discord.Colour | None) -> None:
    if secondary is not None and "ENHANCED_ROLE_COLORS" not in guild.features:
        raise CustomRoleError(
            "❌ Two-color gradients require Enhanced Role Styles to be enabled in this server. "
            "You can still create or use a single-color role."
        )


async def _create_role(
    guild: discord.Guild,
    member: discord.Member,
    name: str | None,
    primary: discord.Colour | None,
    secondary: discord.Colour | None,
) -> str:
    # Bare create commands use the account's Discord username by default.
    role_name = _validate_name(name or member.name)
    _validate_gradient(guild, secondary)

    async with _role_mutation_lock:
        await _ensure_registry_loaded()
        existing = await _owned_role(guild, member)
        if existing is not None:
            raise CustomRoleError(
                f"❌ You already have {existing.mention}. Use custom role rename, "
                "custom role color, or custom role remove to manage it."
            )

        bot_member = await _bot_member_with_role_permission(guild)

        anchor_role = await _find_anchor_role(guild)
        if anchor_role is None:
            raise CustomRoleError(
                f"❌ I couldn't find the required reference role "
                f"({CUSTOM_ROLE_ANCHOR_ROLE_ID}) in this server."
            )

        if bot_member.top_role <= anchor_role:
            raise CustomRoleError(
                f"❌ Move my highest role above <@&{CUSTOM_ROLE_ANCHOR_ROLE_ID}> "
                "so I can place custom roles immediately above it."
            )

        role = await guild.create_role(
            name=role_name,
            permissions=discord.Permissions.none(),
            colour=primary or discord.Colour.default(),
            secondary_colour=secondary,
            hoist=False,
            mentionable=False,
            reason=f"Custom role created for {member} ({member.id})",
        )

        try:
            # Keep every newly-created custom role immediately above the
            # configured reference role, not near the bot's highest role.
            role = await _place_role_above_anchor(
                guild,
                role,
                required=True,
                reason=f"Positioning custom role above reference role {CUSTOM_ROLE_ANCHOR_ROLE_ID}",
            )
            role = await _validate_custom_role_safety(guild, role, repair_permissions=False)
            await member.add_roles(
                role,
                reason="Assigning the member's custom role",
            )
        except (CustomRoleError, discord.Forbidden, discord.HTTPException) as error:
            try:
                await role.delete(reason="Rolling back a custom role that could not be assigned")
            except (discord.Forbidden, discord.HTTPException):
                pass
            if isinstance(error, CustomRoleError):
                raise
            raise CustomRoleError(
                "❌ I couldn't finish setting up or assigning the role. Check the bot's role hierarchy "
                "and Manage Roles permission."
            ) from error

        _role_registry[member.id] = role.id
        saved = await _persist_registry()
        if primary is None:
            response = f"🎨 {member.mention}: Cool, you were assigned a custom role: {role.mention}."
        else:
            response = (
                f"🎨 {member.mention}: Cool, you were assigned a custom role "
                f"with hex code **{primary}**: {role.mention}."
            )
        if secondary is not None:
            response += f" The second color is **{secondary}**."
        if not saved:
            response += (
                "\n⚠️ The role was created, but its registry could not sync to GitHub. "
                "It may not be manageable by command after a redeploy."
            )
        return response


async def _change_color(
    guild: discord.Guild,
    member: discord.Member,
    primary: discord.Colour,
    secondary: discord.Colour | None,
) -> str:
    _validate_gradient(guild, secondary)
    async with _role_mutation_lock:
        role = await _owned_role(guild, member, ensure_position=True)
        if role is None:
            raise CustomRoleError("❌ You don't have a custom role yet. Use custom role create first.")
        bot_member = await _bot_member_with_role_permission(guild)
        if role.managed or role.is_default() or bot_member.top_role <= role:
            raise CustomRoleError(
                "❌ I cannot edit your role because it is managed or at/above my highest role. "
                "Move my highest role above it in Server Settings → Roles."
            )
        await role.edit(
            colour=primary,
            secondary_colour=secondary,
            reason=f"Custom role color changed by {member} ({member.id})",
        )
        response = (
            f"🎨 {member.mention}: Your custom role color was changed to **{primary}**"
        )
        if secondary is not None:
            response += f" and **{secondary}**."
        else:
            response += "."
        return response


async def _randomize_color(
    guild: discord.Guild,
    member: discord.Member,
) -> str:
    async with _role_mutation_lock:
        role = await _owned_role(guild, member, ensure_position=True)
        if role is None:
            raise CustomRoleError("❌ You don't have a custom role yet. Use custom role create first.")
        bot_member = await _bot_member_with_role_permission(guild)
        if role.managed or role.is_default() or bot_member.top_role <= role:
            raise CustomRoleError("❌ I cannot edit your role because it is above my highest role.")
        color = discord.Colour(random.randint(1, 0xFFFFFF))
        await role.edit(
            colour=color,
            secondary_colour=None,
            reason=f"Custom role randomized by {member} ({member.id})",
        )
        return f"✅ {role.mention} now has a random color: {color}."


async def _rename_role(
    guild: discord.Guild,
    member: discord.Member,
    new_name: str,
) -> str:
    role_name = _validate_name(new_name)
    async with _role_mutation_lock:
        role = await _owned_role(guild, member, ensure_position=True)
        if role is None:
            raise CustomRoleError("❌ You don't have a custom role yet. Use custom role create first.")
        bot_member = await _bot_member_with_role_permission(guild)
        if role.managed or role.is_default() or bot_member.top_role <= role:
            raise CustomRoleError("❌ I cannot rename your role because it is above my highest role.")
        await role.edit(
            name=role_name,
            reason=f"Custom role renamed by {member} ({member.id})",
        )
        return f"✅ {member.mention}: Your custom role name was successfully changed to **{role_name}**."


def _download_icon(url: str) -> bytes:
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise CustomRoleError("❌ Provide a direct HTTPS URL to a PNG or JPEG image.")
    request = urllib.request.Request(
        url.strip(),
        headers={"User-Agent": "John-the-Bot custom role icon"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            content_type = response.headers.get_content_type().lower()
            data = response.read(MAX_ICON_BYTES + 1)
    except Exception as error:
        raise CustomRoleError("❌ I couldn't download that role icon. Check that the image URL works.") from error

    if content_type not in {"image/png", "image/jpeg"}:
        raise CustomRoleError("❌ The role icon URL must return a PNG or JPEG image.")
    if not data or len(data) > MAX_ICON_BYTES:
        raise CustomRoleError("❌ The role icon must be smaller than 256 KB.")
    if content_type == "image/png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise CustomRoleError("❌ That URL did not return a valid PNG image.")
    if content_type == "image/jpeg" and not data.startswith(b"\xff\xd8\xff"):
        raise CustomRoleError("❌ That URL did not return a valid JPEG image.")
    return data


CUSTOM_EMOJI_PATTERN = re.compile(r"^<a?:[A-Za-z0-9_]{2,32}:(\d{15,22})>$")


def _looks_like_unicode_emoji(value: str) -> bool:
    """Lightweight check that a role icon input looks like a Unicode emoji sequence."""
    if not value or len(value) > 32:
        return False

    has_emoji_base = False
    has_keycap = "\u20e3" in value
    for character in value:
        codepoint = ord(character)
        if (
            0x1F000 <= codepoint <= 0x1FAFF
            or 0x2600 <= codepoint <= 0x27BF
            or 0x2300 <= codepoint <= 0x23FF
            or 0x1F1E6 <= codepoint <= 0x1F1FF
            or codepoint in {
                0x00A9, 0x00AE, 0x203C, 0x2049, 0x2122, 0x2139,
                0x3030, 0x303D, 0x3297, 0x3299,
            }
            or (
                has_keycap
                and codepoint in {0x0023, 0x002A, *range(0x0030, 0x003A)}
            )
        ):
            has_emoji_base = True
            continue

        # Emoji joiners, presentation selectors, skin tones, keycaps, and tag
        # characters can appear inside a single valid Unicode emoji sequence.
        if (
            codepoint in {0x200D, 0xFE0E, 0xFE0F, 0x20E3}
            or 0x1F3FB <= codepoint <= 0x1F3FF
            or 0xFE00 <= codepoint <= 0xFE0F
            or 0xE0020 <= codepoint <= 0xE007F
        ):
            continue

        return False

    return has_emoji_base


async def _resolve_icon_input(guild: discord.Guild, value: str) -> bytes | str:
    """Accept a direct image URL, a Unicode emoji, or any accessible Discord custom emoji."""
    value = value.strip()
    if not value:
        raise CustomRoleError(
            "❌ Provide a Unicode emoji, a Discord custom emoji, or a direct HTTPS PNG/JPEG URL."
        )

    custom_emoji_match = CUSTOM_EMOJI_PATTERN.fullmatch(value)
    if custom_emoji_match:
        # The emoji's CDN asset is keyed by its ID, so the bot does not need
        # to be a member of the server where the emoji was originally uploaded.
        # This also supports emoji the user can use through Nitro or integrations.
        emoji_id = int(custom_emoji_match.group(1))

        # Role icons are static. Requesting PNG makes Discord's CDN provide a
        # static image even when the original custom emoji is animated.
        emoji_url = f"https://cdn.discordapp.com/emojis/{emoji_id}.png?size=128"
        return await asyncio.to_thread(_download_icon, emoji_url)

    if value.lower().startswith(("https://", "http://")):
        return await asyncio.to_thread(_download_icon, value)

    if _looks_like_unicode_emoji(value):
        return value

    raise CustomRoleError(
        "❌ Use a Unicode emoji (like 😀), a custom Discord emoji (like <:name:id> or <a:name:id>), or a direct HTTPS PNG/JPEG URL."
    )


async def _set_icon(
    guild: discord.Guild,
    member: discord.Member,
    icon: str,
) -> str:
    if "ROLE_ICONS" not in guild.features:
        raise CustomRoleError("❌ This server does not have Discord's Role Icons feature enabled.")
    icon_value = await _resolve_icon_input(guild, icon)
    async with _role_mutation_lock:
        role = await _owned_role(guild, member, ensure_position=True)
        if role is None:
            raise CustomRoleError("❌ You don't have a custom role yet. Use custom role create first.")
        bot_member = await _bot_member_with_role_permission(guild)
        if role.managed or role.is_default() or bot_member.top_role <= role:
            raise CustomRoleError("❌ I cannot edit your role because it is above my highest role.")
        await role.edit(
            display_icon=icon_value,
            reason=f"Custom role icon changed by {member} ({member.id})",
        )
        return f"✅ Updated the icon for {role.mention}."


async def _resolve_guild_member(
    guild: discord.Guild,
    value: str | discord.Member,
) -> discord.Member:
    """Resolve a member mention, numeric Discord ID, username, or exact display name."""
    if isinstance(value, discord.Member):
        if value.guild.id != guild.id:
            raise CustomRoleError("❌ Choose a member of this server.")
        return value

    query = str(value).strip()
    mention_match = re.fullmatch(r"<@!?(\d+)>", query)
    if mention_match:
        query = mention_match.group(1)
    elif query.startswith("@"):
        query = query[1:].strip()

    if query.isdigit():
        member_id = int(query)
        member = guild.get_member(member_id)
        if member is not None:
            return member
        try:
            return await guild.fetch_member(member_id)
        except discord.NotFound as error:
            raise CustomRoleError("❌ I couldn't find a member with that user ID in this server.") from error
        except discord.Forbidden as error:
            raise CustomRoleError("❌ I don't have permission to look up that member by ID.") from error
        except discord.HTTPException as error:
            raise CustomRoleError("❌ Discord couldn't look up that user ID. Please try again.") from error

    if not query:
        raise CustomRoleError("❌ Enter a username, user ID, or member mention.")

    query_folded = query.casefold()
    cached_members = list(guild.members)

    # Prefer the exact Discord username if one matches.
    username_matches = [member for member in cached_members if member.name.casefold() == query_folded]
    if len(username_matches) == 1:
        return username_matches[0]
    if len(username_matches) > 1:
        raise CustomRoleError("❌ More than one member matches that username. Use their numeric user ID instead.")

    # Also accept exact server nickname/display name or global display name.
    display_matches = [
        member for member in cached_members
        if member.display_name.casefold() == query_folded
        or (getattr(member, "global_name", None) or "").casefold() == query_folded
    ]
    if len(display_matches) == 1:
        return display_matches[0]
    if len(display_matches) > 1:
        raise CustomRoleError("❌ More than one member matches that display name. Use their numeric user ID instead.")

    # The member may not be in cache, so try a full member listing when permitted.
    try:
        fetched_members = [member async for member in guild.fetch_members(limit=None)]
    except (discord.Forbidden, discord.HTTPException):
        fetched_members = []

    username_matches = [member for member in fetched_members if member.name.casefold() == query_folded]
    if len(username_matches) == 1:
        return username_matches[0]
    if len(username_matches) > 1:
        raise CustomRoleError("❌ More than one member matches that username. Use their numeric user ID instead.")

    display_matches = [
        member for member in fetched_members
        if member.display_name.casefold() == query_folded
        or (getattr(member, "global_name", None) or "").casefold() == query_folded
    ]
    if len(display_matches) == 1:
        return display_matches[0]
    if len(display_matches) > 1:
        raise CustomRoleError("❌ More than one member matches that display name. Use their numeric user ID instead.")

    raise CustomRoleError(
        "❌ I couldn't find that member. Use their exact username, exact display name, numeric user ID, or mention."
    )


async def _share_role(
    guild: discord.Guild,
    owner: discord.Member,
    target: str | discord.Member,
) -> str:
    target = await _resolve_guild_member(guild, target)
    if target.bot:
        raise CustomRoleError("❌ You cannot share a custom role with a bot.")
    if target.id == owner.id:
        raise CustomRoleError("❌ You already own this custom role.")

    async with _role_mutation_lock:
        role = await _owned_role(guild, owner, ensure_position=True)
        if role is None:
            raise CustomRoleError("❌ You don't have a custom role yet. Use ,cr create first.")
        if not any(member_role.id == role.id for member_role in owner.roles):
            raise CustomRoleError("❌ Your custom role must be assigned to you before you can share it.")
        bot_member = await _bot_member_with_role_permission(guild)
        if role.managed or role.is_default() or bot_member.top_role <= role:
            raise CustomRoleError("❌ I cannot share this role because it is managed or above my highest role.")

        await _ensure_shares_loaded()
        current = set(_role_shares.get(owner.id, set()))
        if target.id in current:
            if not any(member_role.id == role.id for member_role in target.roles):
                await target.add_roles(role, reason=f"Restoring shared custom role for {target} by owner {owner.id}")
            return f"✅ {target.mention} already has access to {role.mention} ({len(current)}/{MAX_SHARED_MEMBERS} shared)."

        if len(current) >= MAX_SHARED_MEMBERS:
            raise CustomRoleError(
                f"❌ You can share your custom role with up to {MAX_SHARED_MEMBERS} other members. "
                "Unshare someone before adding another member."
            )

        role_was_added = not any(member_role.id == role.id for member_role in target.roles)
        if role_was_added:
            await target.add_roles(
                role,
                reason=f"Custom role shared by owner {owner} ({owner.id})",
            )

        current.add(target.id)
        _role_shares[owner.id] = current
        try:
            saved = await _persist_shares()
        except OSError as error:
            current.discard(target.id)
            if not current:
                _role_shares.pop(owner.id, None)
            else:
                _role_shares[owner.id] = current
            if role_was_added:
                try:
                    await target.remove_roles(role, reason="Rolling back a share that could not be saved locally")
                except (discord.Forbidden, discord.HTTPException):
                    pass
            raise CustomRoleError("❌ I couldn't save this role share, so I cancelled the change. Please try again.") from error

        response = (
            f"✅ Shared {role.mention} with {target.mention}. "
            f"You're sharing with {len(current)}/{MAX_SHARED_MEMBERS} other members."
        )
        if not saved:
            response += "\n⚠️ The share is saved locally, but GitHub sync failed."
        return response


async def _list_shares(
    guild: discord.Guild,
    owner: discord.Member,
) -> str:
    role = await _owned_role(guild, owner)
    if role is None:
        raise CustomRoleError("❌ You don't have a custom role yet. Use ,cr create first.")

    await _ensure_shares_loaded()
    member_ids = sorted(_role_shares.get(owner.id, set()))
    if not member_ids:
        return f"ℹ️ {role.mention} is not shared with anyone yet (0/{MAX_SHARED_MEMBERS})."

    mentions = [f"<@{member_id}>" for member_id in member_ids]
    return (
        f"👥 Members who can use {role.mention}:\n"
        + "\n".join(f"• {mention}" for mention in mentions)
        + f"\n\n{len(member_ids)}/{MAX_SHARED_MEMBERS} shared. Use ,cr unshare @user to remove access."
    )


async def _unshare_role(
    guild: discord.Guild,
    owner: discord.Member,
    target: str | discord.Member,
) -> str:
    target = await _resolve_guild_member(guild, target)
    if target.id == owner.id:
        raise CustomRoleError("❌ You cannot unshare yourself as the role owner.")

    async with _role_mutation_lock:
        await _ensure_registry_loaded()
        await _ensure_shares_loaded()
        current = set(_role_shares.get(owner.id, set()))
        if target.id not in current:
            raise CustomRoleError(f"❌ {target.mention} isn't on your custom role's share list.")

        role_id = _role_registry.get(owner.id)
        role = guild.get_role(role_id) if role_id is not None else None
        if role is not None:
            role = await _validate_custom_role_safety(guild, role)
            if any(member_role.id == role.id for member_role in target.roles):
                bot_member = await _bot_member_with_role_permission(guild)
                if role.managed or role.is_default() or bot_member.top_role <= role:
                    raise CustomRoleError("❌ I cannot remove access because this role is above my highest role.")
                await target.remove_roles(
                    role,
                    reason=f"Custom role unshared by owner {owner} ({owner.id})",
                )

        current.discard(target.id)
        if current:
            _role_shares[owner.id] = current
        else:
            _role_shares.pop(owner.id, None)
        try:
            saved = await _persist_shares()
        except OSError as error:
            current.add(target.id)
            _role_shares[owner.id] = current
            if role is not None:
                try:
                    await target.add_roles(role, reason="Rolling back an unshare that could not be saved")
                except (discord.Forbidden, discord.HTTPException):
                    pass
            raise CustomRoleError("❌ I couldn't save this change, so I cancelled the unshare. Please try again.") from error

        response = f"✅ Removed {target.mention} from your custom role's share list."
        if not saved:
            response += "\n⚠️ The change is saved locally, but GitHub sync failed."
        return response


async def _remove_shared_role(
    guild: discord.Guild,
    member: discord.Member,
    role: discord.Role,
) -> str:
    if role.guild.id != guild.id:
        raise CustomRoleError("❌ Choose a role from this server.")

    async with _role_mutation_lock:
        await _ensure_registry_loaded()
        await _ensure_shares_loaded()
        owner_id = next(
            (
                candidate_owner_id
                for candidate_owner_id, member_ids in _role_shares.items()
                if member.id in member_ids and _role_registry.get(candidate_owner_id) == role.id
            ),
            None,
        )
        if owner_id is None:
            raise CustomRoleError("❌ You don't have this role through a custom-role share.")

        role = await _validate_custom_role_safety(guild, role)
        role_was_removed = any(member_role.id == role.id for member_role in member.roles)
        if role_was_removed:
            bot_member = await _bot_member_with_role_permission(guild)
            if role.managed or role.is_default() or bot_member.top_role <= role:
                raise CustomRoleError("❌ I cannot remove this shared role because it is above my highest role.")
            await member.remove_roles(role, reason=f"{member} ({member.id}) left a shared custom role")

        current = set(_role_shares.get(owner_id, set()))
        current.discard(member.id)
        if current:
            _role_shares[owner_id] = current
        else:
            _role_shares.pop(owner_id, None)
        try:
            saved = await _persist_shares()
        except OSError as error:
            current.add(member.id)
            _role_shares[owner_id] = current
            if role_was_removed:
                try:
                    await member.add_roles(role, reason="Rolling back a shared-role removal that could not be saved")
                except (discord.Forbidden, discord.HTTPException):
                    pass
            raise CustomRoleError("❌ I couldn't save this change, so I cancelled the removal. Please try again.") from error

        response = f"✅ Removed your access to {role.mention}."
        if not saved:
            response += "\n⚠️ The change is saved locally, but GitHub sync failed."
        return response


async def _remove_role(
    guild: discord.Guild,
    member: discord.Member,
) -> str:
    async with _role_mutation_lock:
        role = await _owned_role(guild, member)
        if role is None:
            raise CustomRoleError("❌ You don't have a custom role to remove.")
        bot_member = await _bot_member_with_role_permission(guild)
        if role.managed or role.is_default() or bot_member.top_role <= role:
            raise CustomRoleError("❌ I cannot delete your role because it is managed or above my highest role.")
        await role.delete(reason=f"Custom role removed by {member} ({member.id})")
        _role_registry.pop(member.id, None)
        saved = await _persist_registry()
        await _ensure_shares_loaded()
        _role_shares.pop(member.id, None)
        try:
            shares_saved = await _persist_shares()
        except OSError:
            shares_saved = False
        response = "✅ Your custom role was removed."
        if not saved:
            response += "\n⚠️ The role was deleted, but the registry could not sync to GitHub."
        if not shares_saved:
            response += "\n⚠️ The role was deleted, but its share list could not sync to GitHub."
        return response


async def _send_interaction_response(
    interaction: discord.Interaction,
    message: str,
    *,
    followup: bool = False,
) -> None:
    view = _response_view(message)
    if followup or interaction.response.is_done():
        await interaction.followup.send(view=view, ephemeral=False)
    else:
        await interaction.response.send_message(view=view, ephemeral=False)


def _response_view(message: str) -> discord.ui.LayoutView:
    """Build a compact Components V2 response for custom-role commands."""
    lowered = message.lower()
    if message.startswith(("❌", "⛔")) or "failed" in lowered or "error" in lowered:
        color = discord.Colour.red()
    elif "removed" in lowered:
        color = discord.Colour.dark_grey()
    else:
        color = discord.Colour.from_rgb(212, 179, 195)

    view = discord.ui.LayoutView(timeout=None)
    container = discord.ui.Container(accent_color=color)
    content = message if len(message) <= 3_950 else message[:3_947] + "..."
    container.add_item(discord.ui.TextDisplay(content=f"## Custom Role\n{content}"))
    view.add_item(container)
    return view

async def _run_slash(
    interaction: discord.Interaction,
    operation,
    *args,
) -> None:
    auth_error = _authorization_error(interaction.guild, interaction.user)
    if auth_error:
        await _send_interaction_response(interaction, auth_error)
        return

    await interaction.response.defer(ephemeral=False)
    try:
        response = await operation(interaction.guild, interaction.user, *args)
    except CustomRoleError as error:
        response = str(error)
    except discord.Forbidden:
        response = (
            "❌ Discord denied that role action. Check that I have Manage Roles "
            "and that my highest role is above your custom role."
        )
    except discord.HTTPException as error:
        response = f"❌ Discord rejected the custom role change: {error}"
    except Exception as error:
        response = f"❌ The custom role action failed: {type(error).__name__}: {error}"
    await _send_interaction_response(interaction, response, followup=True)


custom_group = app_commands.Group(
    name="custom",
    description="Manage your personal custom role.",
)
custom_role_group = app_commands.Group(
    name="role",
    description="Create, customize, and remove your personal role.",
)


@custom_role_group.command(name="create", description="Create your own custom role.")
@app_commands.describe(
    name="Optional role name; defaults to your Discord username",
    color="Optional: color name or hex (with or without #); leave blank for no color",
    second_color="Optional named or hex second color for a gradient (requires Enhanced Role Styles)",
)
async def custom_role_create(
    interaction: discord.Interaction,
    name: str | None = None,
    color: str | None = None,
    second_color: str | None = None,
):
    primary = _parse_color(color) if color else None
    secondary = _parse_color(second_color) if second_color else None
    if (color and primary is None) or (second_color and secondary is None):
        await _send_interaction_response(
            interaction,
            "❌ Invalid color. Use a hex color like d4b3c3 or #d4b3c3, or a supported color name.",
        )
        return
    if secondary is not None and primary is None:
        await _send_interaction_response(
            interaction,
            "❌ Choose a primary color before adding a second gradient color.",
        )
        return
    await _run_slash(interaction, _create_role, name, primary, secondary)


@custom_role_group.command(name="color", description="Change your custom role's color.")
@app_commands.describe(
    color="Color name such as red or dark blue, or hex such as #FF00FF",
    second_color="Optional named or hex second color for a gradient",
)
async def custom_role_color(
    interaction: discord.Interaction,
    color: str,
    second_color: str | None = None,
):
    primary = _parse_color(color)
    secondary = _parse_color(second_color) if second_color else None
    if primary is None or (second_color and secondary is None):
        await _send_interaction_response(
            interaction,
            "❌ Invalid color. Use a hex color such as d4b3c3 or #d4b3c3, or a supported color name.",
        )
        return
    await _run_slash(interaction, _change_color, primary, secondary)


@custom_role_group.command(name="random", description="Give your custom role a random solid color.")
async def custom_role_random(interaction: discord.Interaction):
    await _run_slash(interaction, _randomize_color)


@custom_role_group.command(name="rename", description="Rename your custom role.")
@app_commands.describe(name="The new name for your role")
async def custom_role_rename(interaction: discord.Interaction, name: str):
    await _run_slash(interaction, _rename_role, name)


@custom_role_group.command(name="icon", description="Set your custom role's icon from an emoji or image URL.")
@app_commands.describe(icon="Unicode emoji, custom emoji from this server, or direct HTTPS PNG/JPEG URL")
async def custom_role_icon(interaction: discord.Interaction, icon: str):
    await _run_slash(interaction, _set_icon, icon)


@custom_role_group.command(name="remove", description="Delete your custom role.")
async def custom_role_remove(interaction: discord.Interaction):
    await _run_slash(interaction, _remove_role)


@custom_role_group.command(name="share", description="Share your custom role or list who can use it.")
@app_commands.describe(target="Exact username, display name, numeric user ID, or mention; leave blank to list shares")
async def custom_role_share(
    interaction: discord.Interaction,
    target: str | None = None,
):
    if target is None:
        await _run_slash(interaction, _list_shares)
    else:
        await _run_slash(interaction, _share_role, target)


@custom_role_group.command(name="unshare", description="Remove a member's access to your custom role.")
@app_commands.describe(target="Exact username, display name, numeric user ID, or mention")
async def custom_role_unshare(interaction: discord.Interaction, target: str):
    await _run_slash(interaction, _unshare_role, target)


custom_group.add_command(custom_role_group)
bot_module.tree.add_command(custom_group)


async def handle_prefix(message: discord.Message) -> bool:
    """Handle ,custom role commands. Returns True when the message was a command."""
    if message.guild is None or message.author.bot:
        return False

    content = message.content.strip()
    if not content.startswith(","):
        return False

    try:
        parts = shlex.split(content)
    except ValueError:
        if content.lower().startswith((",custom role", ",customrole", ",cr")):
            await message.reply(
                "❌ I couldn't parse those arguments. Put quotes around a role name with special characters.",
                mention_author=False,
            )
            return True
        return False

    if not parts:
        return False

    command = parts[0].lower()
    if command == ",custom":
        if len(parts) < 2 or parts[1].lower() != "role":
            return False
        action_index = 2
    elif command in {",customrole", ",cr"}:
        action_index = 1
    else:
        return False

    action = parts[action_index].lower() if len(parts) > action_index else ""
    # Let any member remove a role that was shared with them, matching Bleed's
    # self-service share removal. This path can only remove the caller's own access;
    # sharing, listing, and revoking access for other users remain staff-gated.
    is_self_removal = (
        action == "share"
        and len(parts) > action_index + 1
        and parts[action_index + 1].lower() == "remove"
    )
    if is_self_removal:
        if message.guild.id != bot_module.MAIN_SERVER:
            await message.reply(
                "❌ Custom roles can only be managed in the main server.",
                mention_author=False,
            )
            return True
    else:
        auth_error = _authorization_error(message.guild, message.author)
        if auth_error:
            await message.reply(auth_error, mention_author=False)
            return True

    if action in {"create", "color"}:
        color_start = action_index + 1
        primary, primary_words = _parse_color_prefix(parts, color_start)
        rest = parts[color_start + primary_words:] if primary is not None else parts[color_start:]

        if action == "create":
            secondary = None
            # Optional colors come first when recognized; any remaining words
            # become a custom role name. With no name, use the author's username.
            if primary is not None and len(rest) >= 2:
                possible_secondary, secondary_words = _parse_color_prefix(rest, 0)
                if possible_secondary is not None and len(rest) > secondary_words:
                    secondary = possible_secondary
                    rest = rest[secondary_words:]

            # If no custom name was provided, use the command author's username.
            name = " ".join(rest).strip() or message.author.name
            if secondary is not None and primary is None:
                await message.reply(
                    "❌ Choose a primary color before adding a second gradient color.",
                    mention_author=False,
                )
                return True
            operation = _create_role
            args = (name, primary, secondary)
        else:
            if primary is None:
                await message.reply(
                    "❌ Please provide a color. Use d4b3c3, #d4b3c3, red, or dark blue.",
                    mention_author=False,
                )
                return True
            secondary = None
            if rest:
                secondary, secondary_words = _parse_color_prefix(rest, 0)
                if secondary is None or secondary_words != len(rest):
                    await message.reply(
                        "Usage: ,cr color <color> [second-color] (hex values may be entered with or without #)",
                        mention_author=False,
                    )
                    return True
            operation = _change_color
            args = (primary, secondary)

    elif action == "random":
        operation = _randomize_color
        args = ()
    elif action == "rename":
        name = " ".join(parts[action_index + 1:]).strip()
        if not name:
            await message.reply(
                "Usage: ,custom role rename <new name>",
                mention_author=False,
            )
            return True
        operation = _rename_role
        args = (name,)
    elif action == "icon":
        icon_parts = parts[action_index + 1:]
        if len(icon_parts) != 1:
            await message.reply(
                "Usage: ,cr icon <emoji-or-direct-https-image-url>",
                mention_author=False,
            )
            return True
        operation = _set_icon
        args = (icon_parts[0],)
    elif action == "share":
        subaction = parts[action_index + 1].lower() if len(parts) > action_index + 1 else ""
        if subaction == "list":
            if len(parts) != action_index + 2:
                await message.reply("Usage: ,cr share [username or user ID] or ,cr share list", mention_author=False)
                return True
            operation = _list_shares
            args = ()
        elif subaction == "remove":
            if len(message.role_mentions) != 1 or len(message.mentions) != 0 or len(parts) != action_index + 3:
                await message.reply("Usage: ,cr share remove @role", mention_author=False)
                return True
            operation = _remove_shared_role
            args = (message.role_mentions[0],)
        elif len(parts) == action_index + 1:
            operation = _list_shares
            args = ()
        else:
            raw_target = " ".join(parts[action_index + 1:])
            operation = _share_role
            args = (raw_target,)
    elif action == "unshare":
        if len(parts) < action_index + 2:
            await message.reply("Usage: ,cr unshare <username or user ID>", mention_author=False)
            return True
        operation = _unshare_role
        args = (" ".join(parts[action_index + 1:]),)
    elif action == "remove":
        operation = _remove_role
        args = ()
    elif action in {"", "help"}:
        help_text = (
            "## Commands\n"
            "`,cr create [name]` — create your role\n"
            "`,cr color <name or #HEX>` — change its color\n"
            "`,cr random` — choose a random color\n"
            "`,cr rename <name>` — rename your role\n"
            "`,cr icon <emoji or image URL>` — set its icon\n"
            "`,cr remove` — delete your role\n\n"
            "## Sharing\n"
            "`,cr share <username or user ID>` — share your role\n"
            "`,cr share` — list members with access\n"
            "`,cr unshare <username or user ID>` — revoke access\n"
            "`,cr share remove @role` — leave a shared role\n\n"
            "Colors accept names (including multi-word names) or hex, e.g. `#FF00FF`. "
            "You can share with up to 3 members."
        )
        await message.reply(view=_response_view(help_text), mention_author=False)
        return True
    else:
        await message.reply(
            view=_response_view("Unknown command. Use `,cr help` to see the custom-role commands."),
            mention_author=False,
        )
        return True

    try:
        response = await operation(message.guild, message.author, *args)
    except CustomRoleError as error:
        response = str(error)
    except discord.Forbidden:
        response = (
            "❌ Discord denied that role action. Check that I have Manage Roles "
            "and that my highest role is above your custom role."
        )
    except discord.HTTPException as error:
        response = f"❌ Discord rejected the custom role change: {error}"
    except Exception as error:
        response = f"❌ The custom role action failed: {type(error).__name__}: {error}"

    await message.reply(view=_response_view(response), mention_author=False)
    return True
