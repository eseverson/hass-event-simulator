"""Home Assistant's test helpers, from whichever harness is installed.

Core ships its own harness, `pytest-homeassistant`, from 2026.11 on; the older `pytest-homeassistant-custom-component` stopped at 2026.10.4 and is what the oldest supported release (hacs.json) still needs.
"""

try:
    from pytest_homeassistant.common import MockConfigEntry, MockUser, async_fire_time_changed
    from pytest_homeassistant.components.recorder.common import async_wait_recording_done
except ImportError:
    from pytest_homeassistant_custom_component.common import MockConfigEntry, MockUser, async_fire_time_changed
    from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

__all__ = ["MockConfigEntry", "MockUser", "async_fire_time_changed", "async_wait_recording_done"]
