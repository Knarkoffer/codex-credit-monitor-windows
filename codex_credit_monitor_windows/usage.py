from __future__ import annotations

import base64
import json
import os
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .domain import Observation, UsageMetric
from .wsl import distribution_is_running


USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
AUTH_CLAIM = "https://api.openai.com/auth"
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
)
RATE_WINDOW_PLANS = frozenset(
    {
        "free",
        "go",
        "plus",
        "pro",
        "prolite",
        "pro_lite",
        "promax",
        "pro_max",
        "team",
        "business",
        "self_serve_business_prolite",
        "self_serve_business_pro_lite",
    }
)


class UsageError(RuntimeError):
    pass


class CredentialsUnavailableError(UsageError):
    pass


@dataclass(frozen=True)
class Credentials:
    access_token: str
    account_id: str | None
    user_id: str | None
    expires_at: datetime | None
    plan_type: str | None = None
    wsl_distro: str | None = None


def read_credentials(
    wsl_distro: str | None = None, path: Path | None = None
) -> Credentials:
    """Read only an existing Codex login; never use its refresh token."""
    try:
        if path is not None:
            source = path.read_text(encoding="utf-8")
        else:
            source = _read_auth_file(wsl_distro)
        root = json.loads(source)
        tokens = root["tokens"]
        access_token = tokens.get("access_token") or tokens.get("accessToken")
        if not isinstance(access_token, str) or not access_token:
            raise KeyError("access token")
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
    ) as error:
        raise CredentialsUnavailableError(
            "Codex OAuth credentials were not found or could not be read."
        ) from error
    access_claims, id_claims = (
        _jwt_payload(access_token) or {},
        _jwt_payload(tokens.get("id_token") or tokens.get("idToken") or "") or {},
    )
    access_auth = access_claims.get(AUTH_CLAIM) or {}
    id_auth = id_claims.get(AUTH_CLAIM) or {}
    auth = {**id_auth, **access_auth}
    account_id = (
        tokens.get("account_id")
        or tokens.get("accountId")
        or auth.get("chatgpt_account_id")
    )
    user_id = auth.get("chatgpt_user_id") or auth.get("user_id") or id_claims.get("sub")
    plan_type = id_auth.get("chatgpt_plan_type") or access_auth.get("chatgpt_plan_type")
    expires = access_claims.get("exp")
    expires_at = (
        datetime.fromtimestamp(float(expires), timezone.utc)
        if isinstance(expires, (int, float))
        else None
    )
    return Credentials(
        access_token,
        _string(account_id),
        _string(user_id),
        expires_at,
        _string(plan_type),
        wsl_distro,
    )


def _read_auth_file(wsl_distro: str | None) -> str:
    override = os.environ.get("CODEX_CREDIT_MONITOR_AUTH_PATH")
    if override:
        return Path(override).read_text(encoding="utf-8")
    if os.name != "nt":
        return (Path.home() / ".codex" / "auth.json").read_text(encoding="utf-8")
    distro = wsl_distro or os.environ.get("CODEX_CREDIT_MONITOR_WSL_DISTRO")
    if distro:
        if distribution_is_running(distro) is False:
            raise CredentialsUnavailableError(
                f"Selected WSL distribution '{distro}' is not started yet, "
                "cannot access token."
            )
        return _read_wsl_auth_file(distro)
    native_path = (
        Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".codex" / "auth.json"
    )
    if native_path.is_file():
        return native_path.read_text(encoding="utf-8")
    return _read_wsl_auth_file(None)


def _read_wsl_auth_file(distro: str | None) -> str:
    command = (
        ["wsl.exe"]
        + (["-d", distro] if distro else [])
        + ["--", "sh", "-lc", 'cat "$HOME/.codex/auth.json"']
    )
    completed = subprocess.run(
        command, check=True, capture_output=True, text=True, timeout=10
    )
    return completed.stdout


@dataclass(frozen=True)
class UsageSnapshot:
    plan_type: str
    observations: tuple[Observation, ...]

    @property
    def plan_label(self) -> str:
        if self.plan_type == "ent26" or self.plan_type.startswith("enterprise"):
            return "Enterprise"
        return self.plan_type.replace("_", " ").title() or "Unknown"


def fetch_usage(credentials: Credentials, now: datetime | None = None) -> UsageSnapshot:
    observed_at = now or datetime.now(timezone.utc)
    if credentials.expires_at is None:
        raise UsageError(
            "The Codex OAuth token has no usable expiration time. Run `codex login`, then refresh this monitor."
        )
    if credentials.expires_at <= observed_at:
        if credentials.wsl_distro:
            raise UsageError(
                "The stored Codex OAuth token for WSL distribution "
                f"'{credentials.wsl_distro}' has expired. Start Codex in that "
                "WSL distribution to renew it, then refresh this monitor."
            )
        raise UsageError(
            "The Codex OAuth token has expired. Run `codex login`, then refresh this monitor."
        )
    request = urllib.request.Request(
        USAGE_URL,
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {credentials.access_token}",
            "User-Agent": BROWSER_USER_AGENT,
        },
        method="GET",
    )
    if credentials.account_id:
        request.add_header("ChatGPT-Account-Id", credentials.account_id)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            if not 200 <= response.status < 300:
                raise UsageError(f"The usage service returned HTTP {response.status}.")
            data = response.read()
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise UsageError(
                "The usage service rejected the current OAuth credentials."
            ) from error
        if error.code == 402:
            raise UsageError(
                "The selected ChatGPT account is not currently eligible for Codex usage data (HTTP 402). Check its Codex plan or allowance, then run `codex login` in WSL if you need to select a different account."
            ) from error
        raise UsageError(f"The usage service returned HTTP {error.code}.") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise UsageError("The usage service could not be reached.") from error
    return decode_usage(data, observed_at, credentials)


def decode_usage(
    data: bytes, observed_at: datetime, credentials: Credentials
) -> UsageSnapshot:
    try:
        root = json.loads(data)
        if not isinstance(root, dict):
            raise ValueError
    except (ValueError, TypeError, json.JSONDecodeError) as error:
        raise UsageError("The usage service did not return a JSON object.") from error
    user_id, account_id = (
        _string(root.get("user_id")) or credentials.user_id,
        _string(root.get("account_id")) or credentials.account_id,
    )
    plan_type = (
        _string(_get(root, "plan_type", "planType"))
        or _string(credentials.plan_type)
        or ""
    ).lower()
    node = _limit_node(root)
    windows = _rate_windows(root)
    if not user_id or not account_id:
        raise UsageError("The usage response did not identify a user and workspace.")
    if node is None and not windows:
        raise UsageError(
            "The usage response did not contain a supported spending limit or rate-limit window."
        )
    try:
        if windows and (node is None or plan_type in RATE_WINDOW_PLANS):
            readings = []
            for seconds, window in sorted(windows.items()):
                reset = _timestamp(_get(window, "reset_at", "resets_at", "resetsAt"))
                readings.append(
                    Observation(
                        user_id,
                        account_id,
                        Decimal(100),
                        _decimal(_get(window, "used_percent", "usedPercent")),
                        reset,
                        observed_at,
                        reset - timedelta(seconds=float(seconds)),
                        UsageMetric.PLAN_USAGE,
                    )
                )
            return UsageSnapshot(plan_type, tuple(readings))
        assert node is not None
        allocation = Observation(
            user_id,
            account_id,
            _decimal(node.get("limit")),
            _decimal(node.get("used")),
            _timestamp(_get(node, "reset_at", "resets_at", "resetsAt")),
            observed_at,
            metric=_limit_metric(node, plan_type),
        )
        return UsageSnapshot(plan_type, (allocation,))
    except (ValueError, TypeError, InvalidOperation) as error:
        raise UsageError(
            "The usage response contained incomplete or invalid usage values."
        ) from error


def _limit_metric(node: dict[str, Any], plan_type: str) -> UsageMetric:
    """Keep the supplied amounts in their native unit. Older plans use credits."""
    unit = _string(node.get("unit")) or _string(node.get("currency"))
    if unit and unit.lower() in ("usd", "credits"):
        return UsageMetric(unit.lower())
    return UsageMetric.USD if plan_type == "ent26" else UsageMetric.CREDITS


def _limit_node(root: dict[str, Any]) -> dict[str, Any] | None:
    for container in (root, root.get("rate_limit"), root.get("spend_control")):
        if isinstance(container, dict):
            for key in ("individual_limit", "individualLimit"):
                if isinstance(container.get(key), dict):
                    return container[key]
    return None


def _rate_windows(root: dict[str, Any]) -> dict[Decimal, dict[str, Any]]:
    rate_limit = root.get("rate_limit")
    windows = {}
    if isinstance(rate_limit, dict):
        for keys in (
            ("primary_window", "primaryWindow"),
            ("secondary_window", "secondaryWindow"),
        ):
            node = _get(rate_limit, *keys)
            if (
                isinstance(node, dict)
                and (seconds := _window_seconds(node)) is not None
            ):
                windows[seconds] = node
    return windows


def _window_seconds(node: dict[str, Any]) -> Decimal | None:
    try:
        return _positive_decimal(
            _get(node, "limit_window_seconds", "limitWindowSeconds")
        )
    except (ValueError, TypeError, InvalidOperation):
        return None


def _positive_decimal(value: Any) -> Decimal:
    result = _decimal(value)
    if result <= 0:
        raise ValueError
    return result


def _get(node: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in node:
            return node[key]
    return None


def _decimal(value: Any) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise ValueError
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError
    return result


def _timestamp(value: Any) -> datetime:
    if isinstance(value, bool) or value is None:
        raise ValueError
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), timezone.utc)
    try:
        return datetime.fromtimestamp(float(str(value).strip()), timezone.utc)
    except ValueError:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(timezone.utc)


def _jwt_payload(token: str) -> dict[str, Any] | None:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        decoded = json.loads(base64.urlsafe_b64decode(payload))
        return decoded if isinstance(decoded, dict) else None
    except (IndexError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _string(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None
