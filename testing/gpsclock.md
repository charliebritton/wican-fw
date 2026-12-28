# A USB GPS receiver's time sets the clock

Command: `.\test.ps1 gpsclock` (= `python tools/testbench/usb/usb_gps_clock_bench.py --dut localhost:18081` through the tunnel; by hand: `python tools/testbench/usb/usb_gps_clock_bench.py [--dut localhost:18081] [--fix-wait 180] [--only t1,t2] [--logdir DIR]`)

Needs: DUT on the bench AP through rpi001 + the u-blox on the connector WITH A VIEW OF THE SKY + the PC's clock on NTP (the reference)

The index row and the other stages: [../TESTING.md](../TESTING.md). The
rules under test: the rtc_manager README, "GNSS time" (components repo).

**What it claims** (2026-12-28). A fix from a plain USB GNSS receiver
carries UTC (the RMC's time and date, usb_acm_cli's `utc_ms`); main offers
it to `rtc_manager_offer_gps_time()` with every fix, and the clock gets a
fifth source, `gps`, beside `none` / `rtc` / `sntp` / `manual`:

- only a time offered by 3 fixes in a row, inside 2020..2099;
- a clock never set since the start: stepped at once;
- a set clock: left alone within 2 s; further out, corrected once the
  fix has been held for 15 minutes (a cold u-blox may report the leap
  seconds of its firmware until it has the GPS UTC parameters, sent every
  12.5 minutes);
- two GNSS steps 10 minutes apart at least;
- the step recorded like every other set: `clock` of `GET /api/rtc`,
  `time.step`, the logger's clock journal (`/sd/logs/clock.jsonl`), whose
  re-basing (tools/log_clock.py, tools/wdl_dump.py: source 4 = gps) is
  unchanged;
- `rtc_manager.gps` false (reboot to apply) switches it off.

**Legs** (the script's docstring has the detail): t0 as found (settings
v2, the `gps` block on `/api/rtc`), t1 the fix and the drift of a right
clock (no step), t2 the clock set 60 s slow by hand and the GNSS step that
brings it back within 16.5 minutes, t3 no second step within the holdoff,
t4 the journal's `step` line by `gps`, t5 the switch off, t6 restore
(settings, the clock by SNTP or from the PC, planned restarts only, no E
line of `rtc_manager` / `usb_acm_cli` / `data_logger`, the `usb_acm_rx`
headroom: the step runs on that task, 4 KB PSRAM stack, the event publish
and the RTC write on top of the NMEA path; 1568 B was its headroom on
2026-10-11 with the autopid publish of the same depth).

**By hand: the clock that was never set** (the "at once" rule; it needs a
power-on with a forgotten RTC and no network, which the script does not
drive):

1. `rtc --forget` on the console (or the web terminal), the station off
   (`wifi_manager` STA disabled, or out of range), the receiver plugged in.
2. Cut the supply for 5 s and power on: `GET /api/rtc` says `valid
   false`, `clock.source none`, the time 1970.
3. With the fix (`GET /api/gps` valid): within 3 s `clock.source gps`,
   `valid true`, `last_step.delta_ms` about the epoch (56 years),
   `gps.steps` 1; the log line `time set from GPS (...), RTC updated`.
4. `/sd/logs/clock.jsonl` has the boot line with `"source":"none"` and
   then `{"ev":"valid",...,"source":"gps"}`; the data files of the boot
   rotate at it (the first valid clock), as for SNTP.
5. `python tools/log_clock.py --show clock.jsonl` lists the `gps` line.

**Records**

None yet: written 2026-12-28 with the change, not yet run on the rig.
The pure guard (`rtc_manager_gps.c`) is covered by the rtc_manager host
suite (18 tests), the RMC time by the usb_acm_cli host suite (17 tests).
