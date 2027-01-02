#!/usr/bin/env python3
"""bixi_camera_profile.py — Local V5.2.1 / V5.5.1 Chromatix parser & RWCTAB03 / RWCISP02 exporter.

Reads the user's own on-device Xiaomi MIX Flip 2 (bixi) stock camera binaries from
/odm/lib64/camera (or /vendor/lib64/camera) and exports:
  - RWCTAB03 sensor register & power profiles for XNU /dev/annibale-camera:
      * Rear Wide OVX8000 (chip 0x5650): 2560x1920@30 RAW10 C-PHY 3-trio + VC1 2560x480 PDAF (mode 19)
      * Front OV32B40    (chip 0x3242): 3264x1836@30 RAW10 D-PHY 4-lane (mode 3)
  - RWCISP02 colour matrix (CCM), lens shading (LSC 17x13, mode-window cropped) & AWB reference lights.

Zero proprietary bytes are shipped in this repository; all blobs are generated locally on-device.

License: MIT / APSL-2.0
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import struct
import sys
import zlib
from pathlib import Path


PROFILE_HEADER = struct.Struct("<8s22I32s")
PROFILE_POWER = struct.Struct("<3I")
PROFILE_REG = struct.Struct("<HHBBBBI")
PROFILE_FIELDS = (
    "bytes", "sensor", "mode", "width", "height", "stride", "bayer",
    "lane_assign", "lane_count", "settle_count", "virtual_channel", "data_type",
    "output_pixel_clock", "line_length", "frame_length", "fps_milli",
    "init_count", "mode_count", "on_count", "off_count", "up_count", "down_count",
)
LSC_GRID = 17 * 13
REFERENCE_CCTS = (10000.0, 7500.0, 6500.0, 5000.0, 4150.0, 4000.0, 3800.0, 2850.0, 2300.0, 1900.0)


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise ValueError(msg)


class ChromatixV5:
    """Parser for Qualcomm Chromatix Parameter Parser V5.x (V5.2.1 / V5.5.1) binary containers."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        _require(len(data) >= 216, "short Chromatix V5 header")
        _require(data.startswith(b"QTI Chromatix Header\0"), "invalid Chromatix header signature")
        label = data[0x28:0x60].split(b"\0", 1)[0]
        _require(label.startswith(b"Parameter Parser V5."), f"unsupported parser version: {label!r}")
        _require(self.words(data, 0x1C, 1)[0] == len(data) - 4, "declared module length mismatch")
        _require(self.words(data, len(data) - 4, 1)[0] == zlib.crc32(data[:-4]), "module CRC32 mismatch")
        _require(struct.unpack_from("<HHI", data, 0x20) == (5, 0, 0), "unsupported V5 binary version")
        sec_count = self.words(data, 0xA4, 1)[0]
        _require(sec_count == 4, f"unexpected V5 section count: {sec_count}")

        sections: dict[int, tuple[int, int]] = {}
        end = 216
        for i in range(4):
            kind, off, size = self.words(data, 0xA8 + i * 12, 3)
            _require(kind not in sections and off == end and size <= len(data) - 4 - off, "section bounds/order")
            sections[kind] = (off, size)
            end = off + size
        _require(end == len(data) - 4 and set(sections) == {0, 1, 2, 3}, "section coverage")

        self.pool, self.pool_size = sections[1]
        self.named: dict[str, tuple[int, int]] = {}
        self.named_list: list[tuple[str, tuple[int, int]]] = []
        off, size = sections[0]
        _require(size % 60 == 0, "named symbol stride")
        for at in range(off, off + size, 60):
            raw_name = data[at + 4:at + 36]
            _require(b"\0" in raw_name, "symbol name terminator")
            name = raw_name.split(b"\0", 1)[0].decode("latin1")
            fields = self.words(data, at + 36, 6)
            self.bounds(fields[3], fields[4])
            self.named_list.append((name, (fields[3], fields[4])))
            if name not in self.named:
                self.named[name] = (fields[3], fields[4])

        self.numeric: dict[int, tuple[int, int, int]] = {}
        off, size = sections[3]
        _require(size % 16 == 0, "numeric symbol stride")
        for at in range(off, off + size, 16):
            sid, ref, length, canonical = self.words(data, at, 4)
            _require(sid not in self.numeric, "duplicate numeric symbol")
            self.bounds(ref, length)
            self.numeric[sid] = (ref, length, canonical)

    @staticmethod
    def words(raw: bytes, offset: int, count: int) -> tuple[int, ...]:
        _require(0 <= offset <= len(raw) and count * 4 <= len(raw) - offset, "field outside buffer")
        return struct.unpack_from("<" + "I" * count, raw, offset)

    def bounds(self, ref: int, size: int) -> None:
        _require(0 <= ref <= self.pool_size and 0 <= size <= self.pool_size - ref, "pool bounds")

    def value(self, sid: int, expected: int | None = None) -> bytes:
        _require(sid in self.numeric, f"missing numeric symbol {sid}")
        ref, size, _ = self.numeric[sid]
        _require(expected is None or size == expected, f"referenced size {size} != {expected}")
        return self.data[self.pool + ref:self.pool + ref + size]

    def array_auto(self, raw: bytes, offset: int, allowed_strides: tuple[int, ...]) -> list[bytes]:
        count, sid = self.words(raw, offset, 2)
        blob = self.value(sid)
        if count == 0:
            _require(len(blob) == 0, "non-empty zero-count array")
            return []
        _require(len(blob) % count == 0, "array size not divisible by count")
        stride = len(blob) // count
        _require(stride in allowed_strides, f"unsupported array stride {stride} (expected {allowed_strides})")
        return [blob[i * stride:(i + 1) * stride] for i in range(count)]

    def optional(self, raw: bytes, offset: int, width: int | None = None) -> bytes | None:
        present, sid = self.words(raw, offset, 2)
        _require(present in (0, 1), "optional presence flag")
        payload = self.value(sid)
        if not present:
            return None
        _require(width is None or len(payload) == width, "optional payload width")
        return payload

    def optional_u32(self, raw: bytes, offset: int) -> int | None:
        payload = self.optional(raw, offset, 4)
        return None if payload is None else self.words(payload, 0, 1)[0]

    def reg_settings(self, raw: bytes, offset: int) -> list[dict]:
        out = []
        for entry in self.array_auto(raw, offset, (56,)):
            w = self.words(entry, 0, 14)
            dcnt, dsid = w[7:9]
            _require(dcnt > 0 and w[11] <= 4, "register op/count")
            _require(w[9] in (1, 2, 3, 4) and w[10] in (1, 2, 3, 4), "register addr/data width")
            vals = list(self.words(self.value(dsid, dcnt * 4), 0, dcnt))
            slave_b = self.optional(entry, 0, 2)
            slave = None if slave_b is None else struct.unpack("<H", slave_b)[0]
            extras = [self.optional(entry, at) for at in (8, 16)]
            out.append({
                "slaveAddr": slave,
                "registerAddr": w[6],
                "registerData": vals,
                "regAddrType": w[9],
                "regDataType": w[10],
                "operation": w[11],
                "delayUs": self.optional_u32(entry, 48) or 0,
                "extras": extras,
            })
        return out

    def inspect_sensor(self) -> dict:
        _require("sensorDriverData" in self.named and "cameraModuleData" in self.named, "missing sensor symbols")
        ref, size = self.named["sensorDriverData"]
        _require(size >= 600, f"unexpected sensorDriverData size {size}")
        drv = self.data[self.pool + ref:self.pool + ref + size]
        name_len, name_sid = self.words(drv, 12, 2)
        sname = self.value(name_sid, name_len).rstrip(b"\0").decode("ascii")
        id_keys = (
            "slaveAddress", "regAddrType", "regDataType",
            "sensorIdRegAddr", "sensorId", "sensorIdMask", "i2cFrequencyMode",
        )
        identity = dict(zip(id_keys, self.words(drv, 64, 7)))

        powers = {}
        for label, off in (("powerUp", 108), ("powerDown", 116)):
            powers[label] = [
                dict(zip(("configType", "configValue", "delayMs"), self.words(p, 0, 3)))
                for p in self.array_auto(drv, off, (12,))
            ]

        cref, csize = self.named["cameraModuleData"]
        cam = self.data[self.pool + cref:self.pool + cref + csize]
        configs = self.array_auto(cam, 12, (246,))
        _require(len(configs) == 1, "expected single module config")
        lane_b = self.optional(configs[0], 0x76, 2)
        combo_b = self.optional(configs[0], 0x7E, 1)
        _require(lane_b is not None and combo_b == b"\x00", "unsupported PHY lane/combo config")
        lane_assign = struct.unpack("<H", lane_b)[0]

        inits = self.array_auto(drv, 564, (20,))
        _require(len(inits) == 1 and self.words(inits[0], 0, 1)[0] == 0, "unexpected initSettings count/version")
        init_regs = self.reg_settings(inits[0], 12)

        res_infos = self.array_auto(drv, 324, (16,))
        _require(len(res_infos) == 1, "unexpected resolutionInfo count")
        raw_modes = self.array_auto(res_infos[0], 8, (408, 416))
        modes = []
        for idx, md in enumerate(raw_modes):
            w = self.words(md, 0, 40)
            streams = []
            for st in self.array_auto(md, 28, (84,)):
                sf = self.words(st, 0, 9)
                vcs = [self.words(v, 0, 1)[0] for v in self.array_auto(st, 0, (4,))]
                streams.append({
                    "virtualChannel": vcs,
                    "dataType": sf[2],
                    "xStart": sf[3],
                    "yStart": sf[4],
                    "width": sf[5],
                    "height": sf[6],
                    "bitWidth": sf[7],
                    "streamType": sf[8],
                })
            fps = struct.unpack_from("<d", md, 72)[0]
            _require(math.isfinite(fps) and fps > 0, f"invalid fps at mode {idx}")
            mipi_off = 300 if len(md) == 416 else 292
            mipi_flags = self.array_auto(md, mipi_off, (4,))
            modes.append({
                "index": idx,
                "cfa": w[6],
                "streams": streams,
                "llp": w[11],
                "fll": w[12],
                "pclk": w[15],
                "hBin": w[16],
                "vBin": w[17],
                "fps": fps,
                "laneCount": w[24],
                "settleTimeNs": w[31],
                "is3Phase": w[32],
                "mipiFlags": len(mipi_flags),
                "raw": md,
            })

        return {
            "source_sha256": hashlib.sha256(self.data).hexdigest(),
            "sensorName": sname,
            "identity": identity,
            "laneAssign": lane_assign,
            "powerUp": powers["powerUp"],
            "powerDown": powers["powerDown"],
            "initRegs": init_regs,
            "streamOnRegs": self.reg_settings(drv, 492),
            "streamOffRegs": self.reg_settings(drv, 500),
            "modes": modes,
        }


def _pack_regs(settings: list[dict], *, allow_16bit: bool = False) -> tuple[bytearray, int]:
    """Pack Chromatix register list into RWCTAB03 entries.

    For 16-bit Samsung sensors (e.g. S5KJN5), a trailing standby poll (operation == 4)
    is folded into a safe 10 ms settling delay on the preceding register write so the
    kernel table executor stays strictly single-write and bounded.
    """
    packed: list[list[int]] = []
    for s in settings:
        _require(s["slaveAddr"] is None and all(x is None for x in s["extras"]), "unsupported register options")
        if allow_16bit and s["operation"] == 4 and len(s["registerData"]) == 1:
            if packed:
                packed[-1][6] = min(20000, max(packed[-1][6], 10000))
            continue
        allowed_dt = (1, 2) if allow_16bit else (1,)
        _require(
            s["regAddrType"] == 2
            and s["regDataType"] in allowed_dt
            and s["operation"] == 0
            and len(s["registerData"]) == 1,
            f"unsupported register entry: addrType={s['regAddrType']} dataType={s['regDataType']} op={s['operation']}",
        )
        delay = int(s["delayUs"])
        _require(0 <= delay <= 20000, f"register delay out of safe range: {delay}")
        val = int(s["registerData"][0])
        if s["regDataType"] == 1:
            _require(0 <= val <= 0xFF, f"8-bit register value out of range: {val}")
        else:
            _require(0 <= val <= 0xFFFF, f"16-bit register value out of range: {val}")
        packed.append([int(s["registerAddr"]), val, 2, int(s["regDataType"]), 0, 0, delay])
    out = bytearray()
    for row in packed:
        out += PROFILE_REG.pack(*row)
    return out, len(packed)


def export_bixi_profile(data: bytes, role: str) -> tuple[bytes, dict]:
    """Export bixi rear-wide OVX8000 (mode 19), front OV32B40 (mode 1), or rear-ultra S5KJN5 (mode 5) as RWCTAB03."""
    _require(role in ("wide", "front", "ultra"), f"unsupported camera role: {role}")
    mod = ChromatixV5(data)
    info = mod.inspect_sensor()
    ident = info["identity"]
    allow_16bit = False

    if role == "wide":
        _require(ident["sensorId"] == 0x5650 and ident["slaveAddress"] == 0x20,
                 f"wide sensor identity mismatch: {ident}")
        target_mode = None
        for md in info["modes"]:
            s0 = md["streams"][0]
            if (
                len(md["streams"]) == 2
                and s0["virtualChannel"] == [0]
                and s0["dataType"] == 0x2B
                and s0["bitWidth"] == 10
                and s0["width"] == 2560
                and s0["height"] == 1920
                and md["is3Phase"] == 1
                and md["laneCount"] == 3
                and md["cfa"] == 4
                and md["streams"][1]["virtualChannel"] == [1]
                and md["streams"][1]["dataType"] == 0x2B
                and md["streams"][1]["width"] == 2560
                and md["streams"][1]["height"] == 480
            ):
                target_mode = md
                break
        _require(target_mode is not None, "could not find OVX8000 2560x1920@30 C-PHY RAW10 + PDAF mode")
        sensor_id = 1
        expected_mode_idx = target_mode["index"]
    elif role == "front":
        _require(ident["sensorId"] == 0x3242 and ident["slaveAddress"] == 0x20,
                 f"front sensor identity mismatch: {ident}")
        target_mode = None
        for md in info["modes"]:
            s0 = md["streams"][0]
            if (
                len(md["streams"]) == 1
                and len(s0["virtualChannel"]) >= 1
                and 0 <= s0["virtualChannel"][0] <= 3
                and s0["dataType"] == 0x2B
                and s0["bitWidth"] == 10
                and s0["width"] == 3264
                and s0["height"] == 2448
                and md["fll"] >= 5000
                and md["is3Phase"] == 0
                and md["laneCount"] == 4
                and md["cfa"] == 1
                and abs(md["fps"] - 30.0) < 1.0
            ):
                target_mode = md
                break
        _require(target_mode is not None, "could not find OV32B40 3264x2448@30 linear D-PHY RAW10 mode")
        sensor_id = 2
        expected_mode_idx = target_mode["index"]
    else:
        _require(ident["sensorId"] == 0x38E5 and ident["slaveAddress"] == 0x7A,
                 f"ultra sensor identity mismatch: {ident}")
        target_mode = None
        for md in info["modes"]:
            s0 = md["streams"][0]
            if (
                len(md["streams"]) >= 1
                and s0["virtualChannel"] == [0]
                and s0["dataType"] == 0x2B
                and s0["bitWidth"] == 10
                and s0["width"] == 4096
                and s0["height"] == 3072
                and md["is3Phase"] == 0
                and md["laneCount"] == 4
                and md["cfa"] == 2
                and md["hBin"] == 2
                and md["vBin"] == 2
                and abs(md["fps"] - 30.0) < 1.0
            ):
                target_mode = md
                break
        _require(target_mode is not None, "could not find S5KJN5 4096x3072@30 D-PHY RAW10 full-FOV mode")
        sensor_id = 3
        expected_mode_idx = target_mode["index"]
        allow_16bit = True

    _require(target_mode["mipiFlags"] == 0, "unverified PHY MIPI flags on selected mode")
    mode_regs = mod.reg_settings(target_mode["raw"], 140)
    tables = (info["initRegs"], mode_regs, info["streamOnRegs"], info["streamOffRegs"])
    powers = (info["powerUp"], info["powerDown"])

    payload = bytearray()
    for seq in powers:
        for e in seq:
            payload += PROFILE_POWER.pack(e["configType"], e["configValue"], e["delayMs"])
    table_counts: list[int] = []
    for tbl in tables:
        chunk, cnt = _pack_regs(tbl, allow_16bit=allow_16bit)
        payload += chunk
        table_counts.append(cnt)

    stream = target_mode["streams"][0]
    _require(stream["width"] % 4 == 0, "RAW10 width not multiple of 4")
    row_bytes = stream["width"] * 5 // 4
    stride = (row_bytes + 15) & ~15
    _require(stride * stream["height"] <= 16 * 1024 * 1024, "RAW10 frame exceeds 16 MiB slot")
    bayer = {1: 3, 2: 2, 3: 1, 4: 0}[target_mode["cfa"]]
    primary_vc = stream["virtualChannel"][0]

    fields = (
        PROFILE_HEADER.size + len(payload),
        sensor_id,
        expected_mode_idx,
        stream["width"],
        stream["height"],
        stride,
        bayer,
        info["laneAssign"],
        target_mode["laneCount"],
        target_mode["settleTimeNs"],
        primary_vc,
        stream["dataType"],
        target_mode["pclk"],
        target_mode["llp"],
        target_mode["fll"],
        round(target_mode["fps"] * 1000),
        *table_counts,
        *(len(p) for p in powers),
    )
    blob = PROFILE_HEADER.pack(b"RWCTAB03", *fields, bytes.fromhex(info["source_sha256"])) + payload
    summary = dict(zip(PROFILE_FIELDS, fields))
    summary.update(
        role=role,
        sensor_name=info["sensorName"],
        source_sha256=info["source_sha256"],
        profile_sha256=hashlib.sha256(blob).hexdigest(),
        frame_bytes=stride * stream["height"],
    )
    return bytes(blob), summary


def _mode_crop_window(module_data: bytes, mode_index: int) -> tuple[float, float, float, float]:
    info = ChromatixV5(module_data).inspect_sensor()
    whole = info["modes"][0]
    mode = info["modes"][mode_index]
    a, s = whole["streams"][0], mode["streams"][0]
    _require(whole["hBin"] == 1 and whole["vBin"] == 1 and a["xStart"] == 0 and a["yStart"] == 0,
             "mode 0 is not unbinned full sensor")
    h, v = mode["hBin"], mode["vBin"]
    part = (
        s["xStart"] * h / a["width"],
        s["yStart"] * v / a["height"],
        s["width"] * h / a["width"],
        s["height"] * v / a["height"],
    )
    _require(part[0] + part[2] <= 1.0001 and part[1] + part[3] <= 1.0001, "mode crop exceeds sensor bounds")
    return part


def _crop_lsc_grids(grids: tuple[float, ...], part: tuple[float, float, float, float]) -> list[float]:
    left, top, width, height = part
    out: list[float] = []
    for c in range(4):
        g = grids[c * LSC_GRID:(c + 1) * LSC_GRID]
        for j in range(13):
            y = (top + height * j / 12.0) * 12.0
            y0 = min(max(int(y), 0), 11)
            fy = y - y0
            for i in range(17):
                x = (left + width * i / 16.0) * 16.0
                x0 = min(max(int(x), 0), 15)
                fx = x - x0
                at = y0 * 17 + x0
                val = (g[at] * (1.0 - fx) + g[at + 1] * fx) * (1.0 - fy) + (
                    g[at + 17] * (1.0 - fx) + g[at + 18] * fx
                ) * fy
                out.append(val)
    return out


def _clamp_lsc_grids(vals: list[float] | tuple[float, ...], max_gain: float = 2.25) -> list[float]:
    """Soft-compress extreme corner LSC gains for software ISP without hardware ANR/TNR.

    Stock OV32B40 lsc502_tfe_v2 reaches 6.45x at corners under low lux (relying on
    Qualcomm IPE ANR/TNR to clean amplified noise and risking int16 gain overflow in
    camera_isp_video.inc). Compressing (v - 1.0) proportionally into [1.0, max_gain]
    preserves smooth vignetting roll-off while eliminating corner noise explosions.
    """
    g_max = max(vals)
    if g_max <= max_gain or g_max <= 1.0:
        return list(vals)
    scale = (max_gain - 1.0) / (g_max - 1.0)
    return [1.0 + (v - 1.0) * scale if v > 1.0 else v for v in vals]


def export_bixi_tuning(tuned_data: bytes, module_data: bytes | None = None, mode_index: int | None = None) -> tuple[bytes, dict]:
    """Export V5.2.1 / V5.5.1 Chromatix tuning binary to RWCISP02."""
    mod = ChromatixV5(tuned_data)

    def first_named(name: str) -> bytes:
        for n, (ref, size) in mod.named_list:
            if n == name:
                return mod.data[mod.pool + ref:mod.pool + ref + size]
        raise ValueError(f"missing tuning symbol {name}")

    def children(node: tuple) -> list[tuple]:
        raw = mod.value(node[3])
        return [struct.unpack_from("<2f4I", raw, 24 * i) for i in range(node[2])]

    def depth(node: tuple) -> int:
        return 0 if node[2] == 0 else 1 + depth(children(node)[0])

    def _is_lux_cct_sens_tree(node: tuple) -> bool:
        """Detect V5.5.1 3-level Lux -> CCT -> Sensitivity/Gain trees (e.g. bixi OV32B40 cc14_ipe_v2)."""
        if depth(node) != 3:
            return False
        lux_nodes = children(node)
        if not lux_nodes:
            return False
        max_lux = max(n[1] for n in lux_nodes)
        cct_nodes = [c for ln in lux_nodes for c in children(ln)]
        if not cct_nodes:
            return False
        max_cct = max(c[1] for c in cct_nodes)
        sens_nodes = [s for cn in cct_nodes for s in children(cn)]
        if not sens_nodes:
            return False
        max_sens = max(s[1] for s in sens_nodes)
        return max_lux <= 1200.0 and max_cct >= 3000.0 and max_sens <= 200.0

    def parse_tree(name: str, floats: int) -> list:
        hdr = first_named(name)
        root_sid = struct.unpack_from("<I", hdr, len(hdr) - 4)[0]
        raw_root = mod.value(root_sid)
        _require(len(raw_root) >= 24 and len(raw_root) % 24 == 0, f"{name}: invalid root node buffer {len(raw_root)}")
        roots = [struct.unpack_from("<2f4I", raw_root, 24 * i) for i in range(len(raw_root) // 24)]
        node = next((n for n in roots if n[0] <= 0 <= n[1]), roots[0])
        while depth(node) > 2:
            if _is_lux_cct_sens_tree(node):
                break
            nodes = children(node)
            node = next(
                (n for n in nodes if n[0] <= 1 <= n[1]),
                next((n for n in nodes if n[0] <= 0 <= n[1]), nodes[0]),
            )
        if _is_lux_cct_sens_tree(node):
            result = []
            for lux in children(node):
                cct_list = []
                for c in children(lux):
                    snodes = children(c)
                    leaf = next((sn for sn in snodes if sn[0] <= 1.0 <= sn[1]), snodes[0])
                    cct_list.append((c[0], c[1], struct.unpack_from("<%df" % floats, mod.value(leaf[5]))))
                result.append((lux[0], lux[1], cct_list[:6]))
            return result[:6]
        return [
            (
                lux[0],
                lux[1],
                [(c[0], c[1], struct.unpack_from("<%df" % floats, mod.value(c[5]))) for c in children(lux)[:6]],
            )
            for lux in children(node)[:6]
        ]

    ccm = parse_tree("cc14_ipe_v2", 9)
    lsc = parse_tree("lsc502_tfe_v2", 4 * LSC_GRID)
    for _, _, ranges in lsc:
        for _, _, grids in ranges:
            _require(all(0.85 <= grids[c * LSC_GRID + LSC_GRID // 2] <= 1.15 for c in range(4)),
                     "LSC center gain sanity check failed")
    for _, _, ranges in ccm:
        for _, _, m in ranges:
            _require(all(abs(sum(m[3 * r:3 * r + 3]) - 1.0) <= 0.05 for r in range(3)),
                     "CCM row sum sanity check failed")

    part = None
    if module_data is not None and mode_index is not None:
        part = _mode_crop_window(module_data, mode_index)
        lsc = [
            (lf, lt, [(cf, ct, _clamp_lsc_grids(_crop_lsc_grids(v, part))) for cf, ct, v in ranges])
            for lf, lt, ranges in lsc
        ]
    else:
        lsc = [
            (lf, lt, [(cf, ct, _clamp_lsc_grids(v)) for cf, ct, v in ranges])
            for lf, lt, ranges in lsc
        ]

    ref_raw = first_named("refPtV1")
    f = struct.unpack("<%df" % (len(ref_raw) // 4), ref_raw)
    pts = [(f[i], f[i + 1]) for i in range(6, len(f) - 1, 2) if f[i] > 0 and f[i + 1] > 0]
    refs = [(rg, bg, cct) for (rg, bg), cct in zip(pts, REFERENCE_CCTS)] if len(pts) == len(REFERENCE_CCTS) else []

    out = bytearray(b"RWCISP02")
    for tree in (ccm, lsc):
        out += struct.pack("<I", len(tree))
        for lf, lt, ranges in tree:
            out += struct.pack("<2fI", lf, lt, len(ranges))
            for cf, ct, vals in ranges:
                out += struct.pack("<2f%df" % len(vals), cf, ct, *vals)
    out += struct.pack("<I", len(refs))
    for rg, bg, cct in refs:
        out += struct.pack("<3f", rg, bg, cct)

    lsc_max_out = max((max(v) for _, _, ranges in lsc for _, _, v in ranges), default=1.0)
    summary = {
        "bytes": len(out),
        "ccm_lux_ranges": len(ccm),
        "lsc_lux_ranges": len(lsc),
        "lsc_max_gain": round(lsc_max_out, 3),
        "ref_lights": len(refs),
        "crop_window": part,
    }
    return bytes(out), summary


def main() -> None:
    ap = argparse.ArgumentParser(description="Export bixi RWCTAB03 sensor profile or RWCISP02 tuning file")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_prof = sub.add_parser("profile", help="Export RWCTAB03 profile from stock sensormodule .bin")
    p_prof.add_argument("--role", choices=("wide", "front", "ultra"), required=True)
    p_prof.add_argument("module_bin", type=Path)
    p_prof.add_argument("output_tab", type=Path)

    p_tune = sub.add_parser("tuning", help="Export RWCISP02 tuning from stock tuned .bin")
    p_tune.add_argument("tuned_bin", type=Path)
    p_tune.add_argument("output_isp", type=Path)
    p_tune.add_argument("--module-bin", type=Path, default=None)
    p_tune.add_argument("--mode", type=int, default=None)

    args = ap.parse_args()
    if args.cmd == "profile":
        blob, summary = export_bixi_profile(args.module_bin.read_bytes(), args.role)
        args.output_tab.write_bytes(blob)
        print(json.dumps(summary, indent=2))
    else:
        mod_bytes = args.module_bin.read_bytes() if args.module_bin else None
        blob, summary = export_bixi_tuning(args.tuned_bin.read_bytes(), mod_bytes, args.mode)
        args.output_isp.write_bytes(blob)
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
