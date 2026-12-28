#!/usr/bin/env python3
"""Current Time (0x1805) and Location and Navigation (0x1819) -> BLE GSS PASS.

Runs ON rpi001 (UB500 + bleak + the D-Bus passkey agent). The contract is
BLE_API.md 3.3 of the components repo (ble_manager); the byte vectors are
its host tests'. A USB GNSS receiver on the DUT with a fix makes S4 check
the position against /api/gps; without one S4 checks the "no position"
notifications instead. Stages (state in /tmp/ble_gss_bench.json; a
baseline already there is KEPT across re-runs):

  configure : keep the settings; Bluetooth on with a passkey, `cts` and
              `lns` on, interface_manager.sta_ble_handover off so WiFi stays
              up as the witness; restart.
  ble       : S0 pairing closed, no bond: the two services are discovered
                 but nothing of them reads or subscribes on the plain link
              then pair, and
              S1 1805 and 1819 lie behind FFF0 (every FFF0 handle lower),
                 2A2B read + notify, 2A0F read, 2A6A read, 2A67 notify only
              S2 2A2B = the DUT's clock (GET /api/rtc) within 2 s, valid
                 date, adjust reason 0; 2A0F = 00 00
              S3 2A6A = 1D 00 10 00
              S4 2A67 subscribed for 10 s: 8 to 12 notifications, each
                 well formed; with a fix the position of /api/gps within
                 1e-5 degree, without one `00 00` each
              S5 2A2B subscribed, the clock set +1 h by hand (POST /api/rtc):
                 one notification with that time and adjust reason 02, then
                 the clock back: one more; a running clock notifies nothing
              S6 the link gone and back (bonded): the subscriptions are
                 the central's again (restored CCCDs), 2A67 notifies
  restore   : settings and the clock back, restart, no E line of ours, no
              reset but the planned ones -> BLE GSS RESTORED

  sudo env PYTHONPATH=/home/meatpi/.local/lib/python3.11/site-packages \\
      python3 -u ble_gss_pi.py --dut 10.42.1.41 [--stage configure|ble|restore]
"""
import argparse
import asyncio
import calendar
import json
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
from bleak import BleakClient  # noqa: E402
from stored_settings import as_stored, no_pairing_window  # noqa: E402
from ble_link import (api, bt_identity, clean, connect, find_dut, prep_adapter,  # noqa: E402
                      ring_errors, submit_and_wait, uuid16)

STATE = "/tmp/ble_gss_bench.json"
CTS, CT, LTI = uuid16(0x1805), uuid16(0x2A2B), uuid16(0x2A0F)
LNS, LNF, LS = uuid16(0x1819), uuid16(0x2A6A), uuid16(0x2A67)
KEPT = ("ble_manager", "interface_manager")
OWN = ("ble_manager", "rtc_manager")
fails = []


def check(name, ok, detail=""):
    print(("PASS" if ok else "FAIL") + f": {name}" + (f"  ({detail})" if detail != "" else ""), flush=True)
    if not ok:
        fails.append(name)
    return ok


def settings(ip, comp):
    return as_stored(clean(api(ip, "/api/settings/" + comp)[1]), comp, lambda: api(ip, "/api/settings/backup")[1])


def put(ip, comp, doc):
    st, body = api(ip, "/api/settings/" + comp, "PUT", doc)
    return check(f"settings of {comp} taken", st == 200, "" if st == 200 else f"{st} {body}")


def cts_epoch(v):
    """(epoch s or None when "not known", fractions/256, adjust reason)"""
    y, mo, d, h, mi, s, _dow, frac, adj = struct.unpack("<HBBBBBBBB", bytes(v))
    if y == 0 or mo == 0 or d == 0:
        return None, frac, adj
    return calendar.timegm((y, mo, d, h, mi, s)), frac, adj


def parse_ls(v):
    """Location and Speed into a dict, or None when malformed."""
    v = bytes(v)
    if len(v) < 2:
        return None
    flags = struct.unpack_from("<H", v)[0]
    out, at = {"flags": flags, "status": (flags >> 7) & 3}, 2
    try:
        if flags & 1:
            out["speed_kmph"] = struct.unpack_from("<H", v, at)[0] * 0.036
            at += 2
        if flags & 2:
            return None                       # total distance: never sent
        if flags & 4:
            lat, lon = struct.unpack_from("<ii", v, at)
            out["lat"], out["lon"] = lat / 1e7, lon / 1e7
            at += 8
        if flags & 8:
            out["alt_m"] = int.from_bytes(v[at:at + 3], "little", signed=True) / 100
            at += 3
        if flags & 16:
            out["heading"] = struct.unpack_from("<H", v, at)[0] / 100
            at += 2
    except struct.error:
        return None
    return out if at == len(v) and not flags & 0xFE62 else None


def dut_epoch(ip):
    st, r = api(ip, "/api/rtc")
    return calendar.timegm(time.strptime(r["time"], "%Y-%m-%dT%H:%M:%SZ")), r


async def plain_link(name, identity, ip):
    """S0: no bond, pairing closed; a plain link reads and subscribes nothing."""
    api(ip, "/api/ble/pairing", "POST", {"open": False})
    from ble_link import _find  # noqa: PLC0415
    target = await _find(name, identity, False, [])
    if not check("S0 the DUT advertises", target is not None):
        return
    client = BleakClient(target, timeout=30.0)
    try:
        await client.connect()
        ch = {c.uuid: c for s in client.services for c in s.characteristics}
        check("S0 the services are discovered on a plain link", CT in ch and LS in ch, sorted(ch)[:4])
        for what, coro in (("read 2A2B", client.read_gatt_char(CT)),
                           ("subscribe 2A67", client.start_notify(LS, lambda *_: None))):
            try:
                await asyncio.wait_for(coro, 15)
                ok, detail = False, "it worked"
            except Exception as e:  # noqa: BLE001
                ok, detail = True, (str(e) or type(e).__name__)[:80]
            check(f"S0 {what} refused on a plain link", ok, detail)
    finally:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass
    api(ip, "/api/ble/pairing", "POST", {"open": True})


async def ble_leg(saved, ip, passkey, nm_profile):
    identity = bt_identity(saved["sta_mac"])
    name = f"WiC_{saved['device_id']}"
    prep_adapter(identity, nm_profile, drop_bond=True)   # the table has new services
    await plain_link(name, identity, ip)
    client, _cap = await connect(name, identity, passkey, bonded=False)
    try:
        svcs = {s.uuid: s for s in client.services}
        ch = {c.uuid: c for s in client.services for c in s.characteristics}
        fff0 = [c.handle for s in client.services if s.uuid == uuid16(0xFFF0) for c in s.characteristics]
        gss = [c.handle for u in (CTS, LNS) if u in svcs for c in svcs[u].characteristics]
        check("S1 1805 and 1819 are there", CTS in svcs and LNS in svcs, sorted(svcs))
        check("S1 they lie behind FFF0", fff0 and gss and max(fff0) < min(gss), f"FFF0 up to {max(fff0 or [0])}, ours from {min(gss or [0])}")
        props = {u: sorted(ch[u].properties) for u in (CT, LTI, LNF, LS) if u in ch}
        check("S1 the properties", props.get(CT) == ["notify", "read"] and props.get(LTI) == ["read"]
              and props.get(LNF) == ["read"] and props.get(LS) == ["notify"], props)

        now, r = dut_epoch(ip)
        ep, _frac, adj = cts_epoch(await client.read_gatt_char(CT))
        check("S2 2A2B is the DUT's clock", ep is not None and abs(ep - now) <= 2 and adj == 0 and r["valid"],
              f"{ep} vs {now}, reason {adj}, valid {r['valid']}")
        check("S2 2A0F says UTC, standard time", bytes(await client.read_gatt_char(LTI)) == b"\x00\x00")
        check("S3 2A6A", bytes(await client.read_gatt_char(LNF)) == bytes.fromhex("1d001000"))

        got = []
        await client.start_notify(LS, lambda _c, v: got.append(bytes(v)))
        await asyncio.sleep(10)
        await client.stop_notify(LS)
        parsed = [parse_ls(v) for v in got]
        check("S4 one a second", 8 <= len(got) <= 12, len(got))
        check("S4 every one well formed", all(p is not None for p in parsed), [v.hex() for v in got[:3]])
        st, gps = api(ip, "/api/gps")
        if st == 200 and gps.get("valid"):
            last = parsed[-1] or {}
            check("S4 the position of /api/gps", last.get("status") == 1
                  and abs(last.get("lat", 99) - gps["latitude"]) < 1e-5
                  and abs(last.get("lon", 999) - gps["longitude"]) < 1e-5, f"{last} vs {gps}")
        else:
            print("WARN: no fix on the DUT: S4 checks the no-position notifications", flush=True)
            check("S4 no fix: `00 00` each", all(v == b"\x00\x00" for v in got), [v.hex() for v in got[:3]])

        notes = []
        await client.start_notify(CT, lambda _c, v: notes.append(bytes(v)))
        await asyncio.sleep(3)
        check("S5 a running clock notifies nothing", not notes, [v.hex() for v in notes])
        target = int(time.time()) + 3600
        api(ip, "/api/rtc", "POST", {"epoch": target})
        await asyncio.sleep(3)
        first = [cts_epoch(v) for v in notes]
        check("S5 one notification for the set, reason 02", len(first) == 1 and first[0][0] is not None
              and abs(first[0][0] - target) <= 3 and first[0][2] == 2, first)
        api(ip, "/api/rtc", "POST", {"epoch": int(time.time())})
        await asyncio.sleep(3)
        check("S5 one more for the set back", len(notes) == 2, [v.hex() for v in notes])
    finally:
        await client.disconnect()
    await asyncio.sleep(3)
    client, _cap = await connect(name, identity, passkey, bonded=True)
    try:
        got = []
        await client.start_notify(LS, lambda _c, v: got.append(bytes(v)))
        await asyncio.sleep(5)
        check("S6 bonded again: 2A67 notifies", len(got) >= 3, len(got))
    finally:
        await client.disconnect()


def stage_configure(ip, passkey):
    st, status = api(ip, "/api/status")
    info = api(ip, "/api/info")[1]
    if os.path.exists(STATE):
        saved = json.load(open(STATE))
        print(f"  baseline kept from {STATE}", flush=True)
    else:
        saved = {c: settings(ip, c) for c in KEPT}
        saved.update({"device_id": info.get("device_id", ""), "sta_mac": info.get("mac", ""),
                      "unexpected": status.get("unexpected_resets", 0)})
        json.dump(saved, open(STATE, "w"))
    if not check("configure: cts and lns in this firmware", "cts" in saved["ble_manager"]
                 and "lns" in saved["ble_manager"], saved["device_id"]):
        return ip
    b = no_pairing_window(dict(saved["ble_manager"]))
    b.update({"enabled": True, "passkey": passkey, "cts": True, "lns": True})
    put(ip, "ble_manager", b)
    put(ip, "interface_manager", dict(saved["interface_manager"], sta_ble_handover=False))
    nip, _ = submit_and_wait(ip, saved["device_id"], status.get("boot_count"))
    check("configure: the unit is back", nip is not None, nip)
    return nip or ip


def stage_restore(hint):
    if not os.path.exists(STATE):
        print("nothing to restore", flush=True)
        return
    saved = json.load(open(STATE))
    ip, st = find_dut(saved.get("ip") or hint, saved["device_id"], window=150)
    if not check("restore: the unit answers", ip is not None, ip):
        print(f"RESTORE SKIPPED: the settings as found are in {STATE}", flush=True)
        return
    api(ip, "/api/rtc/sync", "POST", timeout=40)
    own, _other, errs = ring_errors(ip)
    mine = [e for e in errs or [] if any(t in e for t in OWN)]
    check("restore: no E line of ours", own is not None and not own and not mine, (own or [])[:2] + mine[:2])
    ok = all([put(ip, c, saved[c]) for c in KEPT])
    nip, st2 = submit_and_wait(ip, saved["device_id"], st.get("boot_count"))
    ok = check("restore: the unit is back", nip is not None, nip) and ok
    if nip:
        for c in KEPT:
            ok = check(f"restore: {c} as found", settings(nip, c) == saved[c]) and ok
        check("restore: no reset but the planned ones", st2.get("unexpected_resets", 0) == saved["unexpected"],
              f"{saved['unexpected']} at the start, {st2.get('unexpected_resets')} now")
    if ok:
        os.replace(STATE, STATE + ".done")
        print("BLE GSS RESTORED", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dut", default="10.42.1.41")
    ap.add_argument("--stage", choices=["all", "configure", "ble", "restore"], default="all")
    ap.add_argument("--passkey", type=int, default=421337)
    ap.add_argument("--nm-profile", default="wican-bench-ap")
    a = ap.parse_args()
    ip = a.dut
    if a.stage in ("all", "configure"):
        ip = stage_configure(ip, a.passkey)
        saved = json.load(open(STATE))
        saved["ip"] = ip
        json.dump(saved, open(STATE, "w"))
    if a.stage in ("all", "ble"):
        saved = json.load(open(STATE))
        try:
            asyncio.run(ble_leg(saved, saved.get("ip") or ip, a.passkey, a.nm_profile))
        except Exception as e:  # noqa: BLE001
            check("the bench could go on", False, f"{type(e).__name__}: {e}"[:200])
        print("BLE GSS FAIL: " + ", ".join(fails) if fails else "BLE GSS PASS", flush=True)
    if a.stage in ("all", "restore"):
        stage_restore(ip)
    if a.stage in ("configure", "restore"):
        print(f"STAGE {a.stage} " + ("FAIL: " + ", ".join(fails) if fails else "OK"), flush=True)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
