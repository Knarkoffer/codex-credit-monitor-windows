import base64
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from codex_credit_monitor_windows.domain import UsageMetric
from codex_credit_monitor_windows.usage import (
    Credentials,
    CredentialsUnavailableError,
    UsageError,
    decode_usage,
    fetch_usage,
    read_credentials,
)


class UsageDecoderTests(TestCase):
    def setUp(self):
        self.now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        self.credentials = Credentials(
            "secret", "workspace", "user", self.now + timedelta(hours=1)
        )

    def test_decodes_numeric_strings_and_fallback_identity(self):
        payload = {
            "rate_limit": {
                "individual_limit": {
                    "limit": "100.25",
                    "used": "12.5",
                    "reset_at": "2025-02-01T00:00:00Z",
                }
            }
        }
        result = decode_usage(json.dumps(payload).encode(), self.now, self.credentials)
        self.assertEqual(result.plan_label, "Unknown")
        (result,) = result.observations
        self.assertEqual(str(result.limit), "100.25")
        self.assertEqual(result.workspace_id, "workspace")
        self.assertEqual(result.metric, UsageMetric.CREDITS)

    def test_personal_plan_tracks_both_rate_limit_windows(self):
        payload = {
            "plan_type": "plus",
            "rate_limit": {
                "primary_window": {
                    "used_percent": 3,
                    "limit_window_seconds": 5 * 60 * 60,
                    "reset_at": 1735707600,
                },
                "secondary_window": {
                    "used_percent": 8,
                    "limit_window_seconds": 7 * 24 * 60 * 60,
                    "reset_at": 1736294400,
                },
            },
        }
        result = decode_usage(json.dumps(payload).encode(), self.now, self.credentials)
        self.assertEqual(result.plan_label, "Plus")
        short, result = result.observations
        self.assertEqual(short.used, 3)
        self.assertEqual(short.reset_at - short.window_start, timedelta(hours=5))
        self.assertEqual(result.metric, UsageMetric.PLAN_USAGE)
        self.assertEqual(result.used, 8)
        self.assertEqual(result.limit, 100)
        self.assertEqual(result.reset_at - result.window_start, timedelta(days=7))

    def test_token_plan_hint_prefers_personal_window_when_both_metrics_exist(self):
        credentials = Credentials(
            "secret",
            "workspace",
            "user",
            self.now + timedelta(hours=1),
            "pro",
        )
        payload = {
            "rate_limit": {
                "primary_window": {
                    "used_percent": 12,
                    "limit_window_seconds": 604800,
                    "reset_at": 1736294400,
                }
            },
            "spend_control": {
                "individual_limit": {
                    "limit": 1000,
                    "used": 100,
                    "reset_at": 1738368000,
                }
            },
        }
        result = decode_usage(json.dumps(payload).encode(), self.now, credentials)
        self.assertEqual(result.plan_label, "Pro")
        (result,) = result.observations
        self.assertEqual(result.metric, UsageMetric.PLAN_USAGE)
        self.assertEqual(result.used, 12)

    def test_enterprise_plan_keeps_individual_credit_limit(self):
        payload = {
            "plan_type": "enterprise_cbp_usage_based",
            "rate_limit": {
                "secondary_window": {
                    "used_percent": 8,
                    "limit_window_seconds": 604800,
                    "reset_at": 1736294400,
                }
            },
            "spend_control": {
                "individual_limit": {
                    "limit": 25000,
                    "used": 8000,
                    "reset_at": 1738368000,
                }
            },
        }
        credentials = Credentials(
            "secret",
            "workspace",
            "user",
            self.now + timedelta(hours=1),
            "plus",
        )
        result = decode_usage(json.dumps(payload).encode(), self.now, credentials)
        self.assertEqual(result.plan_label, "Enterprise")
        (result,) = result.observations
        self.assertEqual(result.metric, UsageMetric.CREDITS)
        self.assertEqual(result.used, 8000)

    def test_plan_selects_native_amounts_or_percentages_after_switching_accounts(self):
        payload = {
            "rate_limit": {
                "secondary_window": {
                    "used_percent": 18,
                    "limit_window_seconds": 604800,
                    "reset_at": 1736294400,
                }
            },
            "individual_limit": {
                "limit": "400",
                "used": "12.3456",
                "reset_at": 1738368000,
            },
        }
        cases = (
            ("ENT26", "plus", UsageMetric.USD),
            (None, "ent26", UsageMetric.USD),
            ("business", "ent26", UsageMetric.PLAN_USAGE),
            ("enterprise", "ent26", UsageMetric.CREDITS),
            ("enterprise_cbp_usage_based", "ent26", UsageMetric.CREDITS),
            ("plus", "ent26", UsageMetric.PLAN_USAGE),
            ("pro", "ent26", UsageMetric.PLAN_USAGE),
            ("prolite", "ent26", UsageMetric.PLAN_USAGE),
            ("promax", "ent26", UsageMetric.PLAN_USAGE),
        )
        for plan, hint, metric in cases:
            with self.subTest(plan=plan, hint=hint):
                result = decode_usage(
                    json.dumps({**payload, "planType": plan}).encode(),
                    self.now,
                    replace(self.credentials, plan_type=hint),
                )
                (result,) = result.observations
                self.assertEqual(result.metric, metric)
                expected = (
                    (18, 100)
                    if metric is UsageMetric.PLAN_USAGE
                    else (Decimal("12.3456"), 400)
                )
                self.assertEqual((result.used, result.limit), expected)

    def test_explicit_limit_unit_takes_precedence_over_plan_hint(self):
        for hint, field, unit, expected in (
            ("enterprise", "currency", "USD", UsageMetric.USD),
            ("ent26", "unit", "credits", UsageMetric.CREDITS),
        ):
            with self.subTest(hint=hint):
                limit = {"limit": 400, "used": 25, "reset_at": 1738368000, field: unit}
                result = decode_usage(
                    json.dumps({"individual_limit": limit}).encode(),
                    self.now,
                    replace(self.credentials, plan_type=hint),
                )
                (result,) = result.observations
                self.assertEqual(result.metric, expected)

    def test_ent26_with_only_a_rate_window_still_shows_percentages(self):
        window = {
            "used_percent": 12,
            "limit_window_seconds": 3600,
            "reset_at": 1735693200,
        }
        payload = {"plan_type": "ent26", "rate_limit": {"primary_window": window}}
        result = decode_usage(json.dumps(payload).encode(), self.now, self.credentials)
        self.assertEqual(result.plan_label, "Enterprise")
        (result,) = result.observations
        self.assertEqual(result.metric, UsageMetric.PLAN_USAGE)

    def test_reads_plan_type_from_the_id_token(self):
        access_token = _token(
            {
                "exp": (self.now + timedelta(hours=1)).timestamp(),
                "https://api.openai.com/auth": {
                    "chatgpt_account_id": "workspace",
                    "chatgpt_user_id": "user",
                },
            }
        )
        id_token = _token(
            {
                "https://api.openai.com/auth": {
                    "chatgpt_plan_type": "plus",
                }
            }
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "auth.json"
            path.write_text(
                json.dumps(
                    {
                        "tokens": {
                            "access_token": access_token,
                            "id_token": id_token,
                        }
                    }
                ),
                encoding="utf-8",
            )
            credentials = read_credentials(path=path)
        self.assertEqual(credentials.plan_type, "plus")

    @patch(
        "codex_credit_monitor_windows.usage.distribution_is_running",
        return_value=False,
    )
    @patch("codex_credit_monitor_windows.usage.os.name", "nt")
    def test_stopped_configured_wsl_distribution_has_specific_error(
        self, _running_state
    ):
        with self.assertRaises(CredentialsUnavailableError) as caught:
            read_credentials(wsl_distro="Ubuntu-24.04")

        self.assertEqual(
            str(caught.exception),
            "Selected WSL distribution 'Ubuntu-24.04' is not started yet, "
            "cannot access token.",
        )

    def test_missing_auth_file_has_retryable_error(self):
        with TemporaryDirectory() as directory:
            with self.assertRaises(CredentialsUnavailableError):
                read_credentials(path=Path(directory) / "auth.json")

    def test_unreadable_auth_file_has_retryable_error(self):
        with patch.object(Path, "read_text", side_effect=PermissionError):
            with self.assertRaises(CredentialsUnavailableError):
                read_credentials(path=Path("auth.json"))

    def test_rejects_partial_response_without_exposing_body(self):
        secret = "private-value-that-must-not-appear"
        with self.assertRaises(UsageError) as caught:
            decode_usage(
                json.dumps({"message": secret}).encode(), self.now, self.credentials
            )
        self.assertNotIn(secret, str(caught.exception))

    def test_expired_token_does_not_use_the_network(self):
        with self.assertRaisesRegex(UsageError, "codex login"):
            fetch_usage(
                Credentials(
                    "secret", "workspace", "user", self.now - timedelta(seconds=1)
                ),
                self.now,
            )

    def test_expired_wsl_token_explains_how_to_renew_it(self):
        with self.assertRaisesRegex(
            UsageError,
            "Start Codex in that WSL distribution to renew it",
        ) as caught:
            fetch_usage(
                Credentials(
                    "secret",
                    "workspace",
                    "user",
                    self.now - timedelta(seconds=1),
                    wsl_distro="Ubuntu-24.04",
                ),
                self.now,
            )
        self.assertIn("Ubuntu-24.04", str(caught.exception))


def _token(payload):
    encoded = (
        base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    )
    return f"header.{encoded}.signature"
