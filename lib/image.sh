#!/usr/bin/env bash
# Build and inspect a new, isolated disk image. The caller verifies both ISOs.
set -euo pipefail
umask 077
export LC_ALL=C.UTF-8
LIB_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)

fail() { printf 'Image preparation failed: %s\n' "$*" >&2; exit 1; }

plan_layout() {
    [[ $DISK_BYTES =~ ^[1-9][0-9]{0,17}$ ]] || fail 'Invalid disk size'
    (( DISK_BYTES >= 48 * 1024**3 && DISK_BYTES % 512 == 0 )) || fail 'Need at least 48 GiB with 512-byte sectors'
    [[ $RAM_MIB =~ ^[1-9][0-9]{0,8}$ ]] && (( RAM_MIB >= 3600 )) || fail 'Need 3600 MiB of RAM'
    GUEST_MIB=2048
    if (( RAM_MIB >= 5120 )); then GUEST_MIB=3072; fi
    SYS_START=2048
    SYS_SECTORS=$((550 * 2048))
    AFTER_SYS=$((SYS_START + SYS_SECTORS))
    case "$FIRMWARE" in
        bios)
            (( DISK_BYTES <= 2 * 1024**4 )) || fail 'BIOS/MBR disks cannot exceed 2 TiB'
            OS_PART=2
            OS_START=$AFTER_SYS
            OS_SECTORS=$((DISK_BYTES / 512 - OS_START))
            ;;
        uefi)
            OS_PART=3
            MSR_SECTORS=$((16 * 2048))
            OS_START=$((AFTER_SYS + MSR_SECTORS))
            # Leave the backup GPT array and header at the end of the disk.
            OS_SECTORS=$((DISK_BYTES / 512 - 33 - OS_START))
            ;;
        *) fail 'Unknown firmware type' ;;
    esac
}

partition_table() {
    if [[ $FIRMWARE == bios ]]; then
        cat <<EOF
label: dos
unit: sectors

start=$SYS_START, size=$SYS_SECTORS, type=7, bootable
start=$OS_START, size=$OS_SECTORS, type=7
EOF
    else
        cat <<EOF
label: gpt
unit: sectors

start=$SYS_START, size=$SYS_SECTORS, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B
start=$AFTER_SYS, size=$MSR_SECTORS, type=E3C9E316-0B5C-4DB8-817D-F92DF00215AE
start=$OS_START, size=$OS_SECTORS, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7
EOF
    fi
}

render_launcher() {
    sed -e "s/@OS_PART@/$OS_PART/g" -e "s/@FIRMWARE@/${FIRMWARE^^}/g" \
        -e 's/\r*$//; s/$/\r/' "$LIB_DIR/prepare.cmd" > startnet.cmd
    printf '%s\r\n' '[LaunchApps]' '%SYSTEMROOT%\System32\cmd.exe, /c X:\Windows\System32\startnet.cmd' > winpeshl.ini
}

check_media() {
    wiminfo dvd/sources/install.wim 2 > install.info
    grep -Eq '^Name:[[:space:]]+Windows Server 2022 SERVERSTANDARD[[:space:]]*$' install.info \
        && grep -Eq '^Edition ID:[[:space:]]+ServerStandardEval[[:space:]]*$' install.info \
        && grep -Eq '^(Display Name:.*Standard Evaluation \(Desktop Experience\)|Installation Type:[[:space:]]+Server)[[:space:]]*$' install.info \
        && grep -Eq '^Architecture:[[:space:]]+x86_64' install.info \
        && grep -Eq '^Default Language:[[:space:]]+en-US' install.info \
        || fail 'Unexpected install.wim. Expected English Server 2022 Standard Evaluation (Desktop Experience) at index 2'
    wiminfo dvd/sources/boot.wim 2 > boot.info
    grep -Eq '^Name:[[:space:]]+Microsoft Windows Setup \(amd64\)' boot.info \
        || fail 'Expected amd64 Windows Setup at boot.wim index 2'
}

build_pe() {
    local d src name ext
    mkdir -p pe/sources Drivers
    for d in NetKVM vioscsi viostor vioserial Balloon; do
        src="virtio/$d/2k22/amd64"
        name=${d,,}
        if [[ $d == vioserial ]]; then name=vioser; fi
        for ext in inf cat sys; do
            [[ -s "$src/$name.$ext" ]] || fail "Missing driver file $src/$name.$ext"
        done
        mkdir "Drivers/$d"
        find "$src" -maxdepth 1 -type f ! -iname '*.pdb' ! -iname '*.md' -exec cp -- {} "Drivers/$d/" \;
    done
    cp -r dvd/boot dvd/bootmgr pe/
    chmod u+w pe/boot
    # Avoid a "Press any key" prompt when booting unattended.
    if [[ -e pe/boot/bootfix.bin ]]; then mv pe/boot/bootfix.bin bootfix.bin; fi
    render_launcher
    # Index 2 uses X:\Windows. Exporting it alone makes it image 1 on our CD.
    wimexport dvd/sources/boot.wim 2 pe/sources/boot.wim --boot
    wimupdate pe/sources/boot.wim 1 <<'EOF'
add startnet.cmd /Windows/System32/startnet.cmd
add winpeshl.ini /Windows/System32/winpeshl.ini
add Drivers /Drivers
EOF
    genisoimage -quiet -o WinPE.iso -udf -J -joliet-long -iso-level 3 \
        -b boot/etfsboot.com -no-emul-boot -boot-load-size 8 -V WINPE pe
}

check_partition() {
    local p="$LOOP"p"$1" sys
    sys="/sys/class/block/${p##*/}"
    [[ -b $p && ! -L $p && -f $sys/partition ]] \
        && [[ $(cat "$sys/partition") == "$1" && $(cat "$sys/start") == "$2" ]] \
        && [[ $(cat "$sys/size") == "$3" ]] \
        && [[ $(readlink -f "$sys/..") == "$(readlink -f "/sys/class/block/${LOOP##*/}")" ]] \
        || fail "Unexpected loop partition $p"
    if findmnt -rn -S "$p" >/dev/null; then fail "Loop partition already mounted: $p"; fi
}

attach_image() {
    local candidate
    local -a options=(--find --show --partscan)
    if [[ $1 == inspect ]]; then options+=(--read-only); fi
    candidate=$(losetup "${options[@]}" "$RAW")
    [[ $candidate =~ ^/dev/loop[0-9]+$ && -b $candidate ]] \
        && [[ $(losetup -ln -O BACK-FILE "$candidate") == "$RAW" ]] \
        || fail 'Could not establish a private loop device for the new image'
    LOOP=$candidate
    udevadm settle --timeout=30
    check_partition 1 "$SYS_START" "$SYS_SECTORS"
    check_partition "$OS_PART" "$OS_START" "$OS_SECTORS"
    SYSTEM_VOL="${LOOP}p1"
    WINDOWS_VOL="${LOOP}p$OS_PART"
}

detach_image() {
    [[ $(losetup -ln -O BACK-FILE "$LOOP") == "$RAW" ]] || return 1
    losetup -d "$LOOP" || return 1
    LOOP=
    udevadm settle --timeout=30
}

cleanup() {
    local status=$? dir
    trap - EXIT
    set +e
    for dir in os system dvd virtio; do
        if mountpoint -q "$dir"; then umount "$dir" || status=1; fi
    done
    if [[ -n $LOOP ]]; then detach_image || status=1; fi
    exit "$status"
}

create_image() {
    [[ ! -e $RAW && ! -L $RAW ]] || fail 'An image already exists'
    (set -C; : > "$RAW")
    [[ -f $RAW && ! -L $RAW ]] || fail 'Expected a regular image file'
    truncate -s "$DISK_BYTES" "$RAW"
    partition_table > partitions.sfdisk
    sfdisk "$RAW" < partitions.sfdisk
    attach_image build
    if [[ $FIRMWARE == bios ]]; then
        mkntfs -f -L System -p "$SYS_START" -H 255 -S 63 "$SYSTEM_VOL"
    else
        mkfs.fat -F 32 -h "$SYS_START" -n SYSTEM "$SYSTEM_VOL"
    fi
    mkntfs -f -L Windows -p "$OS_START" -H 255 -S 63 "$WINDOWS_VOL"
    wimapply dvd/sources/install.wim 2 "$WINDOWS_VOL" --check
    sync "$RAW"
    detach_image
}

run_pe() {
    # The temporary guest always boots the BIOS CD. BCDBoot targets either
    # BIOS or UEFI on its only writable device, a regular image file.
    [[ -f $RAW && ! -L $RAW && $(stat -c %s "$RAW") == "$DISK_BYTES" ]] || fail 'Image changed'
    [[ -z $(losetup -j "$RAW") ]] || fail 'Image still attached'
    if [[ -f "$WORK/ci-ocr" ]]; then touch ci-ocr; fi
    python3 -u "$LIB_DIR/winpe.py" qemu-system-x86_64 -accel tcg,thread=single -machine pc \
        -cpu Nehalem -smp 1 -m "$GUEST_MIB" -no-reboot -display none -nic none \
        -monitor none -serial file:serial.log -device virtio-scsi-pci,id=scsi0,disable-modern=on \
        -drive file=../windows.raw,format=raw,if=none,id=win,cache=writeback \
        -device scsi-hd,bus=scsi0.0,drive=win -cdrom WinPE.iso -boot order=d \
        || fail 'Offline Windows PE timed out or exited abnormally'
}

verify_image() {
    local name loader
    attach_image inspect
    mount -t ntfs-3g -o ro,nosuid,nodev,noexec "$WINDOWS_VOL" os
    if [[ -d os/VPS2Windows ]]; then cp -r os/VPS2Windows logs; fi
    [[ -f logs/ready.txt && $(tr -d '\r\n' < logs/ready.txt) == "VPS2WINDOWS-2022-${FIRMWARE^^}" ]] \
        || fail "Missing WinPE completion marker. Inspect $PWD/logs if available"
    for name in netkvm vioscsi viostor vioser balloon; do
        grep -Fiq "$name.inf" logs/drivercheck.txt || fail "DISM did not report $name.inf"
    done
    [[ -s os/Windows/System32/drivers/vioscsi.sys && -s os/Windows/System32/drivers/viostor.sys ]] \
        || fail 'Boot-critical VirtIO drivers are missing'
    if [[ $FIRMWARE == bios ]]; then
        mount -t ntfs-3g -o ro,nosuid,nodev,noexec "$SYSTEM_VOL" system
        [[ -s system/bootmgr && -s system/Boot/BCD ]] || fail 'Missing BIOS boot files'
        loader=winload.exe
    else
        mount -t vfat -o ro,nosuid,nodev,noexec "$SYSTEM_VOL" system
        [[ -s system/EFI/Microsoft/Boot/BCD && -s system/EFI/Microsoft/Boot/bootmgfw.efi \
            && -s system/EFI/Boot/bootx64.efi ]] || fail 'Missing EFI boot files'
        loader=winload.efi
    fi
    [[ -s os/Windows/System32/$loader && -s os/Windows/explorer.exe ]] \
        && grep -Fiq "\\Windows\\system32\\$loader" logs/bcdcheck.txt \
        || fail 'The Windows loader or desktop is missing'
    umount system
    umount os
    detach_image
}

main() {
    (( EUID == 0 )) || fail 'Run as root'
    plan_layout
    [[ $WORK == /* && $WORK != / && $(realpath -e "$WORK") == "$WORK" && -d $WORK ]] \
        && [[ $(stat -c %u "$WORK") == 0 ]] && (( (8#$(stat -c %a "$WORK") & 022) == 0 )) \
        || fail 'Choose a private absolute work directory owned by root'
    cd "$WORK"
    for iso in server.iso driver.iso; do
        [[ -s $iso && -f $iso && ! -L $iso ]] || fail "Expected verified $iso"
    done
    RAW=$WORK/windows.raw
    LOOP=
    mkdir image-build
    cd image-build
    mkdir dvd virtio os system
    trap cleanup EXIT
    trap 'exit 130' INT TERM HUP
    mount -o ro,loop,nosuid,nodev,noexec ../server.iso dvd
    mount -o ro,loop,nosuid,nodev,noexec ../driver.iso virtio
    check_media
    printf 'Building Windows PE and collecting VirtIO drivers (%s/build-pe.log)...\n' "$PWD"
    build_pe > build-pe.log 2>&1
    printf 'Applying Windows Server 2022 to a new %s disk image (%s/apply.log)...\n' "$FIRMWARE" "$PWD"
    create_image > apply.log 2>&1
    umount dvd
    umount virtio
    printf 'Running offline Windows PE. This may take several minutes...\n'
    run_pe
    verify_image
    printf 'Windows image, drivers and %s boot files verified.\n' "$FIRMWARE"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then main; fi
