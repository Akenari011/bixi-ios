#!/usr/bin/env python3
"""bixi_phone_assemble.py — Pure on-device (PC-free) iOS 26.6.2 (23G90) assembler for Xiaomi MIX Flip 2 (bixi).

Reuses the open-source userland skeleton, APFS generator (mkapfs.py), AEA decryptor, and
payload containerizer from the pinned HackiOS SM8750 release while adapting firmware and
boot parameters for bixi (SM8750-AB, 1224x2912 inner OLED, Synaptics S3910 touch, Adreno 830).

Subcommands:
  ipsw           Download & decrypt official Apple iPhone18,3 26.6.2 (23G90) os/systemos/appos DMGs
  write-darwin   Write unmodified os.dmg + systemos.dmg + appos.dmg to /dev/block/by-name/darwin
  format-var     Format /dev/block/by-name/darwin_var as an empty APFS Data volume (idempotent)
  build-payload  Build bixi root.apfs + final Stage 2 XNUP bixi-xnu.payload for win_esp

Zero proprietary files are shipped in this repository: iOS disk images are downloaded directly
from Apple's official CDN by the user's device, and GPU/VPU firmware is read locally from /odm.

License: MIT / APSL-2.0
"""
import argparse
import base64
import ctypes
import ctypes.util
import hashlib
import json
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

os.environ.setdefault("CRYPTOGRAPHY_OPENSSL_NO_LEGACY", "1")
if os.environ.get("BIXI_PY_WRAPPER"):
    sys.executable = os.environ["BIXI_PY_WRAPPER"]

DMGS = ("os", "systemos", "appos")
DARWIN_OFFSETS_4K = {
    "os": 0,
    "systemos": 2382336,
    "appos": 3666944,
}
# Required local WCN7860 (peach_v2) firmware files on bixi (/vendor/firmware_mnt/image/peach/)
BIXI_WIFI_REQUIRED_FW = (
    "amss20.bin",
    "aux_ucode20.elf",
    "phy_ucode20.elf",
    "qdss_trace_config_v2.cfg",
    "regdb.bin",
    "bdwlan.elf",
)
BIXI_WIFI_OPTIONAL_FW = ("bd_o8.elf",)
BIXI_AMSS20_EXPECTED_SIZE = 6930496
# Local WCN7860 Bluetooth firmware files on bixi (/vendor/bt_firmware/image/)
BIXI_BT_REQUIRED_FW = ("gngbtfw20.mbn", "gngbtnv20.bin")

# Local bixi stock camera Chromatix V5.5.1 binaries (/odm/lib64/camera or /vendor/lib64/camera)
BIXI_CAM_WIDE_MODULE = "com.qti.sensormodule.bixi_sunny_ovx8000_wide_i.bin"
BIXI_CAM_FRONT_MODULE = "com.qti.sensormodule.bixi_sunny_ov32b40_front_i.bin"
BIXI_CAM_ULTRA_MODULE = "com.qti.sensormodule.bixi_ofilm_s5kjn5_ultra_i.bin"
BIXI_CAM_WIDE_TUNED = "com.qti.tuned.bixi_sunny_ovx8000_wide_i.bin"
BIXI_CAM_FRONT_TUNED = "com.qti.tuned.bixi_sunny_ov32b40_front_i.bin"
BIXI_CAM_ULTRA_TUNED = "com.qti.tuned.bixi_ofilm_s5kjn5_ultra_i.bin"

# Hardware-verified Stage 5 SpringBoard + Cellular + Camera baseline for Xiaomi MIX Flip 2 (bixi):
#   - Core 7 + 7 cores (Core 0 stays with UEFI loader for live blackbox & block fallback)
#   - Native UFS 4.0 (ufs_native=1) + CPUCP SCMI cpufreq=1 (unlocks TSENS & 1100 MHz Adreno 830)
#   - Adreno 830 hardware Metal (adreno8=23, adreno8_return=0, gpu_log=0, metal=1)
#   - Synaptics S3910 inner touch (touchscreen=2, timed TLMM SPI) + PMK8550/PM8550 buttons=1
#   - Dual-cell BQ27Z561 battery (5165 mAh + bixi JEITA) + PMIH010X 170 Hz haptic + 3x CS35L43 audio
#   - Native-aspect 1224x2910 (@3x 408x970 pt) DPU 12.0 A/B zero-copy 120 Hz + centered Dynamic Island
#   - WCN7860 (peach_v2, 17cb:110e) Wi-Fi 7 + Bluetooth 5.4 (bt=4, bt_no_ibs=1, bt_baud=3200000)
#   - SM8750 X80 MPSS + IPA 5.5 + AppleBaseband/CommCenter bridge (modem=3 bb=1 ipa_data=1 bb_radio_diag=1)
#   - Stage 5 Camera: Rear Wide OVX8000 (CSIPHY1, mode 19 + PDAF + GT9764BER) & Front OV32B40 (CSIPHY4, mode 3, VC=2)
DEFAULT_BIXI_CMDLINE = (
    "boot_defaults=0 rootdev=md0 root_apfs=ufs_darwin launchd_unsecure_cache=1 "
    "autounlock=1 small_cores_after=0 bootcpu=7 cpus=7 dl_max=1 "
    "ufs=2 ufs_native=1 ufs_native_auto_hibern8=2 cpufreq=1 "
    "adreno8=23 adreno8_keep=1 adreno8_pause=0 adreno8_watch=0 "
    "adreno8_speed=14 adreno8_secure_preflight=4 gpu_coherent=1 metal=1 "
    "touchscreen=2 touch_poll_us=4000 buttons=1 battery=1 hv_haptic=4 "
    "fb_flip=2 fb_beat=0 fb_hz=120 fb_ca_hz=120 fbwidth=1224 fbheight=2910 fbpitch=460 fb_threads=4 "
    "pcie=10 pcie_power=1 pcie_sleep_clock=board pcie_smps_hpm=1 pcie_bt_en=1 "
    "pcie_aop_pdc=1 pcie_rddm=1 wifi_mlo=1 wifi_station=1 wifi_ba=1 wifi_lpi=3 wifi_awdl=0 wifi_card_sleep=0 "
    "bt=4 bt_no_ibs=1 bt_baud=3200000 "
    "modem=3 bb=1 ipa_data=1 bb_sim_activation=1 modem_nas_usage=2 bb_radio_diag=1 "
    "cam=5"
)


def say(msg: str) -> None:
    print(f"[bixi-ios] {msg}", flush=True)


def fmt_progress_bar(label: str, done: int, total: int, elapsed: float) -> str:
    mb_done = done / (1 << 20)
    speed = (done / elapsed) / (1 << 20) if elapsed > 0.2 else 0.0
    if total > 0:
        pct = min(100.0, done * 100.0 / total)
        mb_tot = total / (1 << 20)
        filled = int(pct / 10.0)
        bar = "#" * filled + "-" * (10 - filled)
        return f"\r{label} [{bar}] {pct:4.1f}% {mb_done:.0f}/{mb_tot:.0f}M {speed:.1f}M/s  "
    return f"\r{label} {mb_done:.0f}M {speed:.1f}M/s  "


class FileProgressMonitor:
    """Background 1 Hz compact live progress bar for portrait phone terminals."""

    def __init__(self, path: Path, total_bytes: int, label: str):
        self.path = path
        self.total = total_bytes
        self.label = label
        self.stop_evt = threading.Event()
        self.t0 = time.monotonic()
        self.base_bytes = path.stat().st_size if path.exists() else 0
        self.thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.stop_evt.set()
        self.thread.join(timeout=2.0)
        cur = self.path.stat().st_size if self.path.exists() else 0
        elapsed = max(0.01, time.monotonic() - self.t0)
        sess = max(0, cur - self.base_bytes)
        mb_done = cur / (1 << 20)
        speed = (sess / elapsed) / (1 << 20) if elapsed > 0.2 else 0.0
        status = "ERR" if exc_type else "OK"
        if self.total > 0:
            pct = min(100.0, cur * 100.0 / self.total)
            filled = int(pct / 10.0)
            bar = "#" * filled + "-" * (10 - filled)
            sys.stdout.write(
                f"\r{self.label} [{bar}] {pct:4.1f}% {mb_done:.0f}/{self.total / (1 << 20):.0f}M {speed:.1f}M/s {status}   \n"
            )
        else:
            sys.stdout.write(f"\r{self.label} {mb_done:.0f}M {speed:.1f}M/s {status}   \n")
        sys.stdout.flush()

    def _run(self):
        while not self.stop_evt.wait(1.0):
            cur = self.path.stat().st_size if self.path.exists() else 0
            elapsed = max(0.01, time.monotonic() - self.t0)
            sess = max(0, cur - self.base_bytes)
            speed = (sess / elapsed) / (1 << 20) if elapsed > 0.2 else 0.0
            mb_done = cur / (1 << 20)
            if self.total > 0:
                pct = min(100.0, cur * 100.0 / self.total)
                mb_tot = self.total / (1 << 20)
                filled = int(pct / 10.0)
                bar = "#" * filled + "-" * (10 - filled)
                line = f"\r{self.label} [{bar}] {pct:4.1f}% {mb_done:.0f}/{mb_tot:.0f}M {speed:.1f}M/s  "
            else:
                line = f"\r{self.label} {mb_done:.0f}M {speed:.1f}M/s  "
            sys.stdout.write(line)
            sys.stdout.flush()


def query_zip_member_size(url: str, zip_bytes: int, member: str) -> int:
    """Read IPSW ZIP64 central directory via two tiny Range requests to know exact download size."""
    try:
        def rng(start: int, end: int) -> bytes:
            req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()

        tail = rng(zip_bytes - 65536, zip_bytes - 1)
        at = tail.rfind(b"PK\x06\x06")
        if at < 0:
            return 0
        cd_size, cd_offset = struct.unpack("<QQ", tail[at + 40:at + 56])
        cd = rng(cd_offset, cd_offset + cd_size - 1)
        p = 0
        while cd[p:p + 4] == b"PK\x01\x02":
            csize, usize, nl, el, cl = struct.unpack("<IIHHH", cd[p + 20:p + 34])
            name = cd[p + 46:p + 46 + nl].decode("utf-8", "replace")
            extra = cd[p + 46 + nl:p + 46 + nl + el]
            q = 0
            while q + 4 <= len(extra):
                tag, length = struct.unpack("<HH", extra[q:q + 4])
                if tag == 1:
                    vals = list(struct.unpack("<" + "Q" * (length // 8), extra[q + 4:q + 4 + (length // 8) * 8]))
                    if usize == 0xFFFFFFFF and vals:
                        usize = vals.pop(0)
                    if csize == 0xFFFFFFFF and vals:
                        csize = vals.pop(0)
                q += 4 + length
            if name == member:
                return int(usize)
            p += 46 + nl + el + cl
    except Exception:
        pass
    return 0


def run_checked(cmd, **kw):
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(4 << 20):
            h.update(chunk)
    return h.hexdigest()


def load_release(release_dir: Path):
    manifest_path = release_dir / "manifest.json"
    recipes_path = release_dir / "local-files.plist"
    if not manifest_path.is_file() or not recipes_path.is_file():
        raise SystemExit(f"ERROR: {release_dir} missing manifest.json or local-files.plist")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    recipes = plistlib.loads(recipes_path.read_bytes())
    return manifest, recipes["files"]


def find_7z(explicit: str | None) -> str:
    if explicit and os.path.isfile(explicit):
        return explicit
    for cand in ("7zz", "7z"):
        p = shutil.which(cand)
        if p:
            return p
    raise SystemExit("ERROR: 7zz/7z not found (pass --seven-zip PATH)")


def fetch_aea_key_bytes(raw_aea: Path) -> bytes:
    """Unwrap Apple AEA1 symmetric key via HPKE (RFC 9180) with retry + curl fallback."""
    import re
    from cryptography.hazmat.primitives import hashes, hmac as chmac, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    with open(raw_aea, "rb") as f:
        head = f.read(65536)
    m_url = re.search(rb"https://wkms-public\.apple\.com/fcs-keys/[A-Za-z0-9_+/-]+=*", head)
    m_resp = re.search(rb'\{"enc-request"[^}]*\}', head)
    if not m_url or not m_resp:
        raise RuntimeError(f"{raw_aea.name}: missing wkms fcs-key URL or fcs-response in AEA header")

    url = m_url.group().decode("ascii")
    response = json.loads(m_resp.group())

    pem = None
    last_err = None
    for attempt in range(1, 5):
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                pem = r.read()
            if pem and b"PRIVATE KEY" in pem:
                break
        except Exception as e:
            last_err = f"urllib attempt {attempt}: {e}"
            # Fallback to Android's native curl (uses bionic DNS & system TLS stack)
            curl_bin = shutil.which("curl")
            if curl_bin:
                cp = subprocess.run([curl_bin, "-fsSL", "--max-time", "30", url], capture_output=True)
                if cp.returncode == 0 and b"PRIVATE KEY" in cp.stdout:
                    pem = cp.stdout
                    break
                last_err += f" | curl rc={cp.returncode}: {cp.stderr.decode('utf-8', 'replace').strip()}"
            time.sleep(2)
    if not pem or b"PRIVATE KEY" not in pem:
        raise RuntimeError(f"Failed to fetch Apple public key from {url}: {last_err}")

    sk = serialization.load_pem_private_key(pem, None)
    enc = base64.b64decode(response["enc-request"])
    ct = base64.b64decode(response["wrapped-key"])

    def extract(salt, ikm):
        h = chmac.HMAC(salt or b"\0" * 32, hashes.SHA256())
        h.update(ikm)
        return h.finalize()

    def expand(prk, info, length):
        out, t, i = b"", b"", 1
        while len(out) < length:
            h = chmac.HMAC(prk, hashes.SHA256())
            h.update(t + info + bytes([i]))
            t = h.finalize()
            out += t
            i += 1
        return out[:length]

    def labeled_extract(suite, salt, label, ikm):
        return extract(salt, b"HPKE-v1" + suite + label + ikm)

    def labeled_expand(suite, prk, label, info, length):
        return expand(prk, length.to_bytes(2, "big") + b"HPKE-v1" + suite + label + info, length)

    kem_suite = b"KEM" + (0x10).to_bytes(2, "big")
    pk_e = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), enc)
    dh = sk.exchange(ec.ECDH(), pk_e)
    pk_rm = sk.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    eae_prk = labeled_extract(kem_suite, b"", b"eae_prk", dh)
    shared = labeled_expand(kem_suite, eae_prk, b"shared_secret", enc + pk_rm, 32)
    suite = b"HPKE" + (0x10).to_bytes(2, "big") + (1).to_bytes(2, "big") + (2).to_bytes(2, "big")
    context = b"\0" + labeled_extract(suite, b"", b"psk_id_hash", b"") + labeled_extract(suite, b"", b"info_hash", b"")
    secret = labeled_extract(suite, shared, b"secret", b"")
    key = labeled_expand(suite, secret, b"key", context, 32)
    nonce = labeled_expand(suite, secret, b"base_nonce", context, 12)
    return AESGCM(key).decrypt(nonce, ct, b"")


def decrypt_aea_inproc(release_dir: Path, raw_aea: Path, out_dmg: Path, lzfse_lib: str | None) -> None:
    """Invoke upstream tools/ipsw/aea.py in-process with resilient key fetch & liblzfse override."""
    ipsw_dir = str(release_dir / "tools" / "ipsw")
    if ipsw_dir not in sys.path:
        sys.path.insert(0, ipsw_dir)

    key_bytes = fetch_aea_key_bytes(raw_aea)

    orig_find = ctypes.util.find_library

    def patched_find(name):
        if name == "lzfse" and lzfse_lib and os.path.isfile(lzfse_lib):
            return lzfse_lib
        return orig_find(name)

    ctypes.util.find_library = patched_find
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("bixi_upstream_aea", release_dir / "tools/ipsw/aea.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.decrypt(raw_aea, out_dmg, key_bytes)
    finally:
        ctypes.util.find_library = orig_find


def cmd_ipsw(args) -> None:
    release_dir = Path(args.release).resolve()
    target = Path(args.ipsw_dir).resolve()
    manifest, _ = load_release(release_dir)
    ipsw = manifest["ios"]["ipsw"]
    dmg_bytes = manifest["ios"]["dmg_bytes"]
    target.mkdir(parents=True, exist_ok=True)

    fetch_py = release_dir / "tools/ipsw/fetch.py"
    for name in DMGS:
        member = ipsw["members"][name]
        out = target / f"{name}.dmg"
        want_size = int(dmg_bytes[name])
        if out.is_file() and out.stat().st_size == want_size:
            say(f"[SKIP] {out.name} already ready ({want_size / (1 << 20):.1f} MiB)")
            continue

        raw = target / member
        dl_total = query_zip_member_size(ipsw["url"], int(ipsw["zip_bytes"]), member) or (want_size if not member.endswith(".aea") else 0)
        say(f"[DOWNLOAD] {member} -> {name}.dmg (Apple CDN, resumable)")
        with FileProgressMonitor(raw, dl_total, f"DL {name:8s}"):
            run_checked([sys.executable, fetch_py, member, raw, ipsw["url"], str(ipsw["zip_bytes"])])

        if member.endswith(".aea"):
            tmp_out = target / f"{name}.dmg.part"
            if tmp_out.exists():
                tmp_out.unlink()
            say(f"[DECRYPT] {raw.name} -> {out.name} (AEA1 + LZFSE, verified HMAC-SHA256)")
            with FileProgressMonitor(tmp_out, want_size, f"DEC {name:7s}"):
                decrypt_aea_inproc(release_dir, raw, tmp_out, args.lzfse_lib)
            if tmp_out.stat().st_size != want_size:
                raise SystemExit(
                    f"ERROR: decrypted {out.name} size {tmp_out.stat().st_size} != expected {want_size}"
                )
            tmp_out.rename(out)
            raw.unlink()
        else:
            if raw.stat().st_size != want_size:
                raise SystemExit(
                    f"ERROR: downloaded {out.name} size {raw.stat().st_size} != expected {want_size}"
                )
            raw.rename(out)
        say(f"[OK] {out.name} ready ({want_size / (1 << 20):.1f} MiB)")


def cmd_write_darwin(args) -> None:
    release_dir = Path(args.release).resolve()
    ipsw_dir = Path(args.ipsw_dir).resolve()
    dev = Path(args.device)
    manifest, _ = load_release(release_dir)
    dmg_bytes = manifest["ios"]["dmg_bytes"]

    if not dev.exists():
        raise SystemExit(f"ERROR: target block device {dev} not found")

    # Verify all 3 DMGs exist and have exact expected sizes before touching flash
    for name in DMGS:
        p = ipsw_dir / f"{name}.dmg"
        want = int(dmg_bytes[name])
        if not p.is_file() or p.stat().st_size != want:
            raise SystemExit(f"ERROR: {p} missing or size mismatch (expect {want} bytes)")

    # Check partition size >= end of appos.dmg
    with open(dev, "rb") as f:
        part_size = os.lseek(f.fileno(), 0, os.SEEK_END)
    min_need = DARWIN_OFFSETS_4K["appos"] * 4096 + int(dmg_bytes["appos"])
    if part_size < min_need:
        raise SystemExit(f"ERROR: {dev} size {part_size} < required {min_need} bytes")
    say(f"Verified {dev} size = {part_size / (1 << 30):.2f} GiB (need {min_need / (1 << 30):.2f} GiB)")

    with open(dev, "r+b", buffering=0) as out_f:
        if not args.force:
            all_nxsb = True
            for name in DMGS:
                os.lseek(out_f.fileno(), DARWIN_OFFSETS_4K[name] * 4096, os.SEEK_SET)
                if out_f.read(4096)[32:36] != b"NXSB":
                    all_nxsb = False
                    break
            if all_nxsb:
                say(f"[SKIP] {dev} already holds all 3 APFS containers (os/systemos/appos NXSB OK); pass --force to rewrite")
                return

        for name in DMGS:
            src = ipsw_dir / f"{name}.dmg"
            byte_off = DARWIN_OFFSETS_4K[name] * 4096
            total = src.stat().st_size
            say(f"[WRITE] {src.name} ({total / (1 << 20):.1f} MiB) -> {dev} @ LBA+{DARWIN_OFFSETS_4K[name]}")
            os.lseek(out_f.fileno(), byte_off, os.SEEK_SET)
            done = 0
            t0 = time.monotonic()
            last_t = 0.0
            with open(src, "rb") as in_f:
                while True:
                    buf = in_f.read(4 << 20)
                    if not buf:
                        break
                    out_f.write(buf)
                    done += len(buf)
                    now = time.monotonic()
                    if now - last_t >= 0.4 or done == total:
                        sys.stdout.write(fmt_progress_bar(f"WR {name:8s}", done, total, now - t0))
                        sys.stdout.flush()
                        last_t = now
            sys.stdout.write("\n")
            sys.stdout.flush()
            os.fsync(out_f.fileno())

        # Read-back APFS NXSB magic at each container offset
        for name in DMGS:
            os.lseek(out_f.fileno(), DARWIN_OFFSETS_4K[name] * 4096, os.SEEK_SET)
            blk0 = out_f.read(4096)
            magic = blk0[32:36]
            if magic != b"NXSB":
                raise SystemExit(f"ERROR: read-back check failed for {name} (magic={magic!r}, expect b'NXSB')")
            say(f"[VERIFIED] {name} @ LBA+{DARWIN_OFFSETS_4K[name]} -> APFS NXSB OK")


def cmd_format_var(args) -> None:
    release_dir = Path(args.release).resolve()
    dev = Path(args.device)
    if not dev.exists():
        raise SystemExit(f"ERROR: target block device {dev} not found")

    with open(dev, "rb") as f:
        part_size = os.lseek(f.fileno(), 0, os.SEEK_END)
        os.lseek(f.fileno(), 0, os.SEEK_SET)
        blk0 = f.read(4096)

    if blk0[32:36] == b"NXSB" and not args.force:
        say(f"[SKIP] {dev} is already formatted as APFS (NXSB); pass --force to wipe and recreate")
        return

    blocks = part_size // 4096
    head_bytes = 512 << 20
    if part_size < 2 * head_bytes:
        raise SystemExit(f"ERROR: {dev} size {part_size} too small (< 1 GiB)")

    mkapfs_py = release_dir / "hackios-xnu-userland/tools/apfs/mkapfs.py"
    with tempfile.TemporaryDirectory(prefix="bixi_fmtvar_") as td:
        td_p = Path(td)
        empty = td_p / "empty"
        empty.mkdir(mode=0o755)
        os.chmod(empty, 0o755)
        img = td_p / "apfs.img"
        say(f"Generating empty APFS Data container for {dev} ({blocks} x 4 KiB = {part_size / (1 << 30):.2f} GiB)...")
        run_checked([sys.executable, mkapfs_py, "-o", img, "--blocks", str(blocks), f"Data={empty},role=data"])

        # Verify no metadata landed past 512 MiB
        with open(img, "rb") as f:
            try:
                past = os.lseek(f.fileno(), head_bytes, os.SEEK_DATA)
                raise SystemExit(f"ERROR: APFS metadata unexpectedly written at offset {past} >= 512 MiB")
            except OSError:
                pass

        say(f"Writing APFS container header (first 512 MiB) to {dev}...")
        t0 = time.monotonic()
        with open(img, "rb") as in_f, open(dev, "r+b", buffering=0) as out_f:
            written = 0
            while written < head_bytes:
                chunk = in_f.read(min(4 << 20, head_bytes - written))
                if not chunk:
                    chunk = b"\x00" * min(4 << 20, head_bytes - written)
                out_f.write(chunk)
                written += len(chunk)
                sys.stdout.write(fmt_progress_bar("FMT var    ", written, head_bytes, time.monotonic() - t0))
                sys.stdout.flush()
            sys.stdout.write("\n")
            sys.stdout.flush()
            os.fsync(out_f.fileno())
            os.lseek(out_f.fileno(), 0, os.SEEK_SET)
            chk = out_f.read(4096)
            if chk[32:36] != b"NXSB":
                raise SystemExit(f"ERROR: {dev} read-back magic {chk[32:36]!r} != b'NXSB'")
    say(f"[VERIFIED] {dev} formatted as clean APFS Data volume (NXSB OK)")


def extract_ios_refs(seven: str, ipsw_dir: Path, refs: list[str], work: Path) -> dict[str, Path]:
    found = {}
    for volume in DMGS:
        paths = sorted({ref.split(":", 1)[1] for ref in refs if ref.startswith(volume + ":")})
        if not paths:
            continue
        listing = work / f"{volume}.list"
        listing.write_text("".join(p + "\n" for p in paths), encoding="utf-8")
        out = work / volume
        say(f"Extracting {len(paths)} Apple system files from {volume}.dmg via 7zz...")
        run_checked([seven, "x", "-y", "-bso0", "-bsp0", ipsw_dir / f"{volume}.dmg", f"-o{out}", f"@{listing}"])
        for p in paths:
            fp = out / p
            if not fp.is_file():
                raise SystemExit(f"ERROR: {volume}.dmg missing {p}")
            found[f"{volume}:{p}"] = fp
    return found


def build_var_skeleton(seven: str, release_dir: Path, ipsw_dir: Path, work: Path) -> str:
    listing = work / "var.slt"
    say("Scanning private/var skeleton from os.dmg...")
    with open(listing, "w", encoding="utf-8") as out:
        run_checked([seven, "l", "-slt", ipsw_dir / "os.dmg", "private/var/*"], stdout=out, stderr=subprocess.DEVNULL)
    full_sys_py = release_dir / "hackios-xnu-userland/ios26/full-system.py"
    return run_checked([sys.executable, full_sys_py, "skeleton", listing], capture_output=True, text=True).stdout


def load_bixi_firmware(args, recipes) -> dict[str, bytes]:
    fw = {}
    for r in recipes:
        if r.get("kind") != "firmware":
            continue
        src = r.get("source")
        name = r.get("name")
        if src == "zap":
            p = Path(args.zap)
            if not p.is_file():
                raise SystemExit(f"ERROR: Adreno 830 ZAP firmware missing at {p}")
            fw[name] = p.read_bytes()
            say(f"  [FW OK] {name} <- {p} ({len(fw[name])} B)")
        elif src == "iris":
            p = Path(args.iris)
            if p.is_file():
                fw[name] = p.read_bytes()
                say(f"  [FW OK] {name} <- {p} ({len(fw[name])} B)")
            else:
                say(f"  [FW SKIP] {name} ({p} absent)")
        else:
            # Skip K90-specific modem/bt/camera recipes (bixi WCN7860 firmware is loaded directly below)
            say(f"  [FW SKIP] {name} (K90 recipe source={src}; bixi uses local WCN7860 peach firmware)")
    return fw


def load_bixi_wifi_firmware(wifi_fw_dir: Path, required: bool = True) -> dict[str, bytes]:
    """Read Xiaomi MIX Flip 2 (bixi) local WCN7860 (peach_v2) firmware files directly from device."""
    out: dict[str, bytes] = {}
    if not wifi_fw_dir.is_dir():
        if required:
            raise SystemExit(f"ERROR: WCN7860 firmware directory not found: {wifi_fw_dir}")
        say(f"  [WIFI FW SKIP] {wifi_fw_dir} absent")
        return out

    for fname in BIXI_WIFI_REQUIRED_FW:
        fp = wifi_fw_dir / fname
        if not fp.is_file():
            if required:
                raise SystemExit(f"ERROR: Missing required bixi WCN7860 firmware: {fp}")
            say(f"  [WIFI FW MISS] {fp}")
            return {}
        data = fp.read_bytes()
        if fname == "amss20.bin" and len(data) != BIXI_AMSS20_EXPECTED_SIZE:
            say(
                f"  [WIFI FW WARN] amss20.bin size is {len(data)} B "
                f"(expected {BIXI_AMSS20_EXPECTED_SIZE} B for WCN7860 hw2.0; proceeding)"
            )
        out[fname] = data
        say(f"  [WIFI FW OK] fw/{fname} <- {fp} ({len(data)} B)")

    for fname in BIXI_WIFI_OPTIONAL_FW:
        fp = wifi_fw_dir / fname
        if fp.is_file():
            data = fp.read_bytes()
            out[fname] = data
            say(f"  [WIFI FW OK] fw/{fname} <- {fp} ({len(data)} B)")

    return out


def load_bixi_bt_firmware(bt_fw_dir: Path, required: bool = False) -> dict[str, bytes]:
    """Read Xiaomi MIX Flip 2 (bixi) local WCN7860 Bluetooth firmware (gngbtfw20.mbn + gngbtnv20.*) from device."""
    out: dict[str, bytes] = {}
    if not bt_fw_dir.is_dir():
        if required:
            raise SystemExit(f"ERROR: WCN7860 BT firmware directory not found: {bt_fw_dir}")
        say(f"  [BT FW SKIP] {bt_fw_dir} absent")
        return out

    for fname in BIXI_BT_REQUIRED_FW:
        fp = bt_fw_dir / fname
        if not fp.is_file():
            if required:
                raise SystemExit(f"ERROR: Missing required bixi WCN7860 BT firmware: {fp}")
            say(f"  [BT FW MISS] {fp}")
            return {}
        data = fp.read_bytes()
        out[fname] = data
        say(f"  [BT FW OK] fw/{fname} <- {fp} ({len(data)} B)")

    ver_fp = bt_fw_dir / "gngbtfw20.ver"
    if ver_fp.is_file():
        data = ver_fp.read_bytes()
        out["gngbtfw20.ver"] = data
        say(f"  [BT FW OK] fw/gngbtfw20.ver <- {ver_fp} ({len(data)} B)")

    board_nvms = sorted(p for p in bt_fw_dir.iterdir() if p.is_file() and p.name.startswith("gngbtnv20.b") and p.name != "gngbtnv20.bin")
    for fp in board_nvms:
        out[fp.name] = fp.read_bytes()
    if board_nvms:
        say(f"  [BT FW OK] fw/gngbtnv20.b* <- {len(board_nvms)} board NVM variants ({sum(len(out[p.name]) for p in board_nvms)} B)")

    return out


def validate_mac(mac: str) -> str:
    mac = mac.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", mac):
        raise ValueError(f"invalid MAC format: {mac!r}")
    octets = [int(x, 16) for x in mac.split(":")]
    if all(b == 0 for b in octets) or all(b == 0xFF for b in octets) or (octets[0] & 1):
        raise ValueError(f"non-unicast/zero MAC rejected: {mac!r}")
    return mac


def detect_permanent_wifi_mac() -> str | None:
    """Query permanent wlan0 factory MAC on Android via ethtool -P wlan0 (without printing full MAC)."""
    for cmd in (["ethtool", "-P", "wlan0"], ["/system/bin/ethtool", "-P", "wlan0"]):
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
        except OSError:
            continue
        if res.returncode != 0:
            continue
        for line in res.stdout.splitlines():
            line = line.strip()
            if line.lower().startswith("permanent address:"):
                cand = line.split(":", 1)[1].strip()
                try:
                    return validate_mac(cand)
                except ValueError:
                    pass
    return None


def finalize_cmdline(cmdline: str, auto_wifi_mac: bool, explicit_mac: str | None) -> str:
    tokens = cmdline.split()
    has_mac = any(t.startswith("wifi_mac=") for t in tokens)
    if explicit_mac:
        mac = validate_mac(explicit_mac)
        tokens = [t for t in tokens if not t.startswith("wifi_mac=")]
        tokens.append(f"wifi_mac={mac}")
        say(f"  [WIFI MAC] Using explicit wifi_mac={mac[:8]}:xx:xx:xx")
    elif auto_wifi_mac and not has_mac:
        mac = detect_permanent_wifi_mac()
        if mac:
            tokens.append(f"wifi_mac={mac}")
            say(f"  [WIFI MAC] Detected permanent wlan0 MAC ({mac[:8]}:xx:xx:xx)")
        else:
            say("  [WIFI MAC WARN] Could not read permanent wlan0 MAC via ethtool -P wlan0; continuing without wifi_mac=")
    return " ".join(tokens)


def mask_cmdline_for_log(cmdline: str) -> str:
    return re.sub(
        r"(wifi_mac=[0-9a-fA-F]{2}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}):[0-9a-fA-F]{2}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}",
        r"\1:xx:xx:xx",
        cmdline,
    )


def run_mkapfs_inproc(mkapfs_py: Path, mkapfs_args: list[str]) -> None:
    """Run upstream mkapfs.py in-process with ThreadPoolExecutor (Android lacks /dev/shm for sem_open)."""
    import concurrent.futures
    import runpy

    apfs_dir = str(mkapfs_py.parent)
    if apfs_dir not in sys.path:
        sys.path.insert(0, apfs_dir)

    orig_pool = concurrent.futures.ProcessPoolExecutor
    orig_argv = sys.argv
    concurrent.futures.ProcessPoolExecutor = concurrent.futures.ThreadPoolExecutor
    sys.argv = [str(mkapfs_py)] + [str(a) for a in mkapfs_args]
    try:
        runpy.run_path(str(mkapfs_py), run_name="__main__")
    finally:
        sys.argv = orig_argv
        concurrent.futures.ProcessPoolExecutor = orig_pool


def rebrand_control_ipa(ipa_path: Path, zh_name: str = "bixi 控制", en_name: str = "bixi Control") -> bool:
    """Rename built-in AnnibaleControl.ipa display strings from K90 to bixi while preserving ad-hoc signature integrity.

    Updates Info.plist, en.lproj/zh-Hans.lproj InfoPlist.strings & Localizable.strings,
    recomputes SHA-1/SHA-256 hashes in _CodeSignature/CodeResources, and updates
    CodeDirectory special slots -1 (Info.plist) and -3 (CodeResources) in-place.
    Idempotent: returns False if already renamed and verified.
    """
    if not ipa_path.is_file():
        return False

    app_prefix = "Payload/AnnibaleControl.app/"
    p_info = app_prefix + "Info.plist"
    p_en_ip = app_prefix + "en.lproj/InfoPlist.strings"
    p_zh_ip = app_prefix + "zh-Hans.lproj/InfoPlist.strings"
    p_en_loc = app_prefix + "en.lproj/Localizable.strings"
    p_zh_loc = app_prefix + "zh-Hans.lproj/Localizable.strings"
    p_cr = app_prefix + "_CodeSignature/CodeResources"
    p_exe = app_prefix + "AnnibaleControl"

    with zipfile.ZipFile(ipa_path, "r") as zf:
        infos = zf.infolist()
        entries = {zi.filename: zf.read(zi.filename) for zi in infos}

    required = (p_info, p_en_ip, p_zh_ip, p_en_loc, p_zh_loc, p_cr, p_exe)
    if any(k not in entries for k in required):
        return False

    old_info_raw = entries[p_info]
    old_cr_raw = entries[p_cr]
    info_pl = plistlib.loads(old_info_raw)

    new_en_ip = f'"CFBundleDisplayName" = "{en_name}";\n"CFBundleName" = "{en_name}";\n'.encode("utf-8")
    new_zh_ip = f'"CFBundleDisplayName" = "{zh_name}";\n"CFBundleName" = "{zh_name}";\n'.encode("utf-8")

    en_loc_txt = entries[p_en_loc].decode("utf-8")
    new_en_loc_txt = en_loc_txt.replace('"K90 控制" = "K90 Control";', f'"K90 控制" = "{en_name}";')
    new_en_loc = new_en_loc_txt.encode("utf-8")

    zh_loc_txt = entries[p_zh_loc].decode("utf-8")
    zh_line = f'"K90 控制" = "{zh_name}";'
    if '"K90 控制" =' not in zh_loc_txt:
        sep = "" if (not zh_loc_txt or zh_loc_txt.endswith("\n")) else "\n"
        new_zh_loc_txt = zh_loc_txt + sep + zh_line + "\n"
    else:
        new_zh_loc_txt = re.sub(r'"K90 控制"\s*=\s*"[^"]*";', zh_line, zh_loc_txt)
    new_zh_loc = new_zh_loc_txt.encode("utf-8")

    # Fast idempotency check
    if (
        info_pl.get("CFBundleDisplayName") == en_name
        and entries[p_en_ip] == new_en_ip
        and entries[p_zh_ip] == new_zh_ip
        and entries[p_en_loc] == new_en_loc
        and entries[p_zh_loc] == new_zh_loc
    ):
        say(f"  [OK] AnnibaleControl.ipa already branded as '{zh_name}' / '{en_name}'")
        return False

    info_pl["CFBundleDisplayName"] = en_name
    new_info_raw = plistlib.dumps(info_pl, fmt=plistlib.FMT_XML, sort_keys=True)

    updated = {
        "Info.plist": new_info_raw,
        "en.lproj/InfoPlist.strings": new_en_ip,
        "zh-Hans.lproj/InfoPlist.strings": new_zh_ip,
        "en.lproj/Localizable.strings": new_en_loc,
        "zh-Hans.lproj/Localizable.strings": new_zh_loc,
    }

    cr_pl = plistlib.loads(old_cr_raw)
    files1 = cr_pl.get("files", {})
    files2 = cr_pl.get("files2", {})
    for rel, raw in updated.items():
        h1 = hashlib.sha1(raw).digest()
        h2 = hashlib.sha256(raw).digest()
        if rel in files1:
            if isinstance(files1[rel], dict):
                files1[rel]["hash"] = h1
            else:
                files1[rel] = h1
        if rel in files2:
            if isinstance(files2[rel], dict):
                files2[rel]["hash2"] = h2
            else:
                files2[rel] = h2
    new_cr_raw = plistlib.dumps(cr_pl, fmt=plistlib.FMT_XML, sort_keys=True)

    # Update Mach-O ad-hoc CodeDirectory special[-1] (Info.plist) and special[-3] (CodeResources) in-place.
    exe = bytearray(entries[p_exe])
    magic, _cput, _cpus, _ft, ncmds, _scmds, _fl, _res = struct.unpack_from("<8I", exe, 0)
    if magic != 0xFEEDFACF:
        raise ValueError(f"AnnibaleControl Mach-O magic mismatch: {hex(magic)}")
    cs_off = cs_sz = 0
    off = 32
    for _ in range(ncmds):
        cmd, cmdsize = struct.unpack_from("<2I", exe, off)
        if cmd == 0x1D:  # LC_CODE_SIGNATURE
            cs_off, cs_sz = struct.unpack_from("<2I", exe, off + 8)
            break
        off += cmdsize
    if cs_off == 0 or cs_off + cs_sz > len(exe):
        raise ValueError("AnnibaleControl missing LC_CODE_SIGNATURE")
    sb_magic, _sb_len, sb_cnt = struct.unpack_from(">3I", exe, cs_off)
    if sb_magic != 0xFADE0CC0:
        raise ValueError(f"AnnibaleControl SuperBlob magic mismatch: {hex(sb_magic)}")

    cd_abs = None
    for i in range(sb_cnt):
        st, so = struct.unpack_from(">2I", exe, cs_off + 12 + i * 8)
        if st == 0:  # CSSLOT_CODEDIRECTORY
            cd_abs = cs_off + so
            break
    if cd_abs is None:
        raise ValueError("AnnibaleControl missing CodeDirectory")

    cd_magic, _cd_len, _cd_ver, cd_flags, hash_off, _ident_off, n_spec, _n_code, _code_lim, hash_sz, hash_type = (
        struct.unpack_from(">9I2B", exe, cd_abs)
    )
    if cd_magic != 0xFADE0C02 or (cd_flags & 0x2) == 0 or hash_type != 2 or hash_sz != 32 or n_spec < 3:
        raise ValueError(
            f"Unsupported AnnibaleControl CodeDirectory (magic={hex(cd_magic)} flags={hex(cd_flags)} "
            f"hashType={hash_type} hashSize={hash_sz} nSpec={n_spec})"
        )

    slot1_off = cd_abs + hash_off - 1 * hash_sz
    slot3_off = cd_abs + hash_off - 3 * hash_sz
    if bytes(exe[slot1_off : slot1_off + 32]) != hashlib.sha256(old_info_raw).digest():
        raise ValueError("AnnibaleControl CodeDirectory slot[-1] does not match original Info.plist")
    if bytes(exe[slot3_off : slot3_off + 32]) != hashlib.sha256(old_cr_raw).digest():
        raise ValueError("AnnibaleControl CodeDirectory slot[-3] does not match original CodeResources")

    new_info_h2 = hashlib.sha256(new_info_raw).digest()
    new_cr_h2 = hashlib.sha256(new_cr_raw).digest()
    exe[slot1_off : slot1_off + 32] = new_info_h2
    exe[slot3_off : slot3_off + 32] = new_cr_h2

    for rel, raw in updated.items():
        entries[app_prefix + rel] = raw
    entries[p_cr] = new_cr_raw
    entries[p_exe] = bytes(exe)

    tmp_ipa = ipa_path.with_suffix(".ipa.tmp")
    with zipfile.ZipFile(tmp_ipa, "w") as zout:
        for zi in infos:
            nzi = zipfile.ZipInfo(filename=zi.filename, date_time=zi.date_time)
            nzi.compress_type = zi.compress_type
            nzi.create_system = zi.create_system
            nzi.external_attr = zi.external_attr
            nzi.internal_attr = zi.internal_attr
            nzi.flag_bits = zi.flag_bits
            zout.writestr(nzi, entries[zi.filename])
    os.chmod(tmp_ipa, 0o644)
    tmp_ipa.replace(ipa_path)
    say(f"  [OK] Renamed built-in AnnibaleControl.ipa -> '{zh_name}' / '{en_name}' (sha256={sha256_file(ipa_path)[:16]}...)")
    return True


def extract_ramdisk_from_xnup(payload_path: Path, dst_apfs: Path) -> None:
    """Extract the embedded `ramdisk` (root.apfs) entry from an existing XNUP payload container."""
    with open(payload_path, "rb") as f:
        hdr = f.read(8)
        if len(hdr) < 8 or hdr[:4] != b"XNUP":
            raise SystemExit(f"ERROR: {payload_path} is not a valid XNUP payload (magic={hdr[:4]!r})")
        body_size = struct.unpack("<I", hdr[4:8])[0]
        end_off = 8 + body_size
        pos = 8
        while pos + 24 <= end_off:
            f.seek(pos)
            eh = f.read(24)
            if len(eh) < 24:
                break
            raw_name = eh[:16]
            if raw_name[0] == 0:
                break
            name = raw_name.split(b"\x00", 1)[0].decode("ascii", "replace")
            size, _res = struct.unpack("<II", eh[16:24])
            data_pos = pos + 24
            if name == "ramdisk":
                f.seek(data_pos)
                data = f.read(size)
                if len(data) != size or data[32:36] != b"NXSB":
                    raise SystemExit(f"ERROR: ramdisk entry in {payload_path} corrupt or not APFS (size={len(data)})")
                dst_apfs.write_bytes(data)
                say(f"[OK] Extracted existing root.apfs ({size / (1 << 20):.2f} MiB) from {payload_path}")
                return
            pos = data_pos + ((size + 15) & ~15)
    raise SystemExit(f"ERROR: no `ramdisk` entry found inside {payload_path}")


def extract_apfs_tree(release_dir: Path, apfs_path: Path, volume_name: str, dst_dir: Path) -> int:
    """Losslessly unpack an existing root.apfs helper volume to dst_dir preserving symlinks & permissions."""
    apfs_dir = str(release_dir / "hackios-xnu-userland/tools/apfs")
    if apfs_dir not in sys.path:
        sys.path.insert(0, apfs_dir)
    import apfs  # noqa: E402

    dst_dir.mkdir(parents=True, exist_ok=True)
    c = apfs.Container(str(apfs_path))
    count = 0
    try:
        v = apfs.pick_volume(c, volume_name)
        dir_modes: list[tuple[Path, int]] = []
        for rel, _name, fid, dt in apfs.walk(v, apfs.ROOT_DIR_INO_NUM):
            rel_clean = rel.lstrip("/")
            if not rel_clean:
                continue
            target_p = dst_dir / rel_clean
            ino = v.inode(fid)
            if ino is None:
                continue
            mode = ino.mode & 0o7777
            if dt == 4:
                target_p.mkdir(parents=True, exist_ok=True)
                dir_modes.append((target_p, mode))
            elif ino.is_link:
                target_p.parent.mkdir(parents=True, exist_ok=True)
                link_target = (ino.symlink_target_bytes() or b"").decode("utf-8", "surrogateescape")
                if target_p.is_symlink() or target_p.exists():
                    target_p.unlink()
                os.symlink(link_target, target_p)
            elif ino.is_reg:
                target_p.parent.mkdir(parents=True, exist_ok=True)
                target_p.write_bytes(ino.contents())
                os.chmod(target_p, mode)
            count += 1
        for dpath, mode in reversed(dir_modes):
            os.chmod(dpath, mode)
    finally:
        c.close()
    return count


def verify_apfs_fw_files(release_dir: Path, apfs_path: Path, volume_name: str, expected: dict[str, int]) -> None:
    """Read back injected fw/* files from the generated APFS volume to verify integrity."""
    apfs_dir = str(release_dir / "hackios-xnu-userland/tools/apfs")
    if apfs_dir not in sys.path:
        sys.path.insert(0, apfs_dir)
    import apfs  # noqa: E402

    c = apfs.Container(str(apfs_path))
    try:
        v = apfs.pick_volume(c, volume_name)
        for fname, want_sz in expected.items():
            hit = v.lookup(f"/fw/{fname}")
            if hit is None:
                raise SystemExit(f"ERROR: verification failed: /fw/{fname} missing in {apfs_path}")
            ino = v.inode(hit[0])
            if ino is None or ino.size != want_sz:
                got = -1 if ino is None else ino.size
                raise SystemExit(f"ERROR: verification failed: /fw/{fname} size {got} != {want_sz}")
    finally:
        c.close()


def package_xnup_payload(
    release_dir: Path,
    kernel_path: Path,
    flashboot: Path,
    root_apfs: Path,
    payload_out: Path,
    cmdline: str,
    memsize: str,
) -> None:
    mkpayload_py = release_dir / "hackios-xnu-kernel/xnuloader/mkpayload.py"
    memsize_hex = (memsize or "200000000").lower().replace("0x", "")
    say(f"Packaging final XNUP payload -> {payload_out}...")
    say(f"  memsize: 0x{memsize_hex}")
    say(f"  cmdline: {mask_cmdline_for_log(cmdline)}")
    mkp_cmd = [
        sys.executable, mkpayload_py,
        "-o", payload_out,
        f"kernel={kernel_path}",
        f"rdimage={flashboot}",
        f"ramdisk={root_apfs}",
        "--identity", "v57",
        "--cmdline", cmdline,
    ]
    if memsize_hex:
        mkp_cmd += ["--memsize", memsize_hex]
    run_checked(mkp_cmd)

    psz = payload_out.stat().st_size
    if psz > (128 << 20):
        raise SystemExit(f"ERROR: payload size {psz} exceeds 128 MiB PAYLOAD_CONTAINER_MAX!")
    say(f"[DONE] {payload_out} = {psz / (1 << 20):.2f} MiB ({psz} bytes), sha256={sha256_file(payload_out)}")


def cmd_build_payload(args) -> None:
    release_dir = Path(args.release).resolve()
    ipsw_dir = Path(args.ipsw_dir).resolve()
    kernel_path = Path(args.kernel).resolve()
    out_dir = Path(args.output).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    if not kernel_path.is_file():
        raise SystemExit(f"ERROR: kernel not found: {kernel_path}")
    flashboot = release_dir / "payload/flashboot.apfs"
    if not flashboot.is_file():
        raise SystemExit(f"ERROR: flashboot.apfs not found: {flashboot}")

    seven = find_7z(args.seven_zip)
    manifest, recipes = load_release(release_dir)

    sys.path.insert(0, str(release_dir / "tools/release"))
    import localfiles  # noqa: E402

    with tempfile.TemporaryDirectory(prefix="bixi_asm_") as td:
        work = Path(td)
        refs = [r["from"] for r in recipes if "from" in r]
        ios_files = extract_ios_refs(seven, ipsw_dir, refs, work)
        skeleton = build_var_skeleton(seven, release_dir, ipsw_dir, work)
        fw_map = load_bixi_firmware(args, recipes)
        wifi_fw_map = load_bixi_wifi_firmware(Path(args.wifi_fw_dir), required=not args.no_wifi_fw)
        bt_fw_map = {} if args.no_bt_fw else load_bixi_bt_firmware(Path(args.bt_fw_dir), required=False)
        cam_fw_map = {} if args.no_camera_fw else load_bixi_camera_firmware(Path(args.camera_fw_dir))
        extra_fw_map = {**wifi_fw_map, **bt_fw_map, **cam_fw_map}

        staging = work / "root"
        staging.mkdir(mode=0o755)
        by_path = {r["path"]: r for r in recipes}
        entries = manifest["root"]["entries"] if isinstance(manifest["root"], dict) else manifest["root"]

        # Copy static open-source userland tree from release/root
        for rel, kind, mode, target in entries:
            dest = staging / rel
            if kind == "dir":
                dest.mkdir(parents=True, exist_ok=True)
            elif kind == "link":
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(target, dest)
            elif rel not in by_path:
                src_f = release_dir / "root" / rel
                if src_f.is_file():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src_f, dest)

        # Materialize recipes (plists, patched binaries, var.skel, launchd cache, zap/iris firmware)
        jobs_dir = staging / "LaunchDaemons"
        patch = localfiles.binary_patcher(release_dir)
        order = sorted(recipes, key=lambda r: r["kind"] == "cache")
        skipped_paths = set()
        for r in order:
            if r["kind"] == "firmware" and r["name"] not in fw_map:
                skipped_paths.add(r["path"])
                continue
            jobs = {p.name: p.read_bytes() for p in jobs_dir.glob("*.plist")} if r["kind"] == "cache" else {}
            data = localfiles.make(
                r,
                lambda ref: ios_files[ref].read_bytes(),
                skeleton,
                jobs,
                lambda name: fw_map[name],
                patch,
            )
            dst = staging / r["path"]
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)

        for rel, kind, mode, _ in reversed(entries):
            if kind == "link" or rel in skipped_paths:
                continue
            dest = staging / rel
            if dest.exists():
                os.chmod(dest, mode)

        # Inject local bixi WCN7860 Wi-Fi 7, Bluetooth & Camera firmware files into fw/
        fw_dir = staging / "fw"
        fw_dir.mkdir(parents=True, exist_ok=True)
        for fname, fdata in extra_fw_map.items():
            fp = fw_dir / fname
            fp.write_bytes(fdata)
            os.chmod(fp, 0o644)

        rebrand_control_ipa(staging / "share/AnnibaleControl.ipa")
        inject_bixi_oslog_dylib(staging, args.oslog_dylib)
        inject_bixi_fixes_dylib(staging, args.fixes_dylib)
        inject_bixi_media_dylib(staging, args.media_dylib)

        root_apfs = out_dir / "root.apfs"
        mkapfs_py = release_dir / "hackios-xnu-userland/tools/apfs/mkapfs.py"
        say(f"Building compressed helper APFS volume -> {root_apfs}...")
        run_mkapfs_inproc(mkapfs_py, ["-z", "--plain", "fw", "-o", str(root_apfs), f"{manifest['volume']}={staging}"])
        if extra_fw_map:
            verify_apfs_fw_files(release_dir, root_apfs, manifest["volume"], {k: len(v) for k, v in extra_fw_map.items()})
        say(f"[OK] root.apfs = {root_apfs.stat().st_size / (1 << 20):.2f} MiB (sha256={sha256_file(root_apfs)[:16]}...)")

        cmdline = finalize_cmdline(args.cmdline or DEFAULT_BIXI_CMDLINE, args.auto_wifi_mac, args.wifi_mac)
        package_xnup_payload(
            release_dir=release_dir,
            kernel_path=kernel_path,
            flashboot=flashboot,
            root_apfs=root_apfs,
            payload_out=out_dir / "bixi-xnu.payload",
            cmdline=cmdline,
            memsize=args.memsize,
        )


def _inject_optional_dylib(
    staging: Path,
    dylib_path: str | None,
    lib_rel: str,
    entry_line: str,
    label: str,
    flag_name: str,
) -> bool:
    lib_dst = staging / lib_rel
    inject_conf = staging / "etc/inject.conf"
    entry_prefix = f"/annibale/{lib_rel} "

    existing_lines: list[str] = []
    if inject_conf.is_file():
        existing_lines = [ln for ln in inject_conf.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    filtered = [ln for ln in existing_lines if not ln.startswith(entry_prefix)]

    if dylib_path:
        src = Path(dylib_path)
        if not src.is_file():
            raise SystemExit(f"ERROR: {flag_name} not found: {src}")
        lib_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, lib_dst)
        os.chmod(lib_dst, 0o755)
        filtered.append(entry_line)
        inject_conf.parent.mkdir(parents=True, exist_ok=True)
        inject_conf.write_text("\n".join(filtered) + "\n", encoding="utf-8")
        os.chmod(inject_conf, 0o644)
        say(f"  [{label} OK] Injected {lib_rel} ({lib_dst.stat().st_size} B) into etc/inject.conf")
        return True

    removed = False
    if lib_dst.is_file():
        lib_dst.unlink()
        removed = True
    if inject_conf.is_file() and len(filtered) != len(existing_lines):
        inject_conf.write_text("\n".join(filtered) + "\n", encoding="utf-8")
        removed = True
    if removed:
        say(f"  [{label} OK] Removed previous {Path(lib_rel).name} from root.apfs")
    return False


def inject_bixi_oslog_dylib(staging: Path, oslog_dylib: str | None) -> bool:
    """Install or cleanly remove /annibale/lib/libbixi-oslog.dylib and its etc/inject.conf entry (idempotent)."""
    return _inject_optional_dylib(
        staging=staging,
        dylib_path=oslog_dylib,
        lib_rel="lib/libbixi-oslog.dylib",
        entry_line="/annibale/lib/libbixi-oslog.dylib audiomxd VoiceMemos mediaserverd corespeechd CommCenter systemstatusd SpringBoard",
        label="DIAG",
        flag_name="--oslog-dylib",
    )


def inject_bixi_fixes_dylib(staging: Path, fixes_dylib: str | None) -> bool:
    """Install or cleanly remove /annibale/lib/libbixi-fixes.dylib and its etc/inject.conf entry (idempotent)."""
    return _inject_optional_dylib(
        staging=staging,
        dylib_path=fixes_dylib,
        lib_rel="lib/libbixi-fixes.dylib",
        entry_line="/annibale/lib/libbixi-fixes.dylib audiomxd VoiceMemos SpringBoard",
        label="FIX",
        flag_name="--fixes-dylib",
    )


def load_bixi_camera_firmware(camera_fw_dir: Path) -> dict[str, bytes]:
    """Generate bixi RWCTAB03 sensor profiles & RWCISP02 colour tuning from local on-device stock modules."""
    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    try:
        import bixi_camera_profile as bcp
    except ImportError as exc:
        say(f"  [CAM WARN] bixi_camera_profile.py not importable ({exc}); skipping camera profile generation")
        return {}

    search_dirs = [camera_fw_dir]
    for fallback in (Path("/odm/lib64/camera"), Path("/vendor/lib64/camera")):
        if fallback not in search_dirs:
            search_dirs.append(fallback)

    def find_cam_file(name: str) -> Path | None:
        for d in search_dirs:
            p = d / name
            if p.is_file():
                return p
        return None

    out: dict[str, bytes] = {}
    specs = (
        ("wide", BIXI_CAM_WIDE_MODULE, "camera-ovx8000-wide-mode19.tab", BIXI_CAM_WIDE_TUNED, "camera-ovx8000.isp"),
        ("front", BIXI_CAM_FRONT_MODULE, "camera-ov32b40-front-mode1.tab", BIXI_CAM_FRONT_TUNED, "camera-ov32b40.isp"),
        ("ultra", BIXI_CAM_ULTRA_MODULE, "camera-s5kjn5-ultra-mode5.tab", BIXI_CAM_ULTRA_TUNED, "camera-s5kjn5.isp"),
    )
    for role, mod_name, tab_name, tuned_name, isp_name in specs:
        mod_path = find_cam_file(mod_name)
        if mod_path is None:
            say(f"  [CAM MISS] {mod_name} not found in {[str(d) for d in search_dirs]}")
            continue
        mod_bytes = mod_path.read_bytes()
        blob, summary = bcp.export_bixi_profile(mod_bytes, role)
        out[tab_name] = blob
        say(
            f"  [CAM FW OK] fw/{tab_name} <- {mod_path} "
            f"({len(blob)} B, mode={summary['mode']}, {summary['width']}x{summary['height']}, vc={summary['virtual_channel']})"
        )
        tuned_path = find_cam_file(tuned_name)
        if tuned_path is not None:
            try:
                isp_blob, isp_sum = bcp.export_bixi_tuning(tuned_path.read_bytes(), mod_bytes, int(summary["mode"]))
                out[isp_name] = isp_blob
                say(
                    f"  [CAM ISP OK] fw/{isp_name} <- {tuned_path} "
                    f"({len(isp_blob)} B, ccm={isp_sum['ccm_lux_ranges']}, lsc={isp_sum['lsc_lux_ranges']}, refs={isp_sum['ref_lights']})"
                )
            except Exception as exc:
                say(f"  [CAM ISP WARN] failed to parse {tuned_path}: {exc} (continuing without ISP tuning)")
        else:
            say(f"  [CAM ISP SKIP] {tuned_name} absent (sensor will still capture with default neutral matrices)")
    return out


def inject_bixi_media_dylib(staging: Path, media_dylib: str | None) -> bool:
    """Replace /annibale/lib/libannibale-media.dylib with the bixi-adapted build and purge stale K90/mode3 camera tables."""
    if not media_dylib:
        return False
    src = Path(media_dylib)
    if not src.is_file():
        raise SystemExit(f"ERROR: --media-dylib not found: {src}")
    dst = staging / "lib/libannibale-media.dylib"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    os.chmod(dst, 0o755)
    for stale in (
        "camera-ov20b-front-mode4.tab",
        "camera-ov32b40-front-mode3.tab",
        "camera-ovx8000-wide-mode24.tab",
        "camera-ov20b40.isp",
    ):
        sp = staging / "fw" / stale
        if sp.is_file():
            sp.unlink()
    say(f"  [CAM LIB OK] Replaced lib/libannibale-media.dylib ({dst.stat().st_size} B) with bixi Stage 5 build")
    return True


def cmd_repack_payload(args) -> None:
    """Fast zero-IPSW-redownload upgrade: unpack existing root.apfs (or ESP payload), inject bixi WCN7860 Wi-Fi/BT/Camera fw/, repack with new kernel."""
    release_dir = Path(args.release).resolve()
    kernel_path = Path(args.kernel).resolve()
    out_dir = Path(args.output).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    if not kernel_path.is_file():
        raise SystemExit(f"ERROR: kernel not found: {kernel_path}")
    flashboot = release_dir / "payload/flashboot.apfs"
    if not flashboot.is_file():
        raise SystemExit(f"ERROR: flashboot.apfs not found: {flashboot}")

    manifest, _ = load_release(release_dir)
    vol_name = manifest["volume"]

    wifi_fw_map = load_bixi_wifi_firmware(Path(args.wifi_fw_dir), required=not args.no_wifi_fw)
    bt_fw_map = {} if args.no_bt_fw else load_bixi_bt_firmware(Path(args.bt_fw_dir), required=False)
    cam_fw_map = {} if args.no_camera_fw else load_bixi_camera_firmware(Path(args.camera_fw_dir))
    extra_fw_map = {**wifi_fw_map, **bt_fw_map, **cam_fw_map}

    with tempfile.TemporaryDirectory(prefix="bixi_repack_") as td:
        work = Path(td)
        src_apfs = work / "old_root.apfs"
        if args.existing_root_apfs and Path(args.existing_root_apfs).is_file():
            shutil.copyfile(args.existing_root_apfs, src_apfs)
            say(f"[OK] Using existing root.apfs: {args.existing_root_apfs}")
        elif args.existing_payload and Path(args.existing_payload).is_file():
            extract_ramdisk_from_xnup(Path(args.existing_payload), src_apfs)
        else:
            raise SystemExit(
                "ERROR: provide --existing-root-apfs or --existing-payload (e.g. existing ESP bixi-xnu.payload)"
            )

        staging = work / "root"
        say("Unpacking existing helper APFS volume (preserving all iOS 26 userland patches & permissions)...")
        n_entries = extract_apfs_tree(release_dir, src_apfs, vol_name, staging)
        say(f"[OK] Unpacked {n_entries} entries from existing root.apfs")

        for rel_bb in (
            "lib/CommCenter",
            "lib/libannibale-bb.dylib",
            "LaunchDaemons/com.apple.CommCenter.plist",
            "etc/com.apple.AppleBasebandManager.plist",
        ):
            bb_p = staging / rel_bb
            if bb_p.is_file():
                say(f"  [CELL OK] {rel_bb} ({bb_p.stat().st_size} B)")
            else:
                say(f"  [CELL WARN] {rel_bb} missing from existing root.apfs")

        fw_dir = staging / "fw"
        fw_dir.mkdir(parents=True, exist_ok=True)

        # Ensure GPU ZAP & VPU Iris firmware remain present
        for local_src, dst_name in ((args.zap, "gen80000_zap.mbn"), (args.iris, "vpu35_4v.mbn")):
            lp = Path(local_src)
            dp = fw_dir / dst_name
            if not dp.is_file() and lp.is_file():
                dp.write_bytes(lp.read_bytes())
                os.chmod(dp, 0o644)
                say(f"  [FW OK] fw/{dst_name} <- {lp} ({dp.stat().st_size} B)")

        # Inject / refresh bixi WCN7860 Wi-Fi 7, Bluetooth & Camera firmware
        for fname, fdata in extra_fw_map.items():
            fp = fw_dir / fname
            fp.write_bytes(fdata)
            os.chmod(fp, 0o644)

        rebrand_control_ipa(staging / "share/AnnibaleControl.ipa")
        inject_bixi_oslog_dylib(staging, args.oslog_dylib)
        inject_bixi_fixes_dylib(staging, args.fixes_dylib)
        inject_bixi_media_dylib(staging, args.media_dylib)

        root_apfs = out_dir / "root.apfs"
        mkapfs_py = release_dir / "hackios-xnu-userland/tools/apfs/mkapfs.py"
        say(f"Rebuilding compressed helper APFS volume with WCN7860 Wi-Fi/BT & Camera firmware -> {root_apfs}...")
        run_mkapfs_inproc(mkapfs_py, ["-z", "--plain", "fw", "-o", str(root_apfs), f"{vol_name}={staging}"])
        if extra_fw_map:
            verify_apfs_fw_files(release_dir, root_apfs, vol_name, {k: len(v) for k, v in extra_fw_map.items()})
            say(f"[VERIFIED] All {len(extra_fw_map)} bixi Wi-Fi/BT/Camera firmware files readable inside new root.apfs")
        say(f"[OK] root.apfs = {root_apfs.stat().st_size / (1 << 20):.2f} MiB (sha256={sha256_file(root_apfs)[:16]}...)")

        cmdline = finalize_cmdline(args.cmdline or DEFAULT_BIXI_CMDLINE, args.auto_wifi_mac, args.wifi_mac)
        package_xnup_payload(
            release_dir=release_dir,
            kernel_path=kernel_path,
            flashboot=flashboot,
            root_apfs=root_apfs,
            payload_out=out_dir / "bixi-xnu.payload",
            cmdline=cmdline,
            memsize=args.memsize,
        )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("ipsw", help="Download & decrypt Apple iOS 26.6.2 (23G90) DMGs")
    p.add_argument("--release", required=True, help="Unpacked hackios-k90-v0.3.15 directory")
    p.add_argument("--ipsw-dir", required=True, help="Output directory for os/systemos/appos DMGs")
    p.add_argument("--lzfse-lib", default=None, help="Explicit path to liblzfse.so.1")

    p = sub.add_parser("write-darwin", help="Write os/systemos/appos DMGs into darwin partition")
    p.add_argument("--release", required=True)
    p.add_argument("--ipsw-dir", required=True)
    p.add_argument("--device", default="/dev/block/by-name/darwin")
    p.add_argument("--force", action="store_true", help="Force rewrite even if APFS NXSB already present")

    p = sub.add_parser("format-var", help="Format darwin_var as APFS Data volume")
    p.add_argument("--release", required=True)
    p.add_argument("--device", default="/dev/block/by-name/darwin_var")
    p.add_argument("--force", action="store_true", help="Overwrite existing APFS volume")

    p = sub.add_parser("build-payload", help="Build bixi root.apfs & XNUP bixi-xnu.payload from IPSW")
    p.add_argument("--release", required=True)
    p.add_argument("--ipsw-dir", required=True)
    p.add_argument("--kernel", required=True, help="Path to bixi mach.development.bixi")
    p.add_argument("--zap", default="/odm/firmware/gen80000_zap.mbn")
    p.add_argument("--iris", default="/odm/firmware/vpu35_4v.mbn")
    p.add_argument("--wifi-fw-dir", default="/vendor/firmware_mnt/image/peach")
    p.add_argument("--no-wifi-fw", action="store_true", help="Skip WCN7860 Wi-Fi firmware extraction")
    p.add_argument("--bt-fw-dir", default="/vendor/bt_firmware/image")
    p.add_argument("--no-bt-fw", action="store_true", help="Skip WCN7860 Bluetooth firmware extraction")
    p.add_argument("--camera-fw-dir", default="/odm/lib64/camera")
    p.add_argument("--no-camera-fw", action="store_true", help="Skip bixi stock camera RWCTAB03/RWCISP02 export")
    p.add_argument("--oslog-dylib", default=None, help="Optional temporary libbixi-oslog.dylib to inject into root.apfs")
    p.add_argument("--fixes-dylib", default=None, help="Optional libbixi-fixes.dylib to inject into root.apfs")
    p.add_argument("--media-dylib", default=None, help="Optional bixi-adapted libannibale-media.dylib to install into root.apfs")
    p.add_argument("--auto-wifi-mac", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--wifi-mac", default=None, help="Explicit wlan0 permanent MAC (overrides ethtool)")
    p.add_argument("--seven-zip", default=None)
    p.add_argument("--memsize", default="200000000", help="Hex XNU RAM window (default 0x200000000 = 8 GB)")
    p.add_argument("--cmdline", default=DEFAULT_BIXI_CMDLINE)
    p.add_argument("-o", "--output", required=True)

    p = sub.add_parser("repack-payload", help="Fast zero-IPSW upgrade: inject WCN7860 Wi-Fi/BT/Camera fw/ into existing root.apfs & repack with new kernel")
    p.add_argument("--release", required=True)
    p.add_argument("--kernel", required=True, help="Path to new bixi mach.development.bixi")
    p.add_argument("--existing-root-apfs", default=None, help="Existing root.apfs path")
    p.add_argument("--existing-payload", default=None, help="Existing ESP bixi-xnu.payload (extracts ramdisk if root.apfs missing)")
    p.add_argument("--zap", default="/odm/firmware/gen80000_zap.mbn")
    p.add_argument("--iris", default="/odm/firmware/vpu35_4v.mbn")
    p.add_argument("--wifi-fw-dir", default="/vendor/firmware_mnt/image/peach")
    p.add_argument("--no-wifi-fw", action="store_true", help="Skip WCN7860 Wi-Fi firmware injection")
    p.add_argument("--bt-fw-dir", default="/vendor/bt_firmware/image")
    p.add_argument("--no-bt-fw", action="store_true", help="Skip WCN7860 Bluetooth firmware injection")
    p.add_argument("--camera-fw-dir", default="/odm/lib64/camera")
    p.add_argument("--no-camera-fw", action="store_true", help="Skip bixi stock camera RWCTAB03/RWCISP02 export")
    p.add_argument("--oslog-dylib", default=None, help="Optional temporary libbixi-oslog.dylib to inject into root.apfs")
    p.add_argument("--fixes-dylib", default=None, help="Optional libbixi-fixes.dylib to inject into root.apfs")
    p.add_argument("--media-dylib", default=None, help="Optional bixi-adapted libannibale-media.dylib to install into root.apfs")
    p.add_argument("--auto-wifi-mac", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--wifi-mac", default=None, help="Explicit wlan0 permanent MAC (overrides ethtool)")
    p.add_argument("--memsize", default="200000000", help="Hex XNU RAM window (default 0x200000000 = 8 GB)")
    p.add_argument("--cmdline", default=DEFAULT_BIXI_CMDLINE)
    p.add_argument("-o", "--output", required=True)

    args = ap.parse_args()
    if args.cmd == "ipsw":
        cmd_ipsw(args)
    elif args.cmd == "write-darwin":
        cmd_write_darwin(args)
    elif args.cmd == "format-var":
        cmd_format_var(args)
    elif args.cmd == "build-payload":
        cmd_build_payload(args)
    elif args.cmd == "repack-payload":
        cmd_repack_payload(args)


if __name__ == "__main__":
    main()
