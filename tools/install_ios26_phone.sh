#!/system/bin/sh
# install_ios26_phone.sh — Pure on-device (PC-free, Termux-free) iOS 26.6.2 (23G90) installer
# for Xiaomi MIX Flip 2 (bixi / SM8750-AB).
#
# Safety guarantees:
#   - Zero boot_a/boot_b writes, zero UFS LUN4 / GPT slot writes, zero qbootctl.
#   - Uses self-contained Alpine v3.21 aarch64 musl runtime under /data/local/tmp/bixi_env
#     (leaves Android /system and /vendor untouched).
#   - Downloads official Apple iPhone18,3 26.6.2 (23G90) DMGs directly from updates.cdn-apple.com,
#     writes them into /dev/block/by-name/darwin, formats /dev/block/by-name/darwin_var as APFS,
#     reads local /odm/firmware/{gen80000_zap,vpu35_4v}.mbn, builds root.apfs + bixi-xnu.payload,
#     and deploys loader-bixi.efi + bixi-xnu.payload onto 512 MiB win_esp.
#   - Resumable & idempotent: safe to re-run after network interruption.
#
# Usage (as root in MT Manager terminal):
#   sh /data/local/tmp/install_ios26_phone.sh
#   sh /data/local/tmp/install_ios26_phone.sh --keep-ipsw   # keep 15 GB DMGs for fast re-assembly
#   sh /data/local/tmp/install_ios26_phone.sh --no-gpu      # disable Adreno 830 (software render fallback)
set -eu

BIXI_TAG="${BIXI_TAG:-v0.8.9-stage5-bixi-front-mode1-multiscale-nr}"
BIXI_BASE_URL="https://github.com/Akenari011/bixi-ios/releases/download/${BIXI_TAG}"
K90_REL_URL="https://github.com/iola1999/hackios-redmi-k90-annibale/releases/download/v0.3.15/hackios-k90-v0.3.15.tar.gz"
ALPINE_MIRROR="${ALPINE_MIRROR:-https://dl-cdn.alpinelinux.org/alpine/v3.21}"

WORK="/data/local/tmp/bixi_ios26"
ENV_DIR="${WORK}/env"
REL_DIR="${WORK}/k90-v0.3.15"
IPSW_DIR="${WORK}/ipsw"
OUT_DIR="${WORK}/out"
ESP_MNT="/data/local/tmp/m_win_esp"

KEEP_IPSW=0
NO_GPU=0
NO_WIFI=0
NO_BT=0
NO_MODEM=0
NO_CAMERA=0
UPGRADE_ONLY=0
for arg in "$@"; do
    case "$arg" in
        --keep-ipsw) KEEP_IPSW=1 ;;
        --no-gpu)    NO_GPU=1 ;;
        --no-wifi)   NO_WIFI=1 ;;
        --no-bt)     NO_BT=1 ;;
        --no-modem)  NO_MODEM=1 ;;
        --no-camera) NO_CAMERA=1 ;;
        --upgrade)   UPGRADE_ONLY=1 ;;
        *) echo "Unknown arg: $arg"; exit 1 ;;
    esac
done

echo "================================================================="
echo " bixi-ios Stage 5.8 On-Device iOS 26.6.2 (23G90) Installer/Upgrader"
echo " Release: ${BIXI_TAG} | Zero-PC | Zero-Termux | Zero-Slot-Write"
echo "================================================================="

if [ "$(id -u)" != "0" ]; then
    echo "[ERR] Please run as root (su)."
    exit 1
fi

for p in win_esp darwin darwin_var darwin_nvram; do
    if [ ! -e "/dev/block/by-name/${p}" ]; then
        echo "[ERR] Partition /dev/block/by-name/${p} missing! Complete quad-136 GPT carve first."
        exit 1
    fi
done

if ! command -v curl >/dev/null 2>&1; then
    echo "[ERR] curl not found in PATH."
    exit 1
fi

mkdir -p "${WORK}" "${ENV_DIR}" "${IPSW_DIR}" "${OUT_DIR}"

# -------------------------------------------------------------------------
# [Step 1/6] Bootstrap portable Alpine v3.21 aarch64 musl Python + 7zz + liblzfse
# -------------------------------------------------------------------------
PY_LD="${ENV_DIR}/lib/ld-musl-aarch64.so.1"
PY_LIB="${ENV_DIR}/usr/lib:${ENV_DIR}/lib"
PY_BIN="${ENV_DIR}/usr/bin/python3"
SEVEN_BIN="${ENV_DIR}/usr/bin/7zz"
PY_WRAP="${ENV_DIR}/python3-musl.sh"

write_wrappers() {
    cat > "${PY_WRAP}" <<EOF
#!/system/bin/sh
export SSL_CERT_FILE="${ENV_DIR}/etc/ssl/certs/ca-certificates.crt"
export PYTHONHOME="${ENV_DIR}/usr"
export PYTHONPATH="${ENV_DIR}/usr/lib/python3.12:${ENV_DIR}/usr/lib/python3.12/lib-dynload:${ENV_DIR}/usr/lib/python3.12/site-packages"
export CRYPTOGRAPHY_OPENSSL_NO_LEGACY=1
export OPENSSL_MODULES="${ENV_DIR}/usr/lib/ossl-modules"
export BIXI_PY_WRAPPER="${PY_WRAP}"
exec "${PY_LD}" --library-path "${PY_LIB}" "${PY_BIN}" "\$@"
EOF
    chmod 755 "${PY_WRAP}"

    cat > "${ENV_DIR}/7zz-musl.sh" <<EOF
#!/system/bin/sh
exec "${PY_LD}" --library-path "${PY_LIB}" "${SEVEN_BIN}" "\$@"
EOF
    chmod 755 "${ENV_DIR}/7zz-musl.sh"
}

run_py() {
    "${PY_WRAP}" "$@"
}

if [ ! -x "${PY_BIN}" ] || [ ! -x "${SEVEN_BIN}" ] || [ ! -f "${ENV_DIR}/usr/lib/liblzfse.so.1" ] || [ ! -x "${PY_WRAP}" ]; then
    echo "[Step 1/6] Bootstrapping portable Alpine v3.21 aarch64 runtime (~22 MiB)..."
    mkdir -p "${WORK}/apks"
    for repo in main community; do
        curl -fL# "${ALPINE_MIRROR}/${repo}/aarch64/APKINDEX.tar.gz" -o "${WORK}/apks/${repo}.idx.tar.gz"
        tar -xzf "${WORK}/apks/${repo}.idx.tar.gz" -C "${WORK}/apks" APKINDEX
        mv "${WORK}/apks/APKINDEX" "${WORK}/apks/${repo}.INDEX"
    done

    install_apk() {
        repo="$1"
        pkg="$2"
        ver="$(awk -v p="$pkg" 'BEGIN{RS="";FS="\n"} {n="";v=""; for(i=1;i<=NF;i++){if($i=="P:"p) n=1; if($i~/^V:/) v=substr($i,3)} if(n){print v; exit}}' "${WORK}/apks/${repo}.INDEX")"
        if [ -z "${ver}" ]; then
            echo "[ERR] Package ${pkg} not found in Alpine ${repo}"
            exit 1
        fi
        apk_file="${WORK}/apks/${pkg}-${ver}.apk"
        if [ ! -f "${apk_file}" ]; then
            echo "  [APK] ${pkg}-${ver}"
            curl -fL# "${ALPINE_MIRROR}/${repo}/aarch64/${pkg}-${ver}.apk" -o "${apk_file}"
        fi
        tar -xzf "${apk_file}" -C "${ENV_DIR}" 2>/dev/null || true
    }

    for pkg in musl libgcc libstdc++ zlib libbz2 xz-libs libffi libexpat mpdecimal \
               gdbm sqlite-libs libncursesw libpanelw readline libssl3 libcrypto3 \
               ca-certificates-bundle python3 py3-cparser py3-cffi 7zip; do
        install_apk main "${pkg}"
    done
    install_apk community py3-cryptography

    echo "  [DL] ABI-neutral ARM64 liblzfse.so.1 (${BIXI_TAG})..."
    curl -fL# "${BIXI_BASE_URL}/liblzfse.so.1" -o "${ENV_DIR}/usr/lib/liblzfse.so.1"
    ln -sf liblzfse.so.1 "${ENV_DIR}/usr/lib/liblzfse.so"

    write_wrappers
    rm -rf "${WORK}/apks"
    echo "  [OK] Portable Python & 7zz verified:"
    run_py -c 'import cryptography, ctypes, os, subprocess; ctypes.CDLL("'"${ENV_DIR}/usr/lib/liblzfse.so.1"'"); assert subprocess.run([os.environ["BIXI_PY_WRAPPER"], "-c", "print(123)"], capture_output=True, text=True).stdout.strip()=="123"; print("  Python + cryptography + liblzfse + subprocess OK!")'
else
    write_wrappers
    echo "[Step 1/6] Portable Alpine runtime already ready, skipping."
fi

# -------------------------------------------------------------------------
# [Step 2/6] Fetch bixi Stage 3 kernel/loader & upstream v0.3.15 OSS skeleton
# -------------------------------------------------------------------------
echo "[Step 2/6] Downloading bixi Stage 5.0 kernel, boot menu, loader, userland fixes/media dylibs, camera exporter & v0.3.15 OSS skeleton..."
curl -fL# "${BIXI_BASE_URL}/bixi_phone_assemble.py" -o "${WORK}/bixi_phone_assemble.py"
curl -fL# "${BIXI_BASE_URL}/bixi_camera_profile.py" -o "${WORK}/bixi_camera_profile.py"
curl -fL# "${BIXI_BASE_URL}/BixiBootMenu.efi"       -o "${WORK}/BixiBootMenu.efi"
curl -fL# "${BIXI_BASE_URL}/loader-bixi.efi"        -o "${WORK}/loader-bixi.efi"
curl -fL# "${BIXI_BASE_URL}/mach.development.bixi"  -o "${WORK}/mach.development.bixi"
curl -fL# "${BIXI_BASE_URL}/libbixi-fixes.dylib"    -o "${WORK}/libbixi-fixes.dylib"
curl -fL# "${BIXI_BASE_URL}/libannibale-media.dylib" -o "${WORK}/libannibale-media.dylib"

if [ ! -f "${REL_DIR}/manifest.json" ]; then
    curl -fL# "${K90_REL_URL}" -o "${WORK}/hackios-k90-v0.3.15.tar.gz"
    mkdir -p "${REL_DIR}"
    echo "  Extracting open-source v0.3.15 userland skeleton..."
    tar -xzf "${WORK}/hackios-k90-v0.3.15.tar.gz" -C "${REL_DIR}" --strip-components=1
    rm -f "${WORK}/hackios-k90-v0.3.15.tar.gz"
else
    echo "  [SKIP] ${REL_DIR} already unpacked."
fi

# -------------------------------------------------------------------------
# Build CMDLINE (native 1224x2910 aspect + centered Dynamic Island + WCN7860 Wi-Fi 7 + BT + Camera)
# -------------------------------------------------------------------------
CMDLINE="boot_defaults=0 rootdev=md0 root_apfs=ufs_darwin launchd_unsecure_cache=1 autounlock=1 small_cores_after=0 bootcpu=7 cpus=7 dl_max=1 ufs=2 ufs_native=1 ufs_native_auto_hibern8=2 cpufreq=1 adreno8=23 adreno8_keep=1 adreno8_pause=0 adreno8_watch=0 adreno8_speed=14 adreno8_secure_preflight=4 gpu_coherent=1 metal=1 touchscreen=2 touch_poll_us=4000 buttons=1 battery=1 hv_haptic=4 fb_flip=2 fb_beat=0 fb_hz=120 fb_ca_hz=120 fbwidth=1224 fbheight=2910 fbpitch=460 fb_threads=4"
if [ "${NO_WIFI}" = "0" ]; then
    CMDLINE="${CMDLINE} pcie=10 pcie_power=1 pcie_sleep_clock=board pcie_smps_hpm=1 pcie_bt_en=1 pcie_aop_pdc=1 pcie_rddm=1 wifi_mlo=1 wifi_station=1 wifi_ba=1 wifi_lpi=3 wifi_awdl=0 wifi_card_sleep=0"
    if [ "${NO_BT}" = "0" ]; then
        CMDLINE="${CMDLINE} bt=4 bt_no_ibs=1 bt_baud=3200000"
    else
        echo "  [INFO] --no-bt active: booting without WCN7860 Bluetooth."
    fi
else
    echo "  [INFO] --no-wifi active: booting without WCN7860 PCIe/Wi-Fi/BT."
fi
if [ "${NO_MODEM}" = "0" ]; then
    CMDLINE="${CMDLINE} modem=3 bb=1 ipa_data=1 bb_sim_activation=1 modem_nas_usage=2 bb_radio_diag=1"
else
    echo "  [INFO] --no-modem active: booting without SM8750 MPSS/IPA cellular."
fi
if [ "${NO_CAMERA}" = "0" ]; then
    CMDLINE="${CMDLINE} cam=5"
else
    echo "  [INFO] --no-camera active: booting without SM8750 OVX8000/OV32B40 camera pipeline."
fi
if [ "${NO_GPU}" = "1" ]; then
    CMDLINE="boot_defaults=0 debug=0x8 rootdev=md0 root_apfs=ufs_darwin launchd_unsecure_cache=1 autounlock=1 small_cores_after=0 bootcpu=7 cpus=7 dl_max=1 ufs=2 ufs_native=0 cpufreq=1 adreno8=0 metal=1 touchscreen=2 touch_poll_us=4000 buttons=1 fb_flip=0 fbwidth=1224 fbheight=2910 fbpitch=460 fb_threads=2"
    echo "  [INFO] --no-gpu active: using software rendering fallback."
fi

if [ "${UPGRADE_ONLY}" = "1" ]; then
    echo "[Step 3-5/6] Fast --upgrade mode (zero IPSW redownload): injecting local WCN7860 Wi-Fi/BT & Camera fw/ & repacking payload..."
    mkdir -p "${ESP_MNT}"
    umount "${ESP_MNT}" 2>/dev/null || true
    mount -t vfat -o ro /dev/block/by-name/win_esp "${ESP_MNT}"
    EXISTING_ESP_PAYLOAD=""
    if [ -f "${ESP_MNT}/EFI/bixi-ios/bixi-xnu.payload" ]; then
        cp "${ESP_MNT}/EFI/bixi-ios/bixi-xnu.payload" "${WORK}/prev-bixi-xnu.payload"
        EXISTING_ESP_PAYLOAD="${WORK}/prev-bixi-xnu.payload"
    fi
    umount "${ESP_MNT}" || true

    REPACK_ARGS="--release ${REL_DIR} --kernel ${WORK}/mach.development.bixi --zap /odm/firmware/gen80000_zap.mbn --iris /odm/firmware/vpu35_4v.mbn --wifi-fw-dir /vendor/firmware_mnt/image/peach --bt-fw-dir /vendor/bt_firmware/image --camera-fw-dir /odm/lib64/camera --fixes-dylib ${WORK}/libbixi-fixes.dylib --media-dylib ${WORK}/libannibale-media.dylib --memsize 200000000 -o ${OUT_DIR}"
    if [ -f "${OUT_DIR}/root.apfs" ]; then
        REPACK_ARGS="${REPACK_ARGS} --existing-root-apfs ${OUT_DIR}/root.apfs"
    elif [ -n "${EXISTING_ESP_PAYLOAD}" ]; then
        REPACK_ARGS="${REPACK_ARGS} --existing-payload ${EXISTING_ESP_PAYLOAD}"
    else
        echo "[ERR] Neither ${OUT_DIR}/root.apfs nor ESP bixi-xnu.payload found; run without --upgrade for full install."
        exit 1
    fi
    if [ "${NO_WIFI}" = "1" ]; then
        REPACK_ARGS="${REPACK_ARGS} --no-wifi-fw --no-bt-fw --no-auto-wifi-mac"
    elif [ "${NO_BT}" = "1" ]; then
        REPACK_ARGS="${REPACK_ARGS} --no-bt-fw"
    fi
    if [ "${NO_CAMERA}" = "1" ]; then
        REPACK_ARGS="${REPACK_ARGS} --no-camera-fw"
    fi
    # shellcheck disable=SC2086
    run_py "${WORK}/bixi_phone_assemble.py" repack-payload ${REPACK_ARGS} --cmdline "${CMDLINE}"
    rm -f "${WORK}/prev-bixi-xnu.payload"
else
    # -------------------------------------------------------------------------
    # [Step 3/6] Download & decrypt Apple iOS 26.6.2 (23G90) DMGs from Apple CDN
    # -------------------------------------------------------------------------
    echo "[Step 3/6] Downloading & decrypting official Apple iOS 26.6.2 (23G90) DMGs (~10.4 GB dl -> 15 GB)..."
    run_py "${WORK}/bixi_phone_assemble.py" ipsw \
        --release "${REL_DIR}" \
        --ipsw-dir "${IPSW_DIR}" \
        --lzfse-lib "${ENV_DIR}/usr/lib/liblzfse.so.1"

    # -------------------------------------------------------------------------
    # [Step 4/6] Write unmodified Apple DMGs into sda36 (darwin) & format sda37 (darwin_var)
    # -------------------------------------------------------------------------
    echo "[Step 4/6] Writing Apple DMGs into /dev/block/by-name/darwin & formatting darwin_var APFS..."
    run_py "${WORK}/bixi_phone_assemble.py" write-darwin \
        --release "${REL_DIR}" \
        --ipsw-dir "${IPSW_DIR}" \
        --device /dev/block/by-name/darwin

    run_py "${WORK}/bixi_phone_assemble.py" format-var \
        --release "${REL_DIR}" \
        --device /dev/block/by-name/darwin_var

    # -------------------------------------------------------------------------
    # [Step 5/6] Assemble bixi root.apfs (with local WCN7860 Wi-Fi/BT & Camera fw/) + XNUP payload
    # -------------------------------------------------------------------------
    echo "[Step 5/6] Assembling bixi Stage 5.0 root.apfs & bixi-xnu.payload..."
    BUILD_EXTRA=""
    if [ "${NO_WIFI}" = "1" ]; then
        BUILD_EXTRA="--no-wifi-fw --no-bt-fw --no-auto-wifi-mac"
    elif [ "${NO_BT}" = "1" ]; then
        BUILD_EXTRA="--no-bt-fw"
    fi
    if [ "${NO_CAMERA}" = "1" ]; then
        BUILD_EXTRA="${BUILD_EXTRA} --no-camera-fw"
    fi
    # shellcheck disable=SC2086
    run_py "${WORK}/bixi_phone_assemble.py" build-payload \
        --release "${REL_DIR}" \
        --ipsw-dir "${IPSW_DIR}" \
        --kernel "${WORK}/mach.development.bixi" \
        --zap /odm/firmware/gen80000_zap.mbn \
        --iris /odm/firmware/vpu35_4v.mbn \
        --wifi-fw-dir /vendor/firmware_mnt/image/peach \
        --bt-fw-dir /vendor/bt_firmware/image \
        --camera-fw-dir /odm/lib64/camera \
        --fixes-dylib "${WORK}/libbixi-fixes.dylib" \
        --media-dylib "${WORK}/libannibale-media.dylib" \
        --seven-zip "${ENV_DIR}/7zz-musl.sh" \
        --memsize 200000000 \
        ${BUILD_EXTRA} \
        --cmdline "${CMDLINE}" \
        -o "${OUT_DIR}"
fi

# -------------------------------------------------------------------------
# [Step 6/6] Deploy Stage 5.0 loader-bixi.efi + bixi-xnu.payload onto 512 MiB win_esp
# -------------------------------------------------------------------------
echo "[Step 6/6] Deploying Stage 5.0 boot menu, loader & payload onto 512 MiB win_esp..."
mkdir -p "${ESP_MNT}"
umount "${ESP_MNT}" 2>/dev/null || true
mount -t vfat -o rw /dev/block/by-name/win_esp "${ESP_MNT}"
mkdir -p "${ESP_MNT}/EFI/BOOT" "${ESP_MNT}/EFI/bixi-ios"
cp "${WORK}/BixiBootMenu.efi"      "${ESP_MNT}/EFI/BOOT/BOOTAA64.EFI"
cp "${WORK}/loader-bixi.efi"       "${ESP_MNT}/EFI/bixi-ios/loader-bixi.efi"
cp "${OUT_DIR}/bixi-xnu.payload"   "${ESP_MNT}/EFI/bixi-ios/bixi-xnu.payload"
rm -f "${ESP_MNT}/bixi-xnu.payload" "${ESP_MNT}/EFI/bixi-ios/bixi_xnu_last.log"
sync
ls -lh "${ESP_MNT}/EFI/BOOT/" "${ESP_MNT}/EFI/bixi-ios/"
sha256sum "${ESP_MNT}/EFI/BOOT/BOOTAA64.EFI" "${ESP_MNT}/EFI/bixi-ios/loader-bixi.efi" "${ESP_MNT}/EFI/bixi-ios/bixi-xnu.payload"
df -h "${ESP_MNT}"
umount "${ESP_MNT}"
rmdir "${ESP_MNT}" 2>/dev/null || true
if [ -d /dev/logfs/EFI/BOOT ]; then
    cp "${WORK}/BixiBootMenu.efi" /dev/logfs/EFI/BOOT/BOOTAA64.EFI
    sync
    echo "  [OK] Refreshed /dev/logfs/EFI/BOOT/BOOTAA64.EFI (BixiBootMenu.efi)"
fi

if [ "${UPGRADE_ONLY}" = "0" ] && [ "${KEEP_IPSW}" = "0" ]; then
    echo "Cleaning temporary 15 GB IPSW DMGs to free /data space..."
    rm -rf "${IPSW_DIR}"
fi
sync

echo ""
echo "================================================================="
echo " DONE! Xiaomi MIX Flip 2 (bixi) Stage 4.5 iOS 26.6.2 is READY!"
echo " Features: 1224x2910 + Island + Audio + Wi-Fi 7/BT + 5G/IPA"
echo " Next: Reboot into PABL-FB -> select [1] iOS 26.6.2 (23G90)!"
echo "================================================================="
