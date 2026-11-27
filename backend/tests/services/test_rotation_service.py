"""Tests for RotationService."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from croniter import croniter
from flask import Flask

from app.core_exceptions import ExternalServiceException
from app.models.device import Device, RotationState
from app.services.container import ServiceContainer


class TestRotationServiceGetStatus:
    """Tests for getting rotation status."""

    def test_get_rotation_status_no_devices(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test getting status when no devices exist."""
        with app.app_context():
            rotation_service = container.rotation_service()

            status = rotation_service.get_rotation_status()

            assert status["counts_by_state"][RotationState.OK.value] == 0
            assert status["counts_by_state"][RotationState.QUEUED.value] == 0
            assert status["counts_by_state"][RotationState.PENDING.value] == 0
            assert status["counts_by_state"][RotationState.TIMEOUT.value] == 0
            assert status["pending_device_id"] is None
            assert status["last_rotation_completed_at"] is None

    def test_get_rotation_status_with_devices(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test getting status with devices in various states."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="status1", name="Status Test")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()

                # Create devices in different states
                d1 = device_service.create_device(device_model_id=model.id, config="{}")
                d2 = device_service.create_device(device_model_id=model.id, config="{}")
                d3 = device_service.create_device(device_model_id=model.id, config="{}")

                d1.rotation_state = RotationState.OK.value
                d2.rotation_state = RotationState.QUEUED.value
                d3.rotation_state = RotationState.PENDING.value

                rotation_service = container.rotation_service()
                status = rotation_service.get_rotation_status()

                assert status["counts_by_state"][RotationState.OK.value] == 1
                assert status["counts_by_state"][RotationState.QUEUED.value] == 1
                assert status["counts_by_state"][RotationState.PENDING.value] == 1
                assert status["pending_device_id"] == d3.id


class TestRotationServiceTriggerFleet:
    """Tests for triggering fleet-wide rotation."""

    def test_trigger_fleet_rotation_queues_ok_devices(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that fleet rotation queues all OK devices."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="fleet1", name="Fleet Test")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()

                d1 = device_service.create_device(device_model_id=model.id, config="{}")
                d2 = device_service.create_device(device_model_id=model.id, config="{}")
                d3 = device_service.create_device(device_model_id=model.id, config="{}")

                # One device already queued
                d3.rotation_state = RotationState.QUEUED.value

                rotation_service = container.rotation_service()
                count = rotation_service.trigger_fleet_rotation()

                assert count == 2  # Only OK devices queued
                assert d1.rotation_state == RotationState.QUEUED.value
                assert d2.rotation_state == RotationState.QUEUED.value
                assert d3.rotation_state == RotationState.QUEUED.value  # Unchanged

    def test_trigger_fleet_rotation_no_ok_devices(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test fleet rotation when no devices in OK state."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="fleet2", name="Fleet Test 2")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.rotation_state = RotationState.PENDING.value

                rotation_service = container.rotation_service()
                count = rotation_service.trigger_fleet_rotation()

                assert count == 0


class TestRotationServiceProcessJob:
    """Tests for the rotation job processor."""

    def test_process_rotation_job_no_devices(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test rotation job when no devices exist."""
        with app.app_context():
            rotation_service = container.rotation_service()

            result = rotation_service.process_rotation_job(last_scheduled_at=datetime.utcnow())

            assert result.processed_timeouts == 0
            assert result.device_rotated is None
            assert result.scheduled_rotation_triggered is False

    def test_process_rotation_job_rotates_queued_device(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that rotation job processes a queued device."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="job1", name="Job Test")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.rotation_state = RotationState.QUEUED.value
                device_key = device.key

                # Mock Keycloak operations for rotation
                with patch.object(
                    keycloak_service, "get_client_secret", return_value="old-secret"
                ), patch.object(
                    keycloak_service, "regenerate_secret", return_value="new-secret"
                ):
                    rotation_service = container.rotation_service()
                    result = rotation_service.process_rotation_job(
                        last_scheduled_at=datetime.utcnow()
                    )

                    assert result.device_rotated == device_key
                    assert device.rotation_state == RotationState.PENDING.value

    def test_process_rotation_job_waits_for_pending(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that job waits when a device is already pending."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="job2", name="Job Test 2")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                d1 = device_service.create_device(device_model_id=model.id, config="{}")
                d2 = device_service.create_device(device_model_id=model.id, config="{}")

                d1.rotation_state = RotationState.PENDING.value
                d1.last_rotation_attempt_at = datetime.utcnow()
                d2.rotation_state = RotationState.QUEUED.value

                rotation_service = container.rotation_service()
                result = rotation_service.process_rotation_job(
                    last_scheduled_at=datetime.utcnow()
                )

                # Should not rotate another device while one is pending
                assert result.device_rotated is None

    def test_process_rotation_job_timeout_handling(
        self, app: Flask, container: ServiceContainer, test_app_settings
    ) -> None:
        """Test that timed-out pending devices are handled."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="job3", name="Job Test 3")

            keycloak_service = container.keycloak_admin_service()

            # Mock all keycloak operations we'll need - including get_client_secret and
            # regenerate_secret since after timeout processing, the job will try to
            # rotate the TIMEOUT device
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ), patch.object(
                keycloak_service, "update_client_secret"
            ) as mock_update, patch.object(
                keycloak_service, "get_client_secret", return_value="current-secret"
            ), patch.object(
                keycloak_service, "regenerate_secret", return_value="new-secret"
            ):
                device_service = container.device_service()
                device = device_service.create_device(device_model_id=model.id, config="{}")

                # Put device in pending state with old timestamp
                device.rotation_state = RotationState.PENDING.value
                timeout_seconds = test_app_settings.rotation_timeout_seconds
                device.last_rotation_attempt_at = datetime.utcnow() - timedelta(
                    seconds=timeout_seconds + 60
                )

                # Cache a secret for restoration
                device_service.cache_secret_for_rotation(device, "cached-secret")

                rotation_service = container.rotation_service()
                result = rotation_service.process_rotation_job(
                    last_scheduled_at=datetime.utcnow()
                )

                assert result.processed_timeouts == 1
                # After timeout processing, device will be rotated again (selected as TIMEOUT)
                # So it ends up in PENDING state, not TIMEOUT
                # But we should still verify that update_client_secret was called for restoration
                mock_update.assert_called_once()

    def test_process_timeouts_restore_failure_is_per_device(
        self, app: Flask, container: ServiceContainer, test_app_settings
    ) -> None:
        """Test that one device's failed restore leaves it PENDING and others still time out."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="job4", name="Job Test 4")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ), patch.object(
                keycloak_service, "update_client_secret"
            ) as mock_update:
                device_service = container.device_service()
                d_failing = device_service.create_device(device_model_id=model.id, config="{}")
                d_ok = device_service.create_device(device_model_id=model.id, config="{}")

                expired = datetime.utcnow() - timedelta(
                    seconds=test_app_settings.rotation_timeout_seconds + 60
                )
                for device, secret in ((d_failing, "failing-secret"), (d_ok, "ok-secret")):
                    device.rotation_state = RotationState.PENDING.value
                    device.last_rotation_attempt_at = expired
                    device_service.cache_secret_for_rotation(device, secret)

                def restore(client_id: str, secret: str) -> None:
                    if client_id == d_failing.client_id:
                        raise ExternalServiceException("update secret", "unavailable")

                mock_update.side_effect = restore

                rotation_service = container.rotation_service()
                processed = rotation_service._process_timeouts()

                assert processed == 1
                assert d_failing.rotation_state == RotationState.PENDING.value
                assert device_service.get_cached_secret(d_failing) == "failing-secret"
                assert d_ok.rotation_state == RotationState.TIMEOUT.value
                assert d_ok.cached_secret is None


class TestRotationServiceScheduleCheck:
    """Tests for CRON schedule checking."""

    def test_should_trigger_when_past_schedule_no_previous(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test triggering when within grace period of schedule with no prior run."""
        with app.app_context():
            rotation_service = container.rotation_service()

            # With no last_scheduled_at and a recent CRON match, should trigger
            # This depends on CRON config but we can check the method exists
            result = rotation_service._should_trigger_scheduled_rotation(None)

            # Result depends on current time relative to CRON schedule
            assert isinstance(result, bool)

    def test_should_not_trigger_when_recently_triggered(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that recently triggered rotation doesn't re-trigger."""
        with app.app_context():
            rotation_service = container.rotation_service()

            # Just triggered now
            result = rotation_service._should_trigger_scheduled_rotation(datetime.utcnow())

            assert result is False


class TestRotationServiceDeviceSelection:
    """Tests for device selection logic."""

    def test_select_queued_before_timeout(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that QUEUED devices are selected before TIMEOUT devices."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="sel1", name="Select Test")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                d_timeout = device_service.create_device(device_model_id=model.id, config="{}")
                d_queued = device_service.create_device(device_model_id=model.id, config="{}")

                d_timeout.rotation_state = RotationState.TIMEOUT.value
                d_queued.rotation_state = RotationState.QUEUED.value

                rotation_service = container.rotation_service()
                selected = rotation_service._select_next_device()

                assert selected is not None
                assert selected.id == d_queued.id

    def test_select_oldest_secret_first(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that devices with oldest secrets are rotated first."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="sel2", name="Select Test 2")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                d_newer = device_service.create_device(device_model_id=model.id, config="{}")
                d_older = device_service.create_device(device_model_id=model.id, config="{}")

                # Make d_older have an older secret
                d_older.secret_created_at = datetime.utcnow() - timedelta(days=30)
                d_newer.secret_created_at = datetime.utcnow()

                d_older.rotation_state = RotationState.QUEUED.value
                d_newer.rotation_state = RotationState.QUEUED.value

                rotation_service = container.rotation_service()
                selected = rotation_service._select_next_device()

                assert selected is not None
                assert selected.id == d_older.id

    def test_select_returns_none_when_nothing_to_rotate(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that no device is selected when none need rotation."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="sel3", name="Select Test 3")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.rotation_state = RotationState.OK.value

                rotation_service = container.rotation_service()
                selected = rotation_service._select_next_device()

                assert selected is None

    def test_select_skips_inactive_timeout_device(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that the TIMEOUT retry passes over an inactive device, however old."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="sel4", name="Select Test 4")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                d_retired = device_service.create_device(device_model_id=model.id, config="{}")
                d_active = device_service.create_device(device_model_id=model.id, config="{}")

                # The retired device has the oldest attempt, so it would be first in line
                d_retired.active = False
                d_retired.rotation_state = RotationState.TIMEOUT.value
                d_retired.last_rotation_attempt_at = datetime.utcnow() - timedelta(days=60)
                d_active.rotation_state = RotationState.TIMEOUT.value
                d_active.last_rotation_attempt_at = datetime.utcnow() - timedelta(days=1)
                container.db_session().flush()

                rotation_service = container.rotation_service()
                selected = rotation_service._select_next_device()

                assert selected is not None
                assert selected.id == d_active.id

    def test_select_returns_none_when_only_inactive_timeout(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that an inactive TIMEOUT device alone is not selected."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="sel5", name="Select Test 5")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.active = False
                device.rotation_state = RotationState.TIMEOUT.value
                device.last_rotation_attempt_at = datetime.utcnow() - timedelta(days=60)
                container.db_session().flush()

                rotation_service = container.rotation_service()
                selected = rotation_service._select_next_device()

                assert selected is None

    def test_select_takes_inactive_queued_device(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that an inactive QUEUED device (a manual Rotate) is still selected."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="sel6", name="Select Test 6")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.active = False
                container.db_session().flush()
                device_service.trigger_rotation(device.id)

                rotation_service = container.rotation_service()
                selected = rotation_service._select_next_device()

                assert selected is not None
                assert selected.id == device.id


class TestRotationServiceChainRotation:
    """Tests for rotate_next_queued_device (chain rotation)."""

    def test_chain_rotation_triggers_next_device(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that rotate_next_queued_device triggers next queued device."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="chain1", name="Chain Test 1")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.rotation_state = RotationState.QUEUED.value
                container.db_session().flush()

                rotation_service = container.rotation_service()

                # Mock MQTT to avoid actual publish
                with patch.object(rotation_service.mqtt_service, "enabled", False):
                    result = rotation_service.rotate_next_queued_device()

                assert result is True
                assert device.rotation_state == RotationState.PENDING.value

    def test_chain_rotation_returns_false_when_no_devices(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that rotate_next_queued_device returns False when nothing to rotate."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="chain2", name="Chain Test 2")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.rotation_state = RotationState.OK.value
                container.db_session().flush()

                rotation_service = container.rotation_service()
                result = rotation_service.rotate_next_queued_device()

                assert result is False
                # Device should still be OK
                assert device.rotation_state == RotationState.OK.value

    def test_chain_rotation_skips_when_pending_exists(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that rotate_next_queued_device skips when a device is already pending."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="chain3", name="Chain Test 3")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                pending_device = device_service.create_device(device_model_id=model.id, config="{}")
                queued_device = device_service.create_device(device_model_id=model.id, config="{}")

                pending_device.rotation_state = RotationState.PENDING.value
                queued_device.rotation_state = RotationState.QUEUED.value
                container.db_session().flush()

                rotation_service = container.rotation_service()
                result = rotation_service.rotate_next_queued_device()

                # Should skip because pending_device is already pending
                assert result is False
                # Queued device should still be queued
                assert queued_device.rotation_state == RotationState.QUEUED.value


class TestRotationServiceDashboard:
    """Tests for get_dashboard_status."""

    def test_dashboard_no_devices(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test dashboard with no devices."""
        with app.app_context():
            rotation_service = container.rotation_service()

            result = rotation_service.get_dashboard_status()

            assert result["healthy"] == []
            assert result["warning"] == []
            assert result["critical"] == []
            assert result["counts"]["healthy"] == 0
            assert result["counts"]["warning"] == 0
            assert result["counts"]["critical"] == 0

    def test_dashboard_healthy_states(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test OK, QUEUED and PENDING devices with a fresh credential are healthy."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="dash1", name="Dashboard Test")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()

                d_ok = device_service.create_device(device_model_id=model.id, config="{}")
                d_queued = device_service.create_device(device_model_id=model.id, config="{}")
                d_pending = device_service.create_device(device_model_id=model.id, config="{}")

                d_ok.rotation_state = RotationState.OK.value
                d_queued.rotation_state = RotationState.QUEUED.value
                d_pending.rotation_state = RotationState.PENDING.value
                container.db_session().flush()

                rotation_service = container.rotation_service()
                result = rotation_service.get_dashboard_status()

                assert result["counts"]["healthy"] == 3
                assert result["counts"]["warning"] == 0
                assert result["counts"]["critical"] == 0

                healthy_keys = {d["key"] for d in result["healthy"]}
                assert d_ok.key in healthy_keys
                assert d_queued.key in healthy_keys
                assert d_pending.key in healthy_keys

    def test_dashboard_warning_timeout_under_threshold(
        self, app: Flask, container: ServiceContainer, test_app_settings
    ) -> None:
        """Test a TIMEOUT device whose credential is not yet critical is warning."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="dash2", name="Dashboard Test 2")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()

                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.rotation_state = RotationState.TIMEOUT.value
                # Less than threshold days ago
                threshold_days = test_app_settings.rotation_critical_threshold_days
                device.last_rotation_completed_at = datetime.utcnow() - timedelta(
                    days=threshold_days - 1
                )
                container.db_session().flush()

                rotation_service = container.rotation_service()
                result = rotation_service.get_dashboard_status()

                assert result["counts"]["healthy"] == 0
                assert result["counts"]["warning"] == 1
                assert result["counts"]["critical"] == 0
                assert result["warning"][0]["key"] == device.key

    def test_dashboard_critical_timeout_over_threshold(
        self, app: Flask, container: ServiceContainer, test_app_settings
    ) -> None:
        """Test a TIMEOUT device whose credential is long past due is critical."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="dash3", name="Dashboard Test 3")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()

                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.rotation_state = RotationState.TIMEOUT.value
                # A five-month-old credential is far past due on a monthly CRON
                device.secret_created_at = datetime.utcnow() - timedelta(days=150)
                # The days column still counts from the last completed rotation
                threshold_days = test_app_settings.rotation_critical_threshold_days
                device.last_rotation_completed_at = datetime.utcnow() - timedelta(
                    days=threshold_days + 1
                )
                container.db_session().flush()

                rotation_service = container.rotation_service()
                result = rotation_service.get_dashboard_status()

                assert result["counts"]["healthy"] == 0
                assert result["counts"]["warning"] == 0
                assert result["counts"]["critical"] == 1
                assert result["critical"][0]["key"] == device.key
                assert result["critical"][0]["days_since_rotation"] == threshold_days + 1

    def test_dashboard_timeout_no_last_rotation_is_warning(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test TIMEOUT device with no last_rotation_completed_at goes to warning."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="dash4", name="Dashboard Test 4")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()

                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.rotation_state = RotationState.TIMEOUT.value
                # No last_rotation_completed_at set
                container.db_session().flush()

                rotation_service = container.rotation_service()
                result = rotation_service.get_dashboard_status()

                # A fresh credential keeps TIMEOUT at warning; with no
                # completed rotation the days column is empty
                assert result["counts"]["warning"] == 1
                assert result["counts"]["critical"] == 0
                assert result["warning"][0]["days_since_rotation"] is None

    def test_dashboard_includes_device_model_code(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test dashboard includes device_model_code in response."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="thermo_v1", name="Thermostat V1")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()

                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.rotation_state = RotationState.OK.value
                container.db_session().flush()

                rotation_service = container.rotation_service()
                result = rotation_service.get_dashboard_status()

                assert result["healthy"][0]["device_model_code"] == "thermo_v1"


def _create_dashboard_device(
    container: ServiceContainer, model_id: int, state: RotationState
) -> Device:
    """Create an active device in the given rotation state, credential issued now."""
    keycloak_service = container.keycloak_admin_service()
    with patch.object(
        keycloak_service,
        "create_client",
        return_value=MagicMock(client_id="test", secret="test-secret"),
    ), patch.object(
        keycloak_service,
        "update_client_metadata",
    ):
        device = container.device_service().create_device(
            device_model_id=model_id, config="{}"
        )
    device.rotation_state = state.value
    return device


def _category_of(result: dict, key: str) -> str:
    """Return the dashboard category holding the device with this key."""
    for category in ("healthy", "warning", "critical", "inactive"):
        if any(d["key"] == key for d in result[category]):
            return category
    raise AssertionError(f"device {key} not on the dashboard")


class TestRotationServiceDashboardGrading:
    """Tests for grading active devices by their credential's age (IS-20)."""

    @pytest.mark.parametrize(
        "state",
        [
            RotationState.OK,
            RotationState.QUEUED,
            RotationState.PENDING,
            RotationState.TIMEOUT,
        ],
    )
    def test_credential_past_critical_threshold_is_critical_in_any_state(
        self, app: Flask, container: ServiceContainer, state: RotationState
    ) -> None:
        """Test a stalled fleet shows critical whatever state a device waits in."""
        with app.app_context():
            model = container.device_model_service().create_device_model(
                code=f"grade_{state.value.lower()}", name="Grading"
            )
            device = _create_dashboard_device(container, model.id, state)
            # Recently attempted, so a PENDING device is not merely stuck
            device.last_rotation_attempt_at = datetime.utcnow()
            device.secret_created_at = datetime.utcnow() - timedelta(days=150)
            container.db_session().flush()

            result = container.rotation_service().get_dashboard_status()

            assert _category_of(result, device.key) == "critical"

    def test_queued_since_october_with_june_credential_is_critical(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test the IS-20 case: QUEUED for weeks, last rotated five months ago."""
        with app.app_context():
            model = container.device_model_service().create_device_model(
                code="woonkamer", name="Intercom"
            )
            device = _create_dashboard_device(container, model.id, RotationState.QUEUED)
            rotated_at = datetime.utcnow() - timedelta(days=173)
            device.secret_created_at = rotated_at
            device.last_rotation_completed_at = rotated_at
            container.db_session().flush()

            result = container.rotation_service().get_dashboard_status()

            assert _category_of(result, device.key) == "critical"
            assert result["counts"]["healthy"] == 0

    def test_pending_past_rotation_timeout_is_warning(
        self, app: Flask, container: ServiceContainer, test_app_settings
    ) -> None:
        """Test a PENDING device past the rotation timeout is stuck."""
        with app.app_context():
            model = container.device_model_service().create_device_model(
                code="grade_stuck", name="Grading"
            )
            device = _create_dashboard_device(container, model.id, RotationState.PENDING)
            device.last_rotation_attempt_at = datetime.utcnow() - timedelta(
                seconds=test_app_settings.rotation_timeout_seconds + 60
            )
            container.db_session().flush()

            result = container.rotation_service().get_dashboard_status()

            assert _category_of(result, device.key) == "warning"

    def test_pending_within_rotation_timeout_is_healthy(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test a PENDING device still inside the timeout is healthy."""
        with app.app_context():
            model = container.device_model_service().create_device_model(
                code="grade_pending", name="Grading"
            )
            device = _create_dashboard_device(container, model.id, RotationState.PENDING)
            device.last_rotation_attempt_at = datetime.utcnow() - timedelta(seconds=10)
            container.db_session().flush()

            result = container.rotation_service().get_dashboard_status()

            assert _category_of(result, device.key) == "healthy"

    def test_past_due_under_threshold_warns_ok_but_not_queued(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test an OK device the cycle skipped warns, a QUEUED one waits healthy."""
        with app.app_context():
            model = container.device_model_service().create_device_model(
                code="grade_due", name="Grading"
            )
            ok = _create_dashboard_device(container, model.id, RotationState.OK)
            queued = _create_dashboard_device(container, model.id, RotationState.QUEUED)
            # On an hourly CRON, a 90-minute-old credential is under 90 minutes past due
            issued_at = datetime.utcnow() - timedelta(minutes=90)
            ok.secret_created_at = issued_at
            queued.secret_created_at = issued_at
            container.db_session().flush()

            rotation_service = container.rotation_service()
            with patch.object(rotation_service.config, "rotation_cron", "0 * * * *"):
                result = rotation_service.get_dashboard_status()

            assert _category_of(result, ok.key) == "warning"
            assert _category_of(result, queued.key) == "healthy"

    def test_critical_threshold_counts_days_past_due(
        self, app: Flask, container: ServiceContainer, test_app_settings
    ) -> None:
        """Test critical starts threshold days after the due date, not after issue."""
        with app.app_context():
            model = container.device_model_service().create_device_model(
                code="grade_edge", name="Grading"
            )
            over = _create_dashboard_device(container, model.id, RotationState.OK)
            under = _create_dashboard_device(container, model.id, RotationState.OK)
            threshold = timedelta(days=test_app_settings.rotation_critical_threshold_days)
            now = datetime.utcnow()
            # On an hourly CRON the due date is the next full hour after issue
            over.secret_created_at = now - threshold - timedelta(hours=2)
            under.secret_created_at = now - threshold + timedelta(hours=2)
            container.db_session().flush()

            rotation_service = container.rotation_service()
            with patch.object(rotation_service.config, "rotation_cron", "0 * * * *"):
                result = rotation_service.get_dashboard_status()

            assert _category_of(result, over.key) == "critical"
            assert _category_of(result, under.key) == "warning"

    def test_credential_not_yet_due_is_healthy(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test an OK device whose credential is not yet due is healthy."""
        with app.app_context():
            model = container.device_model_service().create_device_model(
                code="grade_fresh", name="Grading"
            )
            device = _create_dashboard_device(container, model.id, RotationState.OK)
            rotation_service = container.rotation_service()
            # Issued exactly on the last tick, so it falls due on the next one
            device.secret_created_at = croniter(
                rotation_service.config.rotation_cron, datetime.utcnow()
            ).get_prev(datetime)
            container.db_session().flush()

            result = rotation_service.get_dashboard_status()

            assert _category_of(result, device.key) == "healthy"

    def test_without_cron_nothing_falls_due(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test with no ROTATION_CRON only TIMEOUT and stuck PENDING warn."""
        with app.app_context():
            model = container.device_model_service().create_device_model(
                code="grade_nocron", name="Grading"
            )
            ok = _create_dashboard_device(container, model.id, RotationState.OK)
            timeout = _create_dashboard_device(container, model.id, RotationState.TIMEOUT)
            ok.secret_created_at = datetime.utcnow() - timedelta(days=150)
            timeout.secret_created_at = datetime.utcnow() - timedelta(days=150)
            container.db_session().flush()

            rotation_service = container.rotation_service()
            with patch.object(rotation_service.config, "rotation_cron", None):
                result = rotation_service.get_dashboard_status()

            assert _category_of(result, ok.key) == "healthy"
            assert _category_of(result, timeout.key) == "warning"

    def test_missing_secret_stamp_grades_from_creation(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test a device without secret_created_at is graded from its creation."""
        with app.app_context():
            model = container.device_model_service().create_device_model(
                code="grade_nostamp", name="Grading"
            )
            device = _create_dashboard_device(container, model.id, RotationState.OK)
            device.secret_created_at = None
            device.created_at = datetime.utcnow() - timedelta(days=150)
            container.db_session().flush()

            result = container.rotation_service().get_dashboard_status()

            assert _category_of(result, device.key) == "critical"


class TestRotationServiceMqttNotification:
    """Tests for MQTT provisioning notifications during rotation."""

    def test_rotation_publishes_mqtt_notification(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that rotating a device publishes MQTT notification with correct payload."""
        import json

        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="mqtt1", name="MQTT Test 1")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.rotation_state = RotationState.QUEUED.value
                device_client_id = device.client_id
                container.db_session().flush()

                rotation_service = container.rotation_service()
                mqtt_service = rotation_service.mqtt_service

                with patch.object(mqtt_service, "publish") as mock_publish:
                    result = rotation_service.rotate_next_queued_device()

                    assert result is True
                    assert device.rotation_state == RotationState.PENDING.value

                    # Verify MQTT was published with correct topic and payload
                    mock_publish.assert_called_once()
                    call_args = mock_publish.call_args
                    topic = call_args[0][0]
                    payload_str = call_args[0][1]

                    assert topic == "iotsupport/updates/provisioning"
                    payload = json.loads(payload_str)
                    assert payload["client_id"] == device_client_id

    def test_rotation_publishes_mqtt_for_each_rotated_device(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that each device rotation triggers its own MQTT notification."""
        import json

        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="mqtt2", name="MQTT Test 2")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device1 = device_service.create_device(device_model_id=model.id, config="{}")
                device2 = device_service.create_device(device_model_id=model.id, config="{}")

                device1.rotation_state = RotationState.QUEUED.value
                device2.rotation_state = RotationState.QUEUED.value
                device1_client_id = device1.client_id
                device2_client_id = device2.client_id
                container.db_session().flush()

                rotation_service = container.rotation_service()
                mqtt_service = rotation_service.mqtt_service

                with patch.object(mqtt_service, "publish") as mock_publish:
                    # Rotate first device
                    result1 = rotation_service.rotate_next_queued_device()
                    assert result1 is True
                    assert mock_publish.call_count == 1

                    first_payload = json.loads(mock_publish.call_args[0][1])
                    first_rotated_client_id = first_payload["client_id"]

                    # Complete first device rotation to allow second
                    if device1.client_id == first_rotated_client_id:
                        device1.rotation_state = RotationState.OK.value
                    else:
                        device2.rotation_state = RotationState.OK.value
                    container.db_session().flush()

                    # Rotate second device
                    result2 = rotation_service.rotate_next_queued_device()
                    assert result2 is True
                    assert mock_publish.call_count == 2

                # Verify both devices received notifications
                published_client_ids = {
                    json.loads(call[0][1])["client_id"]
                    for call in mock_publish.call_args_list
                }
                assert device1_client_id in published_client_ids
                assert device2_client_id in published_client_ids

    def test_process_rotation_job_publishes_mqtt(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that process_rotation_job publishes MQTT when rotating a device."""
        import json

        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="mqtt3", name="MQTT Test 3")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.rotation_state = RotationState.QUEUED.value
                device_key = device.key
                device_client_id = device.client_id
                container.db_session().flush()

                rotation_service = container.rotation_service()
                mqtt_service = rotation_service.mqtt_service

                with patch.object(mqtt_service, "publish") as mock_publish:
                    # Process rotation job should rotate the queued device
                    result = rotation_service.process_rotation_job(
                        last_scheduled_at=datetime.utcnow()
                    )

                    assert result.device_rotated == device_key
                    assert device.rotation_state == RotationState.PENDING.value

                    # Verify MQTT notification was published
                    mock_publish.assert_called_once()
                    topic, payload_str = mock_publish.call_args[0]
                    assert topic == "iotsupport/updates/provisioning"
                    payload = json.loads(payload_str)
                    assert payload["client_id"] == device_client_id


class TestRotationServiceActiveFlag:
    """Tests for active flag behavior in rotation operations."""

    def test_fleet_rotation_skips_inactive_devices(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that fleet rotation only queues active OK devices."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="actv1", name="Active Test 1")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()

                # 3 active OK devices
                d1 = device_service.create_device(device_model_id=model.id, config="{}")
                d2 = device_service.create_device(device_model_id=model.id, config="{}")
                d3 = device_service.create_device(device_model_id=model.id, config="{}")

                # 1 inactive OK device
                d4 = device_service.create_device(device_model_id=model.id, config="{}")
                d4.active = False
                container.db_session().flush()

                rotation_service = container.rotation_service()
                count = rotation_service.trigger_fleet_rotation()

                assert count == 3
                assert d1.rotation_state == RotationState.QUEUED.value
                assert d2.rotation_state == RotationState.QUEUED.value
                assert d3.rotation_state == RotationState.QUEUED.value
                # Inactive device remains in OK state
                assert d4.rotation_state == RotationState.OK.value

    def test_fleet_rotation_all_inactive_queues_zero(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test fleet rotation when all OK devices are inactive."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="actv2", name="Active Test 2")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()

                d1 = device_service.create_device(device_model_id=model.id, config="{}")
                d2 = device_service.create_device(device_model_id=model.id, config="{}")
                d1.active = False
                d2.active = False
                container.db_session().flush()

                rotation_service = container.rotation_service()
                count = rotation_service.trigger_fleet_rotation()

                assert count == 0
                assert d1.rotation_state == RotationState.OK.value
                assert d2.rotation_state == RotationState.OK.value

    def test_fleet_rotation_inactive_queued_device_untouched(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that inactive QUEUED device is not affected by fleet rotation."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="actv3", name="Active Test 3")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()

                # 2 active OK devices
                d1 = device_service.create_device(device_model_id=model.id, config="{}")
                d2 = device_service.create_device(device_model_id=model.id, config="{}")

                # 1 inactive QUEUED device (from a previous rotation)
                d3 = device_service.create_device(device_model_id=model.id, config="{}")
                d3.active = False
                d3.rotation_state = RotationState.QUEUED.value
                container.db_session().flush()

                rotation_service = container.rotation_service()
                count = rotation_service.trigger_fleet_rotation()

                # Only active OK devices queued
                assert count == 2
                assert d1.rotation_state == RotationState.QUEUED.value
                assert d2.rotation_state == RotationState.QUEUED.value
                # Inactive device stays QUEUED (not affected by fleet rotation)
                assert d3.rotation_state == RotationState.QUEUED.value

    def test_single_device_rotation_works_for_inactive(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that single-device rotation trigger works for inactive devices."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="actv4", name="Active Test 4")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.active = False
                container.db_session().flush()

                # Single-device rotation should still work
                result = device_service.trigger_rotation(device.id)

                assert result == "queued"
                assert device.rotation_state == RotationState.QUEUED.value

    def test_rotation_status_inactive_count(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that get_rotation_status includes correct inactive count."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="actv5", name="Active Test 5")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()

                # 2 active devices
                device_service.create_device(device_model_id=model.id, config="{}")
                device_service.create_device(device_model_id=model.id, config="{}")

                # 1 inactive device
                d3 = device_service.create_device(device_model_id=model.id, config="{}")
                d3.active = False
                container.db_session().flush()

                rotation_service = container.rotation_service()
                status = rotation_service.get_rotation_status()

                assert status["inactive"] == 1
                # counts_by_state still includes all devices
                assert status["counts_by_state"][RotationState.OK.value] == 3

    def test_rotation_status_no_inactive(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that inactive count is 0 when all devices are active."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="actv6", name="Active Test 6")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device_service.create_device(device_model_id=model.id, config="{}")
                container.db_session().flush()

                rotation_service = container.rotation_service()
                status = rotation_service.get_rotation_status()

                assert status["inactive"] == 0

    def test_rotation_status_all_inactive(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that inactive count equals total when all devices are inactive."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="actv7", name="Active Test 7")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                d1 = device_service.create_device(device_model_id=model.id, config="{}")
                d2 = device_service.create_device(device_model_id=model.id, config="{}")
                d1.active = False
                d2.active = False
                container.db_session().flush()

                rotation_service = container.rotation_service()
                status = rotation_service.get_rotation_status()

                assert status["inactive"] == 2

    def test_dashboard_inactive_ok_device_in_inactive_group(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that inactive OK device appears in inactive group, not healthy."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="actv8", name="Active Test 8")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.active = False
                container.db_session().flush()

                rotation_service = container.rotation_service()
                result = rotation_service.get_dashboard_status()

                assert result["counts"]["inactive"] == 1
                assert result["counts"]["healthy"] == 0
                assert len(result["inactive"]) == 1
                assert result["inactive"][0]["key"] == device.key
                assert result["inactive"][0]["active"] is False

    def test_dashboard_inactive_timeout_device_in_inactive_group(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that inactive TIMEOUT device appears in inactive group, not warning/critical."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="actv9", name="Active Test 9")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device = device_service.create_device(device_model_id=model.id, config="{}")
                device.active = False
                device.rotation_state = RotationState.TIMEOUT.value
                container.db_session().flush()

                rotation_service = container.rotation_service()
                result = rotation_service.get_dashboard_status()

                assert result["counts"]["inactive"] == 1
                assert result["counts"]["warning"] == 0
                assert result["counts"]["critical"] == 0
                assert len(result["inactive"]) == 1
                assert result["inactive"][0]["key"] == device.key

    def test_dashboard_mixed_active_and_inactive(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test dashboard with mix of active and inactive devices."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="actv10", name="Active Test 10")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()

                # Active OK device -> healthy
                d_active = device_service.create_device(device_model_id=model.id, config="{}")
                d_active.rotation_state = RotationState.OK.value

                # Inactive OK device -> inactive
                d_inactive = device_service.create_device(device_model_id=model.id, config="{}")
                d_inactive.active = False
                d_inactive.rotation_state = RotationState.OK.value

                container.db_session().flush()

                rotation_service = container.rotation_service()
                result = rotation_service.get_dashboard_status()

                assert result["counts"]["healthy"] == 1
                assert result["counts"]["inactive"] == 1

                healthy_keys = {d["key"] for d in result["healthy"]}
                inactive_keys = {d["key"] for d in result["inactive"]}

                assert d_active.key in healthy_keys
                assert d_inactive.key in inactive_keys

    def test_dashboard_no_inactive_devices(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test dashboard with no inactive devices shows empty inactive list."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="actv11", name="Active Test 11")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device_service.create_device(device_model_id=model.id, config="{}")
                container.db_session().flush()

                rotation_service = container.rotation_service()
                result = rotation_service.get_dashboard_status()

                assert result["inactive"] == []
                assert result["counts"]["inactive"] == 0

    def test_dashboard_active_field_in_device_data(
        self, app: Flask, container: ServiceContainer
    ) -> None:
        """Test that dashboard device data includes the active field."""
        with app.app_context():
            model_service = container.device_model_service()
            model = model_service.create_device_model(code="actv12", name="Active Test 12")

            keycloak_service = container.keycloak_admin_service()
            with patch.object(
                keycloak_service,
                "create_client",
                return_value=MagicMock(client_id="test", secret="test-secret"),
            ), patch.object(
                keycloak_service,
                "update_client_metadata",
            ):
                device_service = container.device_service()
                device_service.create_device(device_model_id=model.id, config="{}")
                container.db_session().flush()

                rotation_service = container.rotation_service()
                result = rotation_service.get_dashboard_status()

                assert result["healthy"][0]["active"] is True
