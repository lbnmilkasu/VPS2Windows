"""Read-only checks for a direct, single-disk Linux VPS installation."""

import ipaddress
import json
import os
import re
import subprocess
from pathlib import Path


MIB = 1024 ** 2
GIB = 1024 ** 3
SECURE_BOOT = '/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c'
UUID = r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}'
GRUB = '/boot/grub'


def _require(condition, message):
    # Keep checks active even if the caller runs python -O.
    if not condition:
        raise ValueError(message)


def _run(*args):
    result = subprocess.run(
        args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env=dict(os.environ, LC_ALL='C'), timeout=15, check=False,
    )
    if result.returncode:
        raise RuntimeError('{} failed: {}'.format(' '.join(args), result.stderr.strip() or result.stdout.strip()))
    return result.stdout.strip()


def _read(path):
    return Path(path).read_text(encoding='utf-8', errors='replace')


def _free(path):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def _uuid(value, label):
    value = (value or '').strip().lower()
    _require(re.fullmatch(UUID, value) and len(set(value.replace('-', ''))) > 1,
             'Missing or invalid ' + label)
    return value


def _platform():
    host = os.uname()
    _require(host.sysname == 'Linux' and host.machine == 'x86_64', 'Requires x86_64 Linux')
    _require(os.geteuid() == 0, 'Run as root')
    _require(re.fullmatch(r'[0-9][A-Za-z0-9._+-]*', host.release), 'Unsupported kernel name')
    _require(re.search(r'''(?m)^ID=["']?(debian|ubuntu)["']?\s*$''', _read('/etc/os-release')),
             'Requires Debian or Ubuntu')
    # Without --vm the innermost container wins, even when its host uses KVM.
    _require(_run('systemd-detect-virt') in ('kvm', 'qemu'),
             'Requires a KVM or QEMU VM, containers and bare metal are unsupported')
    machine = _uuid(_read('/sys/class/dmi/id/product_uuid'), 'DMI product UUID')
    mem = re.search(r'(?m)^MemTotal:\s+(\d+)\s+kB$', _read('/proc/meminfo'))
    _require(mem, 'Cannot determine usable RAM')
    ram = int(mem.group(1)) // 1024
    _require(ram >= 3600, 'Requires at least 3600 MiB usable RAM')
    firmware = 'bios'
    if Path('/sys/firmware/efi').is_dir():
        firmware = 'uefi'
        # efivarfs prepends four attribute bytes. Missing or unreadable is unknown.
        value = Path(SECURE_BOOT).read_bytes()
        _require(len(value) == 5 and value[4] == 0, 'Secure Boot must be disabled')
    return dict(kernel=host.release, ram_mib=ram, machine_uuid=machine, firmware=firmware)


def _mount(path):
    fields = 'TARGET,FSTYPE,OPTIONS,FSROOT,MAJ:MIN'
    records = json.loads(_run('findmnt', '--json', '--target', path, '--output', fields))['filesystems']
    _require(len(records) == 1, 'Ambiguous mount at ' + path)
    m = records[0]
    _require(m['fsroot'] == '/' and 'rw' in m['options'].split(','),
             'Requires a writable non-bind mount at ' + path)
    return m


def _controller(name):
    path = Path('/sys/class/block', name).resolve(strict=True)
    expected = {'s': 'virtio_scsi', 'v': 'virtio_blk', 'n': 'nvme'}[name[0]]
    return any((p / 'driver').is_symlink() and (p / 'driver').resolve().name == expected
               for p in path.parents)


def _storage(firmware, kernel, check_space=True):
    fields = 'NAME,TYPE,MAJ:MIN,SIZE,LOG-SEC,RO,RM,FSTYPE,UUID,PARTUUID,PTTYPE'
    devices = json.loads(_run('lsblk', '--json', '--bytes', '--output', fields))['blockdevices']
    disks = [d for d in devices if d['type'] == 'disk']
    _require(len(disks) == 1, 'Requires exactly one disk')
    disk = disks[0]
    name = disk['name']
    _require(re.fullmatch(r'(?:[sv]d[a-z]+|nvme\d+n\d+)', name), 'Unsupported disk type')
    _require(_controller(name), 'Requires VirtIO SCSI, VirtIO block or NVMe storage')
    _require(disk['pttype'] in ('gpt', 'dos'), 'Unsupported partition table')
    size = int(disk['size'])
    _require(int(disk['log-sec']) == 512 and size % 512 == 0, 'Requires 512-byte logical sectors')
    _require(size >= 48 * GIB, 'Requires at least 48 GiB disk space')
    _require(firmware != 'bios' or size <= 2 ** 41, 'BIOS target is limited to 2 TiB')
    _require(not int(disk['ro']) and not int(disk['rm']), 'Disk is read-only or removable')
    parts = {}
    for p in disk.get('children', []):
        _require(p['type'] == 'part' and not p.get('children'),
                 'Requires plain partitions without LVM, RAID or encrypted volumes')
        _require(not int(p['ro']), 'Read-only partition detected')
        _require(re.fullmatch(name + ('p' if name.startswith('nvme') else '') + r'[1-9]\d*', p['name']),
                 'Unexpected partition name')
        parts[p['maj:min']] = p

    def partition(mount, label, fs='ext4'):
        part = parts.get(mount['maj:min'])
        _require(part and mount['fstype'] == fs and part['fstype'] == fs,
                 '{} must be a plain {} partition on the target disk'.format(label, fs))
        return part

    root_mount = _mount('/')
    root = partition(root_mount, 'Root')
    _require(root_mount['target'] == '/' and _mount('/root')['target'] == '/'
             and os.path.realpath('/root') == '/root', '/root must be on the root filesystem')
    if check_space:
        _require(_free('/root') >= 30 * GIB, 'Requires at least 30 GiB free in /root')
    boot_mount = _mount(GRUB)
    boot = partition(boot_mount, 'GRUB')
    _require(boot_mount['target'] in ('/', '/boot'), 'Unsupported GRUB mount')
    if check_space:
        _require(_free('/boot') >= 64 * MIB, 'Requires at least 64 MiB free in /boot')
    vmlinuz = '/boot/vmlinuz-' + kernel
    _require(Path(vmlinuz).is_file() and _mount(vmlinuz)['maj:min'] == boot_mount['maj:min'],
             'Running kernel is missing from the GRUB filesystem')
    if firmware == 'uefi':
        efi = _mount('/boot/efi')
        _require(efi['target'] == '/boot/efi', 'Missing EFI system partition')
        partition(efi, 'EFI', 'vfat')

    root_uuid = _uuid(root['uuid'], 'root filesystem UUID')
    boot_uuid = _uuid(boot['uuid'], 'boot filesystem UUID')
    partuuid = (root['partuuid'] or '').lower()
    pattern = UUID if disk['pttype'] == 'gpt' else r'[0-9a-f]{8}-[0-9a-f]{2}'
    _require(re.fullmatch(pattern, partuuid), 'Invalid root PARTUUID')
    _require(sum(p['partuuid'] == root['partuuid'] for p in parts.values()) == 1,
             'Duplicate root PARTUUID')
    for uuid in (root_uuid, boot_uuid):
        _require(sum((p['uuid'] or '').lower() == uuid for p in parts.values()) == 1,
                 'Duplicate filesystem UUID')
    return dict(disk='/dev/' + name, root='/dev/' + root['name'],
                root_uuid=root_uuid, partuuid=partuuid, disk_bytes=size,
                sector_size=512, boot_uuid=boot_uuid,
                boot_prefix='' if boot_mount['target'] == '/boot' else '/boot')


def _grub():
    config = _read(GRUB + '/grub.cfg')
    _require(re.search(r'''(?m)^\s*source\s+["']?\$(?:\{(?:config_directory|prefix)\}|prefix)/custom\.cfg["']?\s*$''', config),
             'GRUB must source custom.cfg')
    _require(re.search(r'(?m)^\s*load_env\b', config)
             and re.search(r'(?m)^\s*set\s+default=["\x27]?\$\{?next_entry\b', config)
             and re.search(r'(?m)^\s*save_env\b[^\n]*\bnext_entry\b', config),
             'GRUB one-shot boot is unavailable')
    env = _run('grub-editenv', GRUB + '/grubenv', 'list')
    _require(not re.search(r'(?m)^(?:next_entry|initrdfail)=.+$', env),
             'GRUB already has a pending boot or recovery request')


def _resolvers():
    servers = []
    for path in ('/run/systemd/resolve/resolv.conf', '/etc/resolv.conf'):
        try:
            content = _read(path)
        except FileNotFoundError:
            continue
        for raw in re.findall(r'(?m)^[ \t]*nameserver[ \t]+(\S+)', content):
            try:
                ip = ipaddress.IPv4Address(raw)
            except ValueError:
                continue
            if not (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_reserved) and raw not in servers:
                servers.append(raw)
    return servers[:3]


def _dynamic(addr):
    return bool(addr.get('dynamic') or 'dynamic' in addr.get('flags', []))


def _network():
    links = json.loads(_run('ip', '-j', 'address', 'show'))
    active = [link for link in links if link['ifname'] != 'lo' and 'UP' in link.get('flags', [])]
    _require(len(active) == 1, 'Requires one active network interface')
    nic = active[0]
    dev = nic['ifname']
    _require(re.fullmatch(r'[A-Za-z0-9_-]+', dev) and nic['link_type'] == 'ether' and not nic.get('master'),
             'Unsupported tunnel, bridge or VLAN')
    driver = os.path.basename(os.path.realpath('/sys/class/net/' + dev + '/device/driver'))
    _require(driver == 'virtio_net', 'Requires a VirtIO network adapter')
    mac = nic['address'].lower()
    _require(re.fullmatch(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}', mac)
             and mac != '00:00:00:00:00:00' and not int(mac[:2], 16) & 1, 'Invalid Ethernet MAC')
    routes = json.loads(_run('ip', '-j', '-4', 'route', 'show', 'default'))
    _require(len(routes) == 1 and routes[0].get('dev') == dev and routes[0].get('gateway')
             and not routes[0].get('nexthops'), 'Requires one IPv4 default route via a gateway')
    route = routes[0]
    global_ips = [a for a in nic['addr_info'] if a.get('scope') == 'global']
    addresses = [a for a in global_ips if a['family'] == 'inet']
    _require(len(addresses) == 1, 'Requires one global-scope IPv4 address')
    addr = addresses[0]
    iface = ipaddress.IPv4Interface((addr['local'], int(addr['prefixlen'])))
    gateway = ipaddress.IPv4Address(route['gateway'])
    for ip in (iface.ip, gateway):
        _require(not (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_reserved or ip.is_link_local),
                 'Invalid interface address or gateway')
    _require(gateway != iface.ip and 0 < iface.network.prefixlen <= 32,
             'Invalid IPv4 prefix or gateway')
    mode = 'dhcp' if route.get('protocol') == 'dhcp' or _dynamic(addr) else 'static'
    dns = _resolvers()
    if mode == 'static':
        subnet = iface.network
        _require(gateway in subnet and subnet.prefixlen <= 30
                 and not {gateway, iface.ip}.intersection((subnet.network_address, subnet.broadcast_address)),
                 'Static IPv4 requires an on-subnet gateway and a /1 through /30 prefix')
        _require(dns, 'Static IPv4 requires a usable IPv4 DNS resolver')
    network = dict(mac=mac, mode=mode, address=str(iface), gateway=str(gateway), dns=dns)
    v6 = [a for a in global_ips if a['family'] == 'inet6' and not _dynamic(a) and not a.get('temporary')]
    if len(v6) == 1:
        routes6 = json.loads(_run('ip', '-j', '-6', 'route', 'show', 'default'))
        if len(routes6) == 1 and routes6[0].get('dev') == dev and routes6[0].get('gateway'):
            ip6 = ipaddress.IPv6Interface((v6[0]['local'], int(v6[0]['prefixlen'])))
            gw6 = ipaddress.IPv6Address(routes6[0]['gateway'])
            if (gw6.is_link_local or gw6 in ip6.network) and not (gw6.is_unspecified or gw6.is_multicast):
                network.update(ipv6=str(ip6), gateway6=str(gw6))
    return network


def inspect_host(check_space=True):
    """Return normalized installation parameters or fail before making any modifications."""
    try:
        info = _platform()
        info.update(_storage(info['firmware'], info['kernel'], check_space=check_space))
        _grub()
        info['network'] = _network()
        return info
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError('Unable to verify VPS configuration: {}'.format(exc)) from exc
