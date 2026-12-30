"""End-to-end: the real components (host build) against the simulated controller links."""

from __future__ import annotations

import asyncio
import math

import pytest
from vent_sim import TIMING_DIVISOR

pytestmark = pytest.mark.asyncio

# The first spacing between two recovery resets: one minute, scaled like the rest of the test build.
RESET_BACKOFF = 60 / TIMING_DIVISOR


def close(v: float, tol: float = 0.01):
    return lambda x: x is not None and math.isclose(x, v, abs_tol=tol)


async def wait_until(pred, timeout: float = 5.0) -> None:
    for _ in range(int(timeout / 0.05)):
        if pred():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not met in time")


def connects(node) -> int:
    """How many times the node has (re)connected to the controller firmware."""
    return sum("Connected to ventilation firmware" in line for line in node.live_log())


# --- ventilation_unit (USB register link) ---------------------------------------------------


async def test_connects_and_publishes_registers(rig):
    n = rig.node
    await n.wait_for("firmware_version", "2.4", timeout=8)
    await n.wait_for("temperature", close(21.0))
    await n.wait_for("humidity", close(50.0))
    await n.wait_for("humidity_voltage", close(4.95))
    await n.wait_for("inflow_rpm", close(1500))
    await n.wait_for("outflow_rpm", close(1440))
    await n.wait_for("filter_runtime", close(1000.0))
    await n.wait_for("filter_replacement_interval", close(8760))
    await n.wait_for("filter_life_remaining", close(100 * (52560 - 6000) / 52560))
    await n.wait_for("filter_remaining_hours", close(7760.0))
    await n.wait_for("freeze_protection_threshold", close(3))
    await n.wait_for("humidity_boost_threshold", close(60))
    await n.wait_for("inflow_speed_1", close(40))
    await n.wait_for("inflow_humidity_boost", close(100))
    await n.wait_for("outflow_speed_3", close(100))
    await n.wait_for("bypass_hardware_present", True)
    await n.wait_for("bypass_polarity_invert", True)
    await n.wait_for("force_input", False)
    await n.wait_for("bypass_state", False)
    await n.wait_for("edit_mode", False)
    assert n.log_has("Connected to ventilation firmware v2.4")


async def test_live_values_follow_polling(rig):
    n = rig.node
    await n.wait_for("temperature", close(21.0), timeout=8)
    rig.unit.set(0x51, 45)  # 5 °C
    rig.unit.set(0x52, 1)
    await n.wait_for("temperature", close(5.0), timeout=4)
    await n.wait_for("force_input", True, timeout=4)


async def test_writes_are_ignored_without_edit_mode(rig):
    n = rig.node
    await n.wait_for("freeze_protection_threshold", close(3), timeout=8)
    n.number("freeze_protection_threshold", 5)
    await n.wait_log("Ignoring write to register 0x70 because edit mode is disabled")
    await asyncio.sleep(0.5)
    assert rig.unit.writes == []


async def test_number_writes_commit_to_flash(rig):
    n = rig.node
    await n.wait_for("freeze_protection_threshold", close(3), timeout=8)
    n.switch("edit_mode", True)
    await n.wait_for("edit_mode", True)
    n.number("freeze_protection_threshold", 5)
    n.number("inflow_speed_1", 55)
    n.number("filter_replacement_interval", 1000)
    await n.wait_for("freeze_protection_threshold", close(5))
    await n.wait_for("inflow_speed_1", close(55))
    await n.wait_for("filter_replacement_interval", close(1000))
    await wait_until(lambda: rig.unit.commits >= 3)
    assert (0x70, 5) in rig.unit.writes
    assert (0x11, 550) in rig.unit.writes
    assert (0x55, 6000) in rig.unit.writes
    assert rig.unit.regs[0x70] == 5
    # Derived filter sensors follow the new interval.
    await n.wait_for("filter_life_remaining", close(0.0))
    await n.wait_for("filter_remaining_hours", close(0.0))


async def test_switch_write(rig):
    n = rig.node
    await n.wait_for("bypass_polarity_invert", True, timeout=8)
    n.switch("edit_mode", True)
    await n.wait_for("edit_mode", True)
    n.switch("bypass_polarity_invert", False)
    await n.wait_for("bypass_polarity_invert", False)
    await wait_until(lambda: (0x32, 0) in rig.unit.writes and rig.unit.commits >= 1)


async def test_disabling_edit_mode_drops_queued_writes(rig):
    n = rig.node
    await n.wait_log("Connected to ventilation firmware v2.4", timeout=8)
    n.switch("edit_mode", True)
    await n.wait_for("edit_mode", True)
    # Take the link down so the writes stay queued until it reconnects.
    rig.unit.responding = False
    await n.wait_log("did not answer register", timeout=8)
    n.number("humidity_boost_threshold", 70)
    n.number("freeze_protection_threshold", 9)
    await asyncio.sleep(0.3)
    assert not n.log_has("Ignoring write to register 0x70")  # accepted into the queue
    n.switch("edit_mode", False)
    await n.wait_for("edit_mode", False)
    rig.unit.responding = True
    await wait_until(
        lambda: connects(n) >= 2,
        timeout=15,
    )
    await asyncio.sleep(1.5)  # a full refresh cycle after reconnecting
    assert (0x72, 70) not in rig.unit.writes
    assert (0x70, 9) not in rig.unit.writes
    assert rig.unit.regs[0x72] == 60


async def test_filter_reset_button(rig):
    n = rig.node
    await n.wait_for("filter_runtime", close(1000.0), timeout=8)
    n.switch("edit_mode", True)
    await n.wait_for("edit_mode", True)
    n.button("filter_replacement_reset")
    await n.wait_for("filter_runtime", close(0.0))
    await n.wait_for("filter_life_remaining", close(100.0))
    assert (0x54, 1) in rig.unit.writes
    assert rig.unit.commits >= 1


async def test_controller_factory_reset(rig):
    """The button marks the controller's config block blank, commits that and resets the
    controller, which then boots with its firmware defaults; and it needs edit mode."""
    n = rig.node
    assert n.info("controller_factory_reset").disabled_by_default
    assert not n.info("filter_replacement_reset").disabled_by_default
    rig.unit.set(0x11, 300)
    await n.wait_for("inflow_speed_1", close(30.0), timeout=8)
    await n.wait_for("filter_runtime", close(1000.0))

    n.button("controller_factory_reset")
    await n.wait_log("Ignoring controller factory reset")
    assert (0xFF, 0xFFFF) not in rig.unit.writes

    n.switch("edit_mode", True)
    await n.wait_for("edit_mode", True)
    commits = rig.unit.commits
    n.button("controller_factory_reset")
    await wait_until(lambda: len(n.log_lines("Modem lines: DTR=1 RTS=0")) >= 2)
    assert (0xFF, 0xFFFF) in rig.unit.writes
    assert rig.unit.commits == commits + 1
    rig.unit.reset()  # a pty has no reset line, so stand in for it

    await wait_until(lambda: connects(n) >= 2, timeout=10)
    await n.wait_for("inflow_speed_1", close(40.0))
    await n.wait_for("filter_runtime", close(0.0))
    assert n.state("firmware_version") == "2.4"
    assert rig.unit.regs[0xFF] == 0x0204


async def test_factory_reset_pressed_twice_runs_once(rig):
    n = rig.node
    await n.wait_for("firmware_version", "2.4", timeout=8)
    n.switch("edit_mode", True)
    await n.wait_for("edit_mode", True)
    n.button("controller_factory_reset")
    n.button("controller_factory_reset")
    await wait_until(lambda: len(n.log_lines("Modem lines: DTR=1 RTS=0")) >= 2)
    rig.unit.reset()
    await wait_until(lambda: connects(n) >= 2, timeout=10)
    await asyncio.sleep(2)
    assert rig.unit.writes.count((0xFF, 0xFFFF)) == 1
    assert len(n.log_lines("Modem lines: DTR=1 RTS=0")) == 2


async def test_factory_reset_aborts_if_the_marker_did_not_arrive(rig):
    """The marker write has no reply, so it is read back: without it there is no commit and no
    restart."""
    n = rig.node
    await n.wait_for("firmware_version", "2.4", timeout=8)
    n.switch("edit_mode", True)
    await n.wait_for("edit_mode", True)
    commits = rig.unit.commits
    rig.unit.ignore_writes.add(0xFF)
    n.button("controller_factory_reset")
    await n.wait_log("Controller factory reset aborted")
    await asyncio.sleep(1)
    assert rig.unit.commits == commits
    assert len(n.log_lines("Modem lines: DTR=1 RTS=0")) == 1
    assert not n.log_lines("blank config marker")


@pytest.mark.parametrize("verify_reply", [None, 0x0204], ids=["lost", "wrong"])
async def test_factory_reset_with_a_bad_marker_readback_lets_it_revert(
    rig, verify_reply
):
    """The marker arrived but its read-back was lost or wrong, so nothing was committed. The
    component then stays quiet until the controller has reverted the marker by itself, and
    reconnects without a restart."""
    n = rig.node
    await n.wait_for("firmware_version", "2.4", timeout=8)
    n.switch("edit_mode", True)
    await n.wait_for("edit_mode", True)
    commits = rig.unit.commits
    rig.unit.reply_once[0xFF] = verify_reply
    n.button("controller_factory_reset")
    await n.wait_log("waiting for it to revert", timeout=10)
    assert rig.unit.regs[0xFF] == 0xFFFF
    await wait_until(lambda: connects(n) >= 2, timeout=30)
    assert rig.unit.regs[0xFF] == 0x0204
    assert rig.unit.commits == commits
    assert len(n.log_lines("Modem lines: DTR=1 RTS=0")) == 1
    assert not n.log_lines("it needs a restart")


async def test_factory_reset_without_commit_answer_still_restarts(rig):
    """If the commit goes unanswered, the controller is restarted anyway: that applies the
    defaults if the marker was saved and drops it from RAM if it was not."""
    n = rig.node
    await n.wait_for("firmware_version", "2.4", timeout=8)
    n.switch("edit_mode", True)
    await n.wait_for("edit_mode", True)
    rig.unit.ignore_reads.add(0x60)
    n.button("controller_factory_reset")
    await n.wait_log("No answer to the factory reset's commit", timeout=8)
    await wait_until(lambda: len(n.log_lines("Modem lines: DTR=1 RTS=0")) >= 2)


async def test_factory_reset_that_did_not_restart_is_not_reported_as_done(rig):
    """A controller that still answers the version register with the blank marker has not
    restarted: no version 255.255, a warning instead."""
    n = rig.node
    await n.wait_for("firmware_version", "2.4", timeout=8)
    n.switch("edit_mode", True)
    await n.wait_for("edit_mode", True)
    n.button("controller_factory_reset")
    # No rig.unit.reset(): the reset never reaches the controller.
    await n.wait_log("still holds a blank config marker", timeout=10)
    assert n.state("firmware_version") == "2.4"
    assert connects(n) == 1


async def test_factory_reset_is_refused_while_disconnected(rig):
    n = rig.node
    await n.wait_for("firmware_version", "2.4", timeout=8)
    n.switch("edit_mode", True)
    await n.wait_for("edit_mode", True)
    rig.unit.responding = False
    await n.wait_log("did not answer register", timeout=8)
    n.button("controller_factory_reset")
    await n.wait_log("because the controller is not connected")
    rig.unit.responding = True
    await wait_until(lambda: connects(n) >= 2, timeout=15)
    await asyncio.sleep(1.5)
    assert (0xFF, 0xFFFF) not in rig.unit.writes


async def test_reset_pulses_dtr_with_rts_low(rig):
    """The controller's reset per the CP210X wiring: DTR high pulls NRST low while RTS stays low
    (BOOT0 low, so it boots the application), then both low; the version is read after that.
    A pty has no modem lines, so this checks the sequence the component requests (its debug log)."""
    n = rig.node
    await n.wait_log("Connected to ventilation firmware v2.4", timeout=8)
    lines = n.log_lines("Modem lines:")
    assert [line.split("Modem lines: ")[1] for _, line in lines[:2]] == [
        "DTR=1 RTS=0",
        "DTR=0 RTS=0",
    ]
    pulse = lines[1][0] - lines[0][0]
    assert 0.3 <= pulse <= 1.0, f"reset pulse {pulse:.3f} s (expected ~0.4 s)"
    live = n.live_log()
    released = live.index(lines[1][1])
    connected = next(i for i, ln in enumerate(live) if "Connected to ventilation" in ln)
    assert released < connected


async def test_reconnects_after_link_loss(rig):
    n = rig.node
    await n.wait_log("Connected to ventilation firmware v2.4", timeout=8)
    rig.unit.responding = False
    await n.wait_log("did not answer register", timeout=8)
    rig.unit.responding = True
    await wait_until(
        lambda: connects(n) >= 2,
        timeout=15,
    )
    # A controller that answers again is picked up without another reset (a reset restarts the
    # fans), so the only one is the reset at boot.
    assert len(n.log_lines("Modem lines: DTR=1 RTS=0")) == 1


async def test_unanswered_commit_is_sent_again_on_reconnect(rig):
    """A write whose commit got no answer is in the controller's RAM only. The commit is repeated
    once the controller answers again, without a reset."""
    n = rig.node
    await n.wait_for("freeze_protection_threshold", close(3), timeout=8)
    n.switch("edit_mode", True)
    await n.wait_for("edit_mode", True)
    commits = rig.unit.commits
    rig.unit.reply_once[0x60] = None
    n.number("freeze_protection_threshold", 5)
    await n.wait_log("did not answer register 0x60", timeout=8)
    assert rig.unit.commits == commits
    await n.wait_log("Sending the unanswered configuration commit again", timeout=8)
    await wait_until(lambda: rig.unit.commits == commits + 1)
    await n.wait_for("freeze_protection_threshold", close(5))
    assert len(n.log_lines("Modem lines: DTR=1 RTS=0")) == 1


async def test_controller_that_only_answers_the_probe_is_still_reset(rig):
    """A controller that answers the version register but not the registers after it does not
    count as connected: it is reset after the back-off, and warned about once."""
    n = rig.node
    rig.unit.ignore_reads.add(0x51)
    await n.wait_log("did not answer register 0x51", timeout=10)
    await wait_until(
        lambda: len(n.log_lines("Modem lines: DTR=1 RTS=0")) >= 2, timeout=90
    )
    resets = n.log_lines("Modem lines: DTR=1 RTS=0")
    assert resets[1][0] - resets[0][0] >= 0.9 * RESET_BACKOFF
    live = n.live_log()
    assert sum("[W]" in ln and "did not answer" in ln for ln in live) == 1
    assert sum("Lost communication" in ln for ln in live) == 1


async def test_silent_controller_is_not_reset_in_a_loop(rig):
    """A controller that stays silent is re-probed, and reset again only after the back-off
    (one minute after the previous reset, scaled for the test build), not on every attempt."""
    n = rig.node
    await n.wait_log("Connected to ventilation firmware v2.4", timeout=8)
    rig.unit.responding = False
    await n.wait_log("did not answer register", timeout=8)
    probes_before = rig.unit.reads.count(0xFF)
    await wait_until(
        lambda: len(n.log_lines("Modem lines: DTR=1 RTS=0")) >= 2, timeout=90
    )
    resets = n.log_lines("Modem lines: DTR=1 RTS=0")
    gap = resets[1][0] - resets[0][0]
    assert gap >= 0.9 * RESET_BACKOFF, f"second reset {gap:.1f} s after the first"
    # It kept probing the version register in between, without resetting.
    assert rig.unit.reads.count(0xFF) - probes_before >= 3
    # The outage is warned about once, not once per probe.
    assert sum("[W]" in ln and "did not answer" in ln for ln in n.live_log()) == 1
    rig.unit.responding = True
    await wait_until(lambda: connects(n) >= 2, timeout=30)
    assert len(n.log_lines("Modem lines: DTR=1 RTS=0")) == 2


# --- ventilation_panel_bridge (600-baud panel link) -------------------------------------------


async def test_panel_command_passes_through(rig):
    n = rig.node
    rig.panel.command = 0x02
    await wait_until(lambda: rig.controller.last_command() == 0x02)
    await n.wait_for("mode", True)
    await n.wait_for("mode", 2, attr="speed_level")
    await n.wait_for("bypass", False)


async def test_controller_status_reaches_panel_and_sensors(rig):
    n = rig.node
    await n.wait_for("filter_due", False, timeout=5)
    rig.controller.status = 0x01
    await n.wait_for("filter_due", True)
    await wait_until(lambda: rig.panel.last_status() == 0x01)
    rig.controller.status = 0x02
    await n.wait_for("alarm", True)
    await n.wait_for("filter_due", False)


async def test_mode_override_until_panel_changes(rig):
    n = rig.node
    await wait_until(lambda: rig.controller.last_command() == 0x01)
    n.fan("mode", state=True, speed_level=3)
    await wait_until(lambda: rig.controller.last_command() == 0x03)
    await n.wait_for("mode", 3, attr="speed_level")
    await asyncio.sleep(0.5)  # the panel keeps sending 0x01; the override must hold
    assert rig.controller.last_command() == 0x03
    rig.panel.command = 0x02  # user presses the panel: override is released
    await wait_until(lambda: rig.controller.last_command() == 0x02)
    await n.wait_for("mode", 2, attr="speed_level")


async def test_fan_off_sends_standby(rig):
    n = rig.node
    await wait_until(lambda: rig.controller.last_command() == 0x01)
    n.fan("mode", state=False)
    await wait_until(lambda: rig.controller.last_command() == 0x00)
    await n.wait_for("mode", False)


async def test_bypass_override_until_panel_changes(rig):
    n = rig.node
    await wait_until(lambda: rig.controller.last_command() == 0x01)
    n.switch("bypass", True)
    await wait_until(lambda: rig.controller.last_command() == 0x09)
    await n.wait_for("bypass", True)
    await asyncio.sleep(0.5)  # the panel keeps sending 0x01; the override must hold
    assert rig.controller.last_command() == 0x09
    assert n.state("bypass") is True
    # The panel's bypass bit changes (closed -> open): the override is released and the panel's
    # command passes through from now on.
    rig.panel.command = 0x09
    await asyncio.sleep(0.3)
    rig.panel.command = 0x01
    await wait_until(lambda: rig.controller.last_command() == 0x01)
    await n.wait_for("bypass", False)


async def test_override_keeps_the_panels_other_bits(rig):
    """A mode override replaces only the mode bits; the service-reset bit (2) and bypass bit (3)
    from the panel still reach the controller."""
    n = rig.node
    await wait_until(lambda: rig.controller.last_command() == 0x01)
    n.fan("mode", state=True, speed_level=3)
    await wait_until(lambda: rig.controller.last_command() == 0x03)
    rig.panel.command = 0x0D  # mode 1 (unchanged) + service reset + bypass
    await wait_until(lambda: rig.controller.last_command() == 0x0F)
    await n.wait_for("mode", 3, attr="speed_level")
    await n.wait_for("bypass", True)


async def test_heartbeat_without_panel_bytes(rig):
    """With the panel silent the bridge keeps repeating its command (~every 100 ms), because the
    controller debounces commands over repeated bytes."""
    rig.panel.command = None
    await asyncio.sleep(0.3)
    start = len(rig.controller.received)
    await asyncio.sleep(1.0)
    sent = rig.controller.received[start:]
    # ~10 expected; the wide window tolerates a loaded machine but still catches a missing
    # heartbeat (~0) or flooding (hundreds).
    assert 3 <= len(sent) <= 20, f"{len(sent)} heartbeat bytes in 1 s"
    assert set(sent) == {0x01}


async def test_mode_and_bypass_not_restored_by_default(
    rig, firmware, tmp_path, request
):
    """Default restore modes (NO_RESTORE / DISABLED): after a reboot the startup command applies."""
    from conftest import API_PORT
    from harness import Node

    rig.panel.command = (
        None  # no panel bytes, so only a restore could bring the override back
    )
    n = rig.node
    n.fan("mode", state=True, speed_level=3)
    n.switch("bypass", True)
    await wait_until(lambda: rig.controller.last_command() == 0x0B)
    await asyncio.sleep(0.3)
    await n.stop()
    rig.controller.received.clear()
    rig.node = Node(firmware, API_PORT, tmp_path / "prefs")
    # The failure report shows the rebooted node's log.
    request.node._e2e_node = rig.node
    await rig.node.start()
    await wait_until(lambda: rig.controller.last_command() == 0x01)
    await rig.node.wait_for("mode", 1, attr="speed_level")
    await rig.node.wait_for("bypass", False)
    assert 0x0B not in rig.controller.received


async def test_speed_setpoint_registers(rig):
    n = rig.node
    await n.wait_for("outflow_speed_3", close(100), timeout=8)
    n.switch("edit_mode", True)
    await n.wait_for("edit_mode", True)
    n.number("outflow_speed_3", 80)
    n.number("inflow_humidity_boost", 65)
    await n.wait_for("outflow_speed_3", close(80))
    await n.wait_for("inflow_humidity_boost", close(65))
    assert (0x23, 800) in rig.unit.writes
    assert (0x15, 650) in rig.unit.writes


async def test_number_publishes_only_after_flash_commit(rig):
    """A write is published once the controller acknowledges the flash commit (reading 0x60),
    not optimistically when it is sent."""
    n = rig.node
    await n.wait_for("freeze_protection_threshold", close(3), timeout=8)
    rig.unit.ignore_reads.add(0x60)
    n.switch("edit_mode", True)
    await n.wait_for("edit_mode", True)
    n.number("freeze_protection_threshold", 7)
    await n.wait_log("did not answer register 0x60", timeout=5)
    assert (0x70, 7) in rig.unit.writes
    assert n.state("freeze_protection_threshold") == 3


async def test_out_of_range_number_is_not_written(rig):
    n = rig.node
    await n.wait_for("freeze_protection_threshold", close(3), timeout=8)
    n.switch("edit_mode", True)
    await n.wait_for("edit_mode", True)
    n.number("freeze_protection_threshold", 40)  # max 31
    await n.wait_log("'Freeze Protection Threshold': 40.000000 > max 31.000000")
    await asyncio.sleep(0.5)
    assert not [w for w in rig.unit.writes if w[0] == 0x70]
