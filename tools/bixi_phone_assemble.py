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
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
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
# Hardware-verified Stage 3.1 SpringBoard baseline for Xiaomi MIX Flip 2 (bixi):
#   - Core 7 + 7 cores (Core 0 stays with UEFI loader for live blackbox & block fallback)
#   - Native UFS 4.0 (ufs_native=1) + CPUCP SCMI cpufreq=1 (unlocks TSENS & 1100 MHz Adreno 830)
#   - Adreno 830 hardware Metal (adreno8=23, adreno8_return=0, metal=1, apple3=1)
#   - Synaptics S3910 inner touch (touchscreen=2, timed TLMM SPI) + PMK8550/PM8550 buttons=1
#   - Dual-cell BQ27Z561 battery (battery=1, 3900+1265=5165 mAh + bixi JEITA) + PMIH010X 170 Hz haptic (hv_haptic=4)
#   - DPU 12.0 A/B flip + QSEED3LITE zero-copy 120 Hz scanout (fb_flip=2 fb_direct=1, 1206x2622 -> 1224x2912)
#   - K90-only peripherals (QFS4008 mesa, K90 sensors/pcie/bt/cam) explicitly off
DEFAULT_BIXI_CMDLINE = (
    "boot_defaults=0 debug=0x8 rootdev=md0 root_apfs=ufs_darwin launchd_unsecure_cache=1 "
    "autounlock=1 small_cores_after=0 bootcpu=7 cpus=7 dl_max=1 "
    "ufs=2 ufs_native=1 ufs_native_auto_hibern8=2 cpufreq=1 "
    "adreno8=23 adreno8_keep=1 adreno8_return=0 adreno8_pause=0 adreno8_fine=0 adreno8_watch=0 "
    "adreno8_speed=14 adreno8_secure_preflight=4 gpu_coherent=1 metal=1 "
    "touchscreen=2 touch_poll_us=4000 buttons=1 battery=1 hv_haptic=4 "
    "fb_flip=2 fb_direct=1 fb_beat=0 fb_hz=120 fb_ca_hz=120 fbwidth=1206 fbheight=2622 fbpitch=460 fb_threads=4"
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
            say(f"  [FW SKIP] {name} (source={src}, disabled on Stage 2 first desktop bring-up)")
    return fw


def run_mkapfs_inproc(mkapfs_py: Path, mkapfs_args: list[str]) -> None:
    """Run upstream mkapfs.py in-process with ThreadPoolExecutor (Android lacks /dev/shm for sem_open)."""
    import concurrent.futures
    import importlib.util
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

        # Materialize recipes (plists, patched binaries, var.skel, launchd cache, available firmware)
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

        root_apfs = out_dir / "root.apfs"
        mkapfs_py = release_dir / "hackios-xnu-userland/tools/apfs/mkapfs.py"
        say(f"Building compressed helper APFS volume -> {root_apfs}...")
        run_mkapfs_inproc(mkapfs_py, ["-z", "--plain", "fw", "-o", str(root_apfs), f"{manifest['volume']}={staging}"])
        say(f"[OK] root.apfs = {root_apfs.stat().st_size / (1 << 20):.2f} MiB (sha256={sha256_file(root_apfs)[:16]}...)")

        payload_out = out_dir / "bixi-xnu.payload"
        mkpayload_py = release_dir / "hackios-xnu-kernel/xnuloader/mkpayload.py"
        cmdline = args.cmdline or DEFAULT_BIXI_CMDLINE
        memsize = (args.memsize or "200000000").lower().replace("0x", "")
        say(f"Packaging final Stage 2 XNUP payload -> {payload_out}...")
        say(f"  memsize: 0x{memsize}")
        say(f"  cmdline: {cmdline}")
        mkp_cmd = [
            sys.executable, mkpayload_py,
            "-o", payload_out,
            f"kernel={kernel_path}",
            f"rdimage={flashboot}",
            f"ramdisk={root_apfs}",
            "--identity", "v57",
            "--cmdline", cmdline,
        ]
        if memsize:
            mkp_cmd += ["--memsize", memsize]
        run_checked(mkp_cmd)

        psz = payload_out.stat().st_size
        if psz > (128 << 20):
            raise SystemExit(f"ERROR: payload size {psz} exceeds 128 MiB PAYLOAD_CONTAINER_MAX!")
        say(f"[DONE] {payload_out} = {psz / (1 << 20):.2f} MiB ({psz} bytes), sha256={sha256_file(payload_out)}")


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

    p = sub.add_parser("build-payload", help="Build bixi root.apfs & Stage 2 XNUP bixi-xnu.payload")
    p.add_argument("--release", required=True)
    p.add_argument("--ipsw-dir", required=True)
    p.add_argument("--kernel", required=True, help="Path to bixi Stage 2 mach.development.bixi")
    p.add_argument("--zap", default="/odm/firmware/gen80000_zap.mbn")
    p.add_argument("--iris", default="/odm/firmware/vpu35_4v.mbn")
    p.add_argument("--seven-zip", default=None)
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


if __name__ == "__main__":
    main()
