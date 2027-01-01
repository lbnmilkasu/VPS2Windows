# VPS2Windows

[العربية](README.md) · [Create an RDP file](https://lbnmilkasu.github.io/VPS2Windows/) · [Build checks](https://github.com/lbnmilkasu/VPS2Windows/actions)

This experimental installer replaces Linux with English Windows Server 2022 Standard Evaluation (Desktop Experience). It configures the existing network interface and starts Remote Desktop automatically with Network Level Authentication. The installer downloads official media and drivers. This repository contains no Windows image or license.

> [!CAUTION]
> **Installation erases the entire system disk, including every partition.** Test with a disposable VPS. Have a separate backup and a provider recovery method you can actually use. A failed installation can leave the server unbootable. Check that your provider permits Windows and allows your guest to control its boot order.

## Quick start

Open an interactive SSH session as root. Run this compatibility check first. It downloads project files into a temporary directory, checks the host and exits without installing packages or changing the bootloader.

```bash
curl -fsSL https://raw.githubusercontent.com/lbnmilkasu/VPS2Windows/v0.1.0/install.sh | bash -s -- --check
```

Review the [installer](main.py), [Microsoft evaluation requirements](https://www.microsoft.com/en-us/evalcenter/download-windows-server-2022) and [license terms](https://www.microsoft.com/en-us/useterms). To install, run the following command.

```bash
curl -fsSL https://raw.githubusercontent.com/lbnmilkasu/VPS2Windows/v0.1.0/install.sh | bash
```

An audited local checkout can be run with `python3 -I -B main.py --check` and then `python3 -I -B main.py`.

1. Check the network and disk details. Enter `YES` if you accept the prerequisites and have a recovery snapshot.
2. Choose a trusted client IPv4 address or CIDR for RDP. The current public SSH client address is suggested when available. A changing client IP can lock you out. Entering `any` exposes TCP 3389 to the internet.
3. Save the random **Administrator password** in your password manager. The terminal shows it only once, before the final prompt. Avoid recorded SSH sessions and shared consoles.
4. Type the exact erase phrase including the disk path. Any other input cancels. The install runs in a systemd service and continues after SSH disconnects. Follow progress with `journalctl -fu vps2windows.service` until reboot. Do not power-cycle the VPS during transfer.

After Windows starts, open the [RDP file generator](https://lbnmilkasu.github.io/VPS2Windows/) and download the connection file. The optional IP in the URL fragment stays in your browser. This tool works offline from [docs/index.html](docs/index.html) and never requests the password. For NAT or DHCP, check your provider's public IP and external port. Allow TCP 3389 from your trusted source in the provider firewall. Only Windows Firewall is configured automatically.

Sign in as `Administrator`. Apply Windows updates and verify Remote Desktop access after a normal restart. Microsoft limits this evaluation to 180 days and requires internet activation within 10 days. Setup requests online activation. Check `slmgr /xpr` and `C:\Windows\Temp\VPS2Windows.log`. For ongoing use obtain an appropriate license.

## Compatibility

- Ubuntu or Debian, x86-64 KVM/QEMU, systemd, Bash, Python 3.8+, tar, curl, iproute2 and GRUB 2 with one-shot boot and an unused `custom.cfg`. The provider must boot this GRUB.
- One writable VirtIO SCSI, VirtIO block or NVMe disk with 512-byte logical sectors. Direct ext4 root and GRUB files. At least 48 GiB disk, 30 GiB free on root, 64 MiB free on /boot, and 3600 MiB usable RAM. Prefer 8 GiB RAM or more.
- BIOS (disks up to 2 TiB) or experimental UEFI with Secure Boot disabled and firmware support for the EFI fallback path.
- One active VirtIO Ethernet interface and one IPv4 address. DHCP requires a working Windows lease. Static networks need IPv4 DNS and an on-link gateway. Static /31, /32 and off-link gateways are unsupported.
- No containers, bare metal, ARM, LVM, software RAID or encrypted disks. Passing preflight does not guarantee Windows will boot or the provider will route traffic.

## How the transfer works

The worker installs build tools from the distro repositories. It verifies [pinned media sizes and SHA-256 digests](lib/media.py), applies the WIM to a new sparse image and uses a network-isolated WinPE guest under QEMU TCG to install VirtIO drivers and the boot manager. Nested hardware virtualization is unnecessary.

Linux [FIEMAP](https://docs.kernel.org/filesystems/fiemap.html) locates the written source extents. The planner reserves scratch areas disjoint from both the source data and the final Windows data. That scratch space may contain other Linux files. The one-shot initramfs checks the machine, disk geometry, root UUID and all source hashes before writing. It stages, verifies, copies and reads back the image, then zeroes the gaps. Large disks may take a long time. If the transfer fails after writes begin, use provider recovery.

If a preparation failure leaves Linux running, inspect the journal. Treat your root-only staging directory under `/root/vps2windows-*` as sensitive because the Windows answer file contains a reversibly encoded password. Never publish that directory. Confirm no worker or pending GRUB entry uses it before cleanup.

## Tests

Run `python3 -m unittest discover -s tests -v` on Linux with GCC, libssl-dev, fdisk and Bash, plus `node tests/test_generator.js`. Tests use synthetic fixtures and regular files. CI also boots the transfer environment in an isolated QEMU guest. The manual offline image workflow builds and checks a disposable image and keeps no Windows artifacts. These checks do not verify networking or interactive desktop login on a new provider.
