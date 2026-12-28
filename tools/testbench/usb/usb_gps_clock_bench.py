#!/usr/bin/env python3
"""A USB GPS receiver's time sets the clock (2026-12-28): the bench.

The claim: with a fix, a plain USB GNSS receiver's UTC (the RMC's time and
date) is a source of the clock, `gps`, beside rtc / sntp / manual. A clock
that is out by more than 2 s is corrected once the fix has been held for
15 minutes (a clock never set since the start: at once, from the third
fix), the step is recorded like every other set (GET /api/rtc `clock`,
the logger's clock journal /sd/logs/clock.jsonl), a clock within 2 s is
left alone, two GNSS steps are 10 minutes apart at least, and
`rtc_manager.gps` false switches it off. The rules: the rtc_manager README,
"GNSS time".

Rig: the DUT on the bench access point, reached over HTTP through an ssh
tunnel on the Pi (as usb_gps_bench.py); the u-blox on the USB connector
WITH A VIEW OF THE SKY (no fix, no leg past t1); the PC's clock on NTP (it
is the reference the DUT's clock is compared with).

Legs:
  t0  as found: rtc_manager settings v2 (`gps` there), the receiver on
      /api/usb, GET /api/rtc has the `gps` block
  t1  the fix: /api/gps valid within --fix-wait, `gps.fixes` grows a fix a
      second, `gps.drift_ms` within 2 s of the clock when the clock was
      right (SNTP or the RTC), and no GNSS step for it
  t2  the clock set 60 s slow by hand (POST /api/rtc): within 16.5 min a
      GNSS step (`gps.steps` + 1, `clock.source` gps, `last_step` about
      +60000 ms by gps), the clock within 2 s of the PC's again
  t3  set 30 s slow again right after: no second GNSS step for 2 minutes
      (the 10 minute holdoff), `drift_ms` about +30000 meanwhile
  t4  the clock journal: a `step` line by `gps` with that delta
  t5  `rtc_manager.gps` false (one restart): `gps.enabled` false, no fix
      offered (`fixes` 0) for 20 s with the fix live
  t6  restore: settings as found (one restart), the clock back (SNTP when
      the DUT has internet, else set from the PC), planned restarts only,
      no E line of the clock or USB tags, the RX task's headroom

A clock never set since the start (the "at once" rule) needs a power-on
with a forgotten RTC and no network: `rtc --forget`, cut the supply, boot
with the station off (testing/gpsclock.md, by hand).

  python tools/testbench/usb/usb_gps_clock_bench.py --dut localhost:18081
      [--fix-wait 180] [--only t1,t2] [--logdir DIR]

Prints `USB GPS CLOCK PASS` (or `USB GPS CLOCK PARTIAL PASS (legs: ...)`).
"""
import argparse
import calendar
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
import pcbench  # noqa: E402

OWN_TAGS = ("rtc_manager", "usb_acm_cli", "data_logger")
LEGS = ("t1", "t2", "t3", "t4", "t5")
JOURNAL = "/sd/logs/clock.jsonl"
SETTLE_S = 15 * 60          # rtc_manager's RTCM_GPS_SETTLE_MS
TOL_MS = 2000               # RTCM_GPS_TOLERANCE_MS


def rtc(dut):
    return dut.get("/api/rtc")


def clock_error_ms(dut):
    """The DUT's clock minus the PC's, from one GET /api/rtc (1 s steps:
    the answer carries whole seconds, so +-1 s is the reading's own)."""
    t0 = time.time()
    r = rtc(dut)
    t1 = time.time()
    dev = calendar.timegm(time.strptime(r["time"], "%Y-%m-%dT%H:%M:%SZ"))
    return int((dev + 0.5 - (t0 + t1) / 2) * 1000), r


def set_clock(dut, offset_s):
    code, r = dut.api("/api/rtc", "POST", {"epoch": int(time.time() + offset_s)})
    if code != 200:
        raise pcbench.Bench(f"POST /api/rtc: HTTP {code} {r}")
    return r


def wait(pred, timeout, every=2.0):
    end = time.monotonic() + timeout
    while True:
        v = pred()
        if v or time.monotonic() > end:
            return v
        time.sleep(every)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dut", default="localhost:18081",
                    help="host:port of the DUT's API (a tunnel on the Pi)")
    ap.add_argument("--fix-wait", type=int, default=180,
                    help="seconds to wait for a fix (the receiver needs the sky)")
    ap.add_argument("--only", default="", help="comma list of legs")
    ap.add_argument("--logdir", default="")
    a = ap.parse_args()

    only = [x.strip() for x in a.only.split(",") if x.strip()]
    legs = [leg for leg in LEGS if not only or leg in only]
    run = pcbench.Run("USB GPS CLOCK")
    dut = pcbench.Dut(a.dut, own_tags=OWN_TAGS, tasks=("usb_acm_rx",))
    found = {}
    exit_code = 1
    st0 = None
    try:
        # ---- t0: as found ------------------------------------------------------
        info = dut.get("/api/info")
        st0 = dut.get("/api/status")
        dut.as_found()
        print(f"DUT {info.get('device_id')} {info.get('fw_version')}", flush=True)
        found["rtc_manager"] = dut.settings("rtc_manager")
        run.check("t0_settings_v2_gps_key", "gps" in found["rtc_manager"],
                  str(found["rtc_manager"]))
        r = rtc(dut)
        run.check("t0_api_rtc_has_gps", isinstance(r.get("gps"), dict), str(r.get("gps")))
        usb = dut.get("/api/usb")
        dev = (usb or {}).get("device") or {}
        if not dev:
            raise pcbench.Bench("no receiver on the USB connector (plug the u-blox in)")
        if not found["rtc_manager"].get("gps", True):
            dut.restart({"rtc_manager": {"gps": True}})

        # ---- t1: the fix -----------------------------------------------------------
        fix = wait(lambda: (dut.get("/api/gps") or {}).get("valid") is True, a.fix_wait)
        if not run.check("t1_fix_within_wait", bool(fix), f"{a.fix_wait} s"):
            raise pcbench.Bench("no fix: the receiver needs a view of the sky")
        g0 = rtc(dut)["gps"]
        time.sleep(10)
        g1 = rtc(dut)["gps"]
        run.check("t1_fixes_grow_one_a_second", 7 <= g1["fixes"] - g0["fixes"] <= 12,
                  f"{g0['fixes']} -> {g1['fixes']} in 10 s")
        err, r = clock_error_ms(dut)
        run.metric("t1_drift_ms", g1["drift_ms"], "ms")
        if r["valid"] and abs(err) < 1500:
            run.check("t1_receiver_agrees_with_a_right_clock",
                      g1["drift_ms"] is not None and abs(g1["drift_ms"]) <= TOL_MS,
                      f"drift {g1['drift_ms']} ms, clock {err:+d} ms off the PC")
            run.check("t1_no_step_for_it", g1["steps"] == g0["steps"], str(g1))

        # ---- t2: 60 s slow -> one GNSS step ----------------------------------------
        if "t2" in legs or "t3" in legs or "t4" in legs:
            before = rtc(dut)["gps"]["steps"]
            set_clock(dut, -60)
            time.sleep(3)
            r = rtc(dut)
            run.check("t2_manual_set_seen", r["clock"]["source"] == "manual"
                      and 57000 <= (r["gps"]["drift_ms"] or 0) <= 63000,
                      f"{r['clock']}, drift {r['gps']['drift_ms']}")
            t_set = time.monotonic()
            got = wait(lambda: rtc(dut)["gps"]["steps"] > before, SETTLE_S + 90, every=10)
            took = time.monotonic() - t_set
            r = rtc(dut)
            last = r["clock"]["last_step"] or {}
            run.check("t2_gnss_step_within_16_5_min", bool(got), f"{took:.0f} s")
            run.metric("t2_step_after_s", round(took), "s")
            run.check("t2_source_gps", r["clock"]["source"] == "gps" and last.get("source") == "gps",
                      str(r["clock"]))
            run.check("t2_step_about_plus_60_s", 57000 <= (last.get("delta_ms") or 0) <= 63000,
                      str(last))
            err, _ = clock_error_ms(dut)
            run.check("t2_clock_right_again", abs(err) <= TOL_MS, f"{err:+d} ms off the PC")
            found["step_delta"] = last.get("delta_ms")

        # ---- t3: the holdoff -----------------------------------------------------------
        if "t3" in legs:
            steps = rtc(dut)["gps"]["steps"]
            set_clock(dut, -30)
            time.sleep(5)
            d = rtc(dut)["gps"]["drift_ms"] or 0
            run.check("t3_drift_about_plus_30_s", 27000 <= d <= 33000, f"{d} ms")
            stepped = wait(lambda: rtc(dut)["gps"]["steps"] > steps, 120, every=10)
            run.check("t3_no_second_gnss_step_in_2_min", not stepped,
                      str(rtc(dut)["gps"]))
            set_clock(dut, 0)

        # ---- t4: the clock journal -------------------------------------------------------
        if "t4" in legs and found.get("step_delta") is not None:
            code, text = dut.api("/api/fs/download?path=" + JOURNAL, timeout=30)
            lines = []
            if code == 200 and isinstance(text, str):
                for ln in text.splitlines():
                    try:
                        lines.append(json.loads(ln))
                    except ValueError:
                        pass
            elif code == 200 and isinstance(text, dict):
                lines = [text]
            ours = [e for e in lines if e.get("ev") in ("step", "valid")
                    and e.get("source") == "gps"]
            run.check("t4_journal_step_by_gps", any(
                abs(e.get("delta_ms", 0) - found["step_delta"]) < 5 for e in ours),
                f"HTTP {code}, {len(lines)} lines, gps: {ours[-1:]}")
            if a.logdir:
                with open(os.path.join(a.logdir, "clock.jsonl"), "w") as f:
                    f.write("\n".join(json.dumps(e) for e in lines))

        # ---- t5: switched off ---------------------------------------------------------------
        if "t5" in legs:
            dut.restart({"rtc_manager": {"gps": False}})
            wait(lambda: (dut.get("/api/gps") or {}).get("valid") is True, a.fix_wait)
            time.sleep(20)
            g = rtc(dut)["gps"]
            run.check("t5_off_offers_nothing", g["enabled"] is False and g["fixes"] == 0, str(g))
    except pcbench.Bench as e:
        run.check("bench", False, str(e))
    finally:
        # ---- t6: restore ----------------------------------------------------------------------
        try:
            if found.get("rtc_manager") is not None and \
                    dut.settings("rtc_manager") != found["rtc_manager"]:
                dut.restart({"rtc_manager": found["rtc_manager"]})
            code, _ = dut.api("/api/rtc/sync", "POST", timeout=40)
            if code != 200:
                set_clock(dut, 0)
            err, _ = clock_error_ms(dut)
            run.check("t6_clock_back", abs(err) <= TOL_MS, f"{err:+d} ms off the PC")
            if st0 is not None:
                dut.reset_check(run, st0)
            dut.passing_checks(run)
        except pcbench.Bench as e:
            run.check("t6_restore", False, str(e))
        exit_code = run.verdict(("legs: " + " ".join(legs)) if only else "")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
