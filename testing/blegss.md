# Current Time and Location and Navigation over Bluetooth

Command: `.\test.ps1 blegss` (= `tools/testbench/ble/ble_pi_run.py ble_gss_pi.py --stage configure|ble|restore` on rpi001; on the Pi by hand: `sudo env PYTHONPATH=... python3 -u ble_gss_pi.py --dut 10.42.1.41 [--stage ...]`)

Needs: main fw on DUT (a USB GNSS receiver with a fix makes the position leg check the position; without one it checks the "no position" notifications) + rpi001 (UB500 + bleak)

The index row and the other stages: [../TESTING.md](../TESTING.md). The
contract under test: `ble_manager/BLE_API.md` 3.3 (components repo); the
byte vectors are the ble_manager host suite's (`test_gss.c`).

**What it claims** (2026-12-28). With `ble_manager.cts` and
`ble_manager.lns` on (both default off, reboot to apply) the device serves
two Bluetooth SIG services after FFF0: Current Time (0x1805: 2A2B read +
notify, 2A0F read) from the system clock and Location and Navigation
(0x1819: 2A6A read, 2A67 notify) from the fix `GET /api/gps` serves. Every
read and subscribe needs the paired, encrypted link, like the rest of the
table.

**Legs** (the script's docstring has the detail): S0 pairing closed, no
bond: discovered, nothing read or subscribed on the plain link; S1 both
services behind every FFF0 handle, the properties; S2 2A2B against `GET
/api/rtc` (2 s), 2A0F `00 00`; S3 2A6A `1D 00 10 00`; S4 2A67 for 10 s (8 to
12 notifications, well formed, the position of `/api/gps` within 1e-5
degree, or `00 00` without a fix); S5 the Current Time notified once for a
set +1 h and once for the set back, nothing while the clock runs; S6 the
bonded reconnect notifies again (restored CCCD); restore.

**A tracker in the vehicle** (the use it was written for). A tracker that wants
the position as a backup pairs once with the passkey (pairing opened on
the device: the button, or Bluetooth settings > Pair a new device), then
subscribes to 2A67 and reads 2A2B after each connect. The WiCAN sleeps a
few minutes after the engine stops, so the feed is there while driving;
a tracker keeps its own receiver for the parked position.

**Records**

None yet: written 2026-12-28 with the change, not yet run on the rig.
