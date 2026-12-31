#!/system/bin/sh
# setup_win_esp_stage1.sh — Format 512 MiB win_esp (4 KiB FAT32) & deploy
# BixiBootMenu.efi + loader-bixi.efi + Stage 1 XNU 12377.121.6 payload.
#
# Zero slot writes, zero boot_a/boot_b writes, preserves existing bixi-woa loader.
set -eu

TAG="v0.3.0-stage1-xnu-boot"
BASE_URL="https://github.com/Akenari011/bixi-ios/releases/download/${TAG}"

SHA_MENU="0456540f426d682ecb874138e61f5c6b65409810c99e274d9a9340b6bb8de5f0"
SHA_LOADER="0a75a1854530a748bf7f8664cb93cd4f726bb3f63c80a5eecc90453d67516eb9"
SHA_PAYLOAD="8878391b8fb2a1ee39ce2bfc074aa201a1e7c62879c7cda2281e035352cf87fd"

ESP_DEV="/dev/block/by-name/win_esp"
MNT="/data/local/tmp/m_win_esp"
STAGE="/data/local/tmp/bixi_stage1_dl"

echo "=== bixi-ios Stage 1 Multiboot ESP Setup (${TAG}) ==="

if [ "$(id -u)" != "0" ]; then
    echo "[ERR] Please run as root."
    exit 1
fi

if [ ! -e "${ESP_DEV}" ]; then
    echo "[ERR] ${ESP_DEV} not found! Ensure multiboot GPT carve succeeded and device rebooted."
    exit 1
fi

mkdir -p "${MNT}" "${STAGE}"
umount "${MNT}" 2>/dev/null || true

# [1/5] Mount win_esp; format as 4 KiB-sector FAT32 only if not already valid FAT
echo "[1/5] Checking/formatting ${ESP_DEV} (4 KiB FAT32)..."
if mount -t vfat -o rw "${ESP_DEV}" "${MNT}" 2>/dev/null; then
    echo "  [OK] Existing FAT filesystem mounted on ${MNT}"
else
    echo "  [INFO] No FAT filesystem on ${ESP_DEV}, formatting 4 KiB FAT32 (1 sector/cluster)..."
    if command -v mkfs.fat >/dev/null 2>&1; then
        mkfs.fat -F 32 -S 4096 -s 1 -n BIXI_ESP "${ESP_DEV}"
    elif command -v mkfs.vfat >/dev/null 2>&1; then
        mkfs.vfat -F 32 -S 4096 -s 1 -n BIXI_ESP "${ESP_DEV}"
    elif command -v newfs_msdos >/dev/null 2>&1; then
        newfs_msdos -F 32 -S 4096 -c 1 -L BIXI_ESP "${ESP_DEV}"
    elif [ -x /system/bin/newfs_msdos ]; then
        /system/bin/newfs_msdos -F 32 -S 4096 -c 1 -L BIXI_ESP "${ESP_DEV}"
    else
        echo "[ERR] Neither mkfs.fat nor newfs_msdos found in PATH."
        exit 1
    fi
    sync
    mount -t vfat -o rw "${ESP_DEV}" "${MNT}"
    echo "  [OK] Formatted & mounted ${ESP_DEV} -> ${MNT}"
fi

# [2/5] Download and SHA-256 verify Stage 1 artifacts
echo "[2/5] Downloading BixiBootMenu.efi, loader-bixi.efi & bixi-xnu-stage1.payload (~22 MiB)..."
curl -fL "${BASE_URL}/BixiBootMenu.efi" -o "${STAGE}/BixiBootMenu.efi"
curl -fL "${BASE_URL}/loader-bixi.efi" -o "${STAGE}/loader-bixi.efi"
curl -fL "${BASE_URL}/bixi-xnu-stage1.payload" -o "${STAGE}/bixi-xnu-stage1.payload"

check_sha() {
    got="$(sha256sum "$1" | awk '{print $1}')"
    if [ "${got}" != "$2" ]; then
        echo "[ERR] SHA-256 mismatch for $1: got ${got}, expect $2"
        umount "${MNT}" 2>/dev/null || true
        exit 1
    fi
    echo "  [OK] $(basename "$1") sha256=${got}"
}
check_sha "${STAGE}/BixiBootMenu.efi" "${SHA_MENU}"
check_sha "${STAGE}/loader-bixi.efi" "${SHA_LOADER}"
check_sha "${STAGE}/bixi-xnu-stage1.payload" "${SHA_PAYLOAD}"

# [3/5] Preserve existing bixi-woa loader & Microsoft boot files if present on /dev/logfs
echo "[3/5] Deploying files onto 512 MiB win_esp..."
mkdir -p "${MNT}/EFI/BOOT" "${MNT}/EFI/bixi-ios" "${MNT}/EFI/bixi-woa"

if [ -f /dev/logfs/EFI/BOOT/BOOTAA64.EFI ]; then
    cur_sha="$(sha256sum /dev/logfs/EFI/BOOT/BOOTAA64.EFI | awk '{print $1}')"
    if [ "${cur_sha}" != "${SHA_MENU}" ] && [ ! -f "${MNT}/EFI/bixi-woa/BixiWoaLoader.efi" ]; then
        cp /dev/logfs/EFI/BOOT/BOOTAA64.EFI "${MNT}/EFI/bixi-woa/BixiWoaLoader.efi"
        echo "  [OK] Preserved existing Windows loader -> win_esp/EFI/bixi-woa/BixiWoaLoader.efi"
    fi
fi
if [ -d /dev/logfs/EFI/Microsoft ] && [ ! -d "${MNT}/EFI/Microsoft" ]; then
    cp -r /dev/logfs/EFI/Microsoft "${MNT}/EFI/Microsoft"
    echo "  [OK] Copied EFI/Microsoft -> win_esp/EFI/Microsoft"
fi

cp "${STAGE}/BixiBootMenu.efi" "${MNT}/EFI/BOOT/BOOTAA64.EFI"
cp "${STAGE}/loader-bixi.efi" "${MNT}/EFI/bixi-ios/loader-bixi.efi"
cp "${STAGE}/bixi-xnu-stage1.payload" "${MNT}/EFI/bixi-ios/bixi-xnu.payload"

# [4/5] Mirror lightweight BixiBootMenu.efi (~11.5 KiB) to /dev/logfs so PABL-FB always enters menu
echo "[4/5] Installing BixiBootMenu.efi to /dev/logfs/EFI/BOOT/BOOTAA64.EFI..."
if [ -d /dev/logfs ]; then
    mkdir -p /dev/logfs/EFI/BOOT
    cp "${STAGE}/BixiBootMenu.efi" /dev/logfs/EFI/BOOT/BOOTAA64.EFI
    echo "  [OK] Mirrored BixiBootMenu.efi onto /dev/logfs"
fi

# [5/5] Summary & clean unmount
echo "[5/5] Syncing and verifying win_esp contents..."
sync
df -h "${MNT}"
ls -lh "${MNT}/EFI/BOOT/" "${MNT}/EFI/bixi-ios/" "${MNT}/EFI/bixi-woa/" 2>/dev/null || true
umount "${MNT}"
rm -rf "${STAGE}" "${MNT}"
sync

echo ""
echo "=== DONE! Multiboot UEFI Menu + Stage 1 XNU 12377 deployed. ==="
echo "Next step: Reboot into PABL-FB (Volume Down + Power -> select UEFI / PABL) -> pick [1] iOS 26.6.2!"
echo "After rebooting back to Android, read the full XNU kernel log via:"
echo "  mkdir -p /data/local/tmp/m_esp && mount -t vfat -o ro /dev/block/by-name/win_esp /data/local/tmp/m_esp && cp /data/local/tmp/m_esp/EFI/bixi-ios/bixi_xnu_last.log /sdcard/Download/ && umount /data/local/tmp/m_esp"
