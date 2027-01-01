"""Synthetic fixtures only. Never read real block devices, mounts or network state."""

import json
import posixpath
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from lib import preflight as pf


ROOT_UUID = 'd8c844d3-d44a-48c4-9b8d-7caf3e77ae1a'
BOOT_UUID = '9c63e225-0d19-44be-91a9-700a7149678a'
PART_UUID = '69a03ea6-d6ba-4c1d-a8a4-ed9eed3544f9'
MACHINE_UUID = '50e48721-05c1-43af-8aa3-d9dc374fc677'
KERNEL = '6.8.0-50-generic'
GRUB = '''
  load_env
  set default="${next_entry}"
  save_env next_entry
  source $prefix/custom.cfg
'''


def part(name, major_minor, uuid, partuuid, fs='ext4'):
    return {'name': name, 'type': 'part', 'maj:min': major_minor, 'uuid': uuid,
            'partuuid': partuuid, 'fstype': fs, 'ro': False}


def mount(target, major_minor, fs='ext4'):
    return {'target': target, 'maj:min': major_minor, 'fstype': fs, 'fsroot': '/',
            'options': 'rw,relatime'}


class HostTests(unittest.TestCase):
    def setUp(self):
        self.files = {'/etc/os-release': 'ID=ubuntu\n',
                      '/sys/class/dmi/id/product_uuid': MACHINE_UUID,
                      '/proc/meminfo': 'MemTotal:  4128768 kB\n',
                      '/boot/grub/grub.cfg': GRUB,
                      '/etc/resolv.conf': 'nameserver 127.0.0.53\nnameserver ::1\n',
                      '/run/systemd/resolve/resolv.conf': 'nameserver 192.0.2.53\nnameserver 192.0.2.53\n'}
        self.vm, self.driver, self.env = 'kvm', 'virtio_net', ''
        self.root = part('vda1', '252:1', ROOT_UUID, PART_UUID)
        self.disk = {'name': 'vda', 'type': 'disk', 'pttype': 'gpt', 'log-sec': 512,
                     'ro': False, 'rm': False, 'size': 64 * pf.GIB, 'children': [self.root]}
        self.disks = [self.disk, {'type': 'rom'}, {'type': 'loop'}]
        self.mounts = {key: mount('/', '252:1') for key in
                       ('/', '/root', '/boot/grub', '/boot/vmlinuz-' + KERNEL)}
        self.space = {'/root': 32 * pf.GIB, '/boot': 128 * pf.MIB}
        self.addr = {'family': 'inet', 'local': '192.0.2.17', 'prefixlen': 24, 'scope': 'global'}
        self.nic = {'ifname': 'ens3', 'flags': ['UP'], 'link_type': 'ether',
                    'address': '02:11:22:33:44:AB', 'addr_info': [self.addr]}
        self.links = [{'ifname': 'lo', 'flags': ['UP']}, self.nic]
        self.routes = [{'dev': 'ens3', 'gateway': '192.0.2.1', 'protocol': 'static'}]
        self.routes6 = []
        self.os = self.replace('os')
        self.host = SimpleNamespace(sysname='Linux', machine='x86_64', release=KERNEL)
        self.os.uname.return_value = self.host
        self.os.geteuid.return_value = 0
        self.os.path.realpath.side_effect = lambda p: '/drivers/' + self.driver if p.endswith('/driver') else p
        self.os.path.basename.side_effect = posixpath.basename
        self.path = self.replace('Path').return_value
        self.path.is_dir.return_value = False
        self.path.is_file.return_value = True
        self.path.read_bytes.return_value = b'\x07\0\0\0\0'
        self.replace('_run').side_effect = self.run_fake
        self.replace('_read').side_effect = self.read_fake
        self.replace('_free').side_effect = self.space.__getitem__
        self.controller = self.replace('_controller')
        self.controller.return_value = True

    def replace(self, name):
        item = patch.object(pf, name)
        self.addCleanup(item.stop)
        return item.start()

    def read_fake(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def run_fake(self, *args):
        if args[0] == 'systemd-detect-virt':
            return self.vm
        if args[0] == 'lsblk':
            return json.dumps({'blockdevices': self.disks})
        if args[0] == 'findmnt':
            return json.dumps({'filesystems': [self.mounts[args[args.index('--target') + 1]]]})
        if args[0] == 'grub-editenv':
            return self.env
        if args[0] == 'ip':
            return json.dumps(self.links if 'address' in args else self.routes6 if '-6' in args else self.routes)
        self.fail('Unexpected external command: ' + repr(args))

    def rejected(self, pattern):
        with self.assertRaisesRegex((ValueError, RuntimeError), pattern):
            pf.inspect_host()

    def test_unknown_controller(self):
        self.controller.return_value = False
        self.rejected('VirtIO SCSI')

    def test_static_root_boot(self):
        self.assertEqual(pf.inspect_host(), {
            'disk': '/dev/vda', 'root': '/dev/vda1', 'root_uuid': ROOT_UUID, 'partuuid': PART_UUID,
            'disk_bytes': 64 * pf.GIB, 'sector_size': 512, 'ram_mib': 4032, 'firmware': 'bios',
            'kernel': KERNEL, 'machine_uuid': MACHINE_UUID, 'boot_uuid': ROOT_UUID, 'boot_prefix': '/boot',
            'network': {'mac': '02:11:22:33:44:ab', 'mode': 'static', 'address': '192.0.2.17/24',
                        'gateway': '192.0.2.1', 'dns': ['192.0.2.53']}})

    def test_separate_boot_uefi_nvme(self):
        self.vm = 'qemu'
        self.files['/etc/os-release'] = 'ID="debian"\n'
        self.path.is_dir.return_value = True
        self.disk['name'] = 'nvme0n1'
        self.root['name'] = 'nvme0n1p1'
        self.disk['children'].extend([part('nvme0n1p2', '252:2', BOOT_UUID, 'boot'),
                                      part('nvme0n1p3', '252:3', 'D556-47B4', 'esp', 'vfat')])
        for path in ('/boot/grub', '/boot/vmlinuz-' + KERNEL):
            self.mounts[path] = mount('/boot', '252:2')
        self.mounts['/boot/efi'] = mount('/boot/efi', '252:3', 'vfat')
        result = pf.inspect_host()
        self.assertEqual((result['root'], result['boot_prefix'], result['boot_uuid'], result['firmware']),
                         ('/dev/nvme0n1p1', '', BOOT_UUID, 'uefi'))

    def test_mbr_dhcp_no_resolvers(self):
        self.disk.update(name='sda', pttype='dos')
        self.root.update(name='sda1', partuuid='abcdefab-01')
        self.addr['dynamic'] = True
        self.addr['prefixlen'] = 32
        del self.files['/run/systemd/resolve/resolv.conf']
        net = pf.inspect_host()['network']
        self.assertEqual(net['mode'], 'dhcp')
        self.assertEqual(net['dns'], [])

    def test_static_dual_stack(self):
        self.nic['addr_info'].append({'scope': 'global', 'family': 'inet6', 'local': '2001:db8::2', 'prefixlen': 64})
        self.routes6.append({'dev': 'ens3', 'gateway': 'fe80::1'})
        net = pf.inspect_host()['network']
        self.assertEqual(net['ipv6'], '2001:db8::2/64')
        self.assertEqual(net['gateway6'], 'fe80::1')

    def test_separate_boot_bios_config_directory(self):
        self.disk.update(name='sda')
        self.root.update(name='sda1')
        self.disk['children'].append(part('sda13', '8:13', BOOT_UUID, 'boot'))
        self.files['/boot/grub/grub.cfg'] = GRUB.replace('$prefix', '${config_directory}')
        for path in ('/boot/grub', '/boot/vmlinuz-' + KERNEL):
            self.mounts[path] = mount('/boot', '8:13')
        self.disks.append({'name': 'loop1', 'type': 'loop', 'children': [
            {'name': 'loop1p1', 'type': 'part'}, {'name': 'loop1p2', 'type': 'part'}]})
        data = pf.inspect_host()
        self.assertEqual((data['disk'], data['root'], data['boot_prefix'], data['boot_uuid']),
                         ('/dev/sda', '/dev/sda1', '', BOOT_UUID))

    def test_revalidation_only_skips_free_space(self):
        self.space.update({'/root': 0, '/boot': 0})
        self.assertEqual(pf.inspect_host(check_space=False)['boot_uuid'], ROOT_UUID)
        self.disk['size'] = 16 * pf.GIB
        with self.assertRaisesRegex(ValueError, '48 GiB'):
            pf.inspect_host(check_space=False)

    def test_static_dns_and_point_to_point(self):
        del self.files['/run/systemd/resolve/resolv.conf']
        self.rejected('DNS resolver')
        self.addr['prefixlen'] = 31
        self.routes[0]['gateway'] = '192.0.2.16'
        self.rejected('on-subnet')

    def test_host_restrictions(self):
        for vm in ('none', 'lxc', 'docker', 'openvz'):
            self.vm = vm
            self.rejected('KVM')
        self.vm = 'kvm'
        self.host.machine = 'aarch64'
        self.rejected('x86_64')
        self.host.machine = 'x86_64'
        self.files['/sys/class/dmi/id/product_uuid'] = 'missing'
        self.rejected('DMI')

    def test_secure_boot_and_unknown(self):
        self.path.is_dir.return_value = True
        for value in (b'', b'\x07\0\0\0\1'):
            self.path.read_bytes.return_value = value
            self.rejected('Secure Boot')
        self.path.read_bytes.side_effect = FileNotFoundError('efi variable')
        self.rejected('efi variable')

    def test_storage_rejections(self):
        self.disks.append({'type': 'disk'})
        self.rejected('exactly one disk')
        self.disks.pop()
        self.disk['log-sec'] = 4096
        self.rejected('512-byte')
        self.disk['log-sec'] = 512
        self.root['children'] = [{'type': 'lvm'}]
        self.rejected('LVM')
        del self.root['children']
        self.root['fstype'] = 'xfs'
        self.rejected('ext4')
        self.disk['children'] = []
        self.rejected('plain')

    def test_space_and_ram(self):
        self.files['/proc/meminfo'] = 'MemTotal: 3000000 kB'
        self.rejected('3600')
        self.files['/proc/meminfo'] = 'MemTotal: 3686400 kB'
        self.disk['size'] = 47 * pf.GIB
        self.rejected('48 GiB')
        self.disk['size'] = 48 * pf.GIB
        self.space['/root'] = 29 * pf.GIB
        self.rejected('30 GiB')
        self.space['/root'] = 30 * pf.GIB
        self.space['/boot'] = 32 * pf.MIB
        self.rejected('64 MiB')

    def test_grub_must_have_one_shot_and_extension(self):
        cfg = '/boot/grub/grub.cfg'
        self.files[cfg] = GRUB.replace('source', '# source')
        self.rejected('custom.cfg')
        self.files[cfg] = GRUB.replace('load_env', '# load_env')
        self.rejected('one-shot')
        self.files[cfg] = GRUB
        self.env = 'next_entry=recovery'
        self.rejected('pending')

    def test_nic_and_route_rejections(self):
        self.links.append({'ifname': 'tun0', 'flags': ['UP']})
        self.rejected('one active')
        self.links.pop()
        self.driver = 'veth'
        self.rejected('VirtIO')
        self.driver = 'virtio_net'
        self.routes.append({'dev': 'eth1'})
        self.rejected('default route')
        self.routes.pop()
        self.routes[0]['gateway'] = '198.51.100.1'
        self.rejected('on-subnet')
        self.addr['prefixlen'] = 32
        self.rejected('on-subnet')


if __name__ == '__main__':
    unittest.main()
