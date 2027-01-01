"""Build first-boot files for an offline English Windows Server 2022 image."""

import base64
import ipaddress
import os
import re
from pathlib import Path
from xml.etree import ElementTree


HERE = Path(__file__).resolve().parent
HOST = re.compile(r"(?![0-9]+$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,13}[A-Za-z0-9])?")
MAC = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}")


def _ipv4(value, *, resolver=False):
    """Parse addresses without accepting alternate, octal or abbreviated forms."""
    addr = ipaddress.IPv4Address(value)
    if (str(addr) != value or addr.is_multicast or addr.is_unspecified
            or addr.is_loopback or addr.is_reserved or (addr.is_link_local and not resolver)):
        raise ValueError("Expected a unicast IPv4 address")
    return addr


def _scope(value):
    if value == "any":
        return value
    if "/" not in value:
        return str(_ipv4(value))
    network = ipaddress.IPv4Network(value, strict=True)
    if network.prefixlen == 32:
        return str(_ipv4(str(network.network_address)))
    if not network.prefixlen or network.is_loopback or network.is_multicast:
        raise ValueError("Enter a trusted IPv4 address or CIDR, or press Enter for any network")
    return str(network)


def _network(config):
    """Only canonical address literals reach the batch file."""
    dns = config["dns"]
    if not isinstance(dns, list):
        raise ValueError("Expected a list of DNS addresses")
    dns = list(dict.fromkeys(_ipv4(addr, resolver=True) for addr in dns))
    iface = "name=%nic%"
    commands = []
    if config["mode"] == "dhcp":
        # Never persist Linux lease values as a static Windows address.
        commands.extend([
            f"netsh.exe interface ipv4 set address {iface} source=dhcp",
            f"netsh.exe interface ipv4 set dnsservers {iface} source=dhcp",
        ])
    elif config["mode"] == "static":
        address = ipaddress.IPv4Interface(config["address"])
        _ipv4(str(address.ip))
        gateway = _ipv4(config["gateway"])
        network = address.network
        invalid = (network.network_address, network.broadcast_address)
        if (str(address) != config["address"] or not 1 <= network.prefixlen <= 30
                or gateway not in network or gateway == address.ip
                or gateway in invalid or address.ip in invalid or not dns):
            raise ValueError("Static IPv4 requires a usable on-link gateway, prefix and DNS")
        commands.extend([
            f"netsh.exe interface ipv4 set address {iface} source=static "
            f"address={address.ip} mask={network.netmask} gateway={gateway} "
            "gwmetric=1 store=persistent",
            "if errorlevel 1 exit /b 1",
            f"netsh.exe interface ipv4 set dnsservers {iface} source=static "
            f"address={dns[0]} validate=no",
        ])
        for index, server in enumerate(dns[1:], 2):
            commands.append(f"netsh.exe interface ipv4 add dnsservers {iface} "
                            f"address={server} index={index} validate=no")
    else:
        raise ValueError("Expected 'dhcp' or 'static'")

    v6, gw6 = config.get("ipv6") or "", config.get("gateway6") or ""
    if gw6 and not v6:
        raise ValueError("IPv6 gateway without an IPv6 address")
    if v6:
        # Python's IPv6Address accepts zone IDs. Never interpolate one into CMD.
        if "%" in v6 or "%" in gw6 or "/" not in v6:
            raise ValueError("Expected an IPv6 prefix without a zone ID")
        address6 = ipaddress.IPv6Interface(v6)
        ip = address6.ip
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            raise ValueError("Invalid IPv6 interface address")
        commands.append("netsh.exe interface ipv6 add address interface=%nic% "
                        f"address={address6} store=persistent")
        if gw6:
            gateway6 = ipaddress.IPv6Address(gw6)
            if (gateway6 == ip or gateway6.is_multicast or gateway6.is_loopback
                    or gateway6.is_unspecified
                    or not (gateway6.is_link_local or gateway6 in address6.network)):
                raise ValueError("Invalid IPv6 gateway")
            commands.append("netsh.exe interface ipv6 add route prefix=::/0 "
                            f"interface=%nic% nexthop={gateway6} store=persistent")
    return "\n".join(commands)


def _write_new(path, text):
    # A fresh offline image must not supply a pre-existing script or redirect
    # these writes outside the mounted volume.
    data = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("ascii")
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)


def render(target: Path, settings: dict, password: str) -> None:
    """Write files only to a freshly applied image. Never print secrets."""
    hostname = settings["hostname"]
    mac = settings["mac"]
    if not HOST.fullmatch(hostname):
        raise ValueError("Invalid Windows computer name")
    if (not MAC.fullmatch(mac) or int(mac[:2], 16) & 1
            or mac == "00:00:00:00:00:00"):
        raise ValueError("Expected a unicast MAC address")
    if not re.fullmatch(r"[A-Za-z0-9!@#%_+=-]{32}", password):
        raise ValueError("Expected a generated 32-character Administrator password")
    categories = [r"[A-Z]", r"[a-z]", r"[0-9]", r"[^A-Za-z0-9]"]
    if sum(bool(re.search(kind, password)) for kind in categories) < 3:
        raise ValueError("Password does not meet Windows complexity requirements")

    def template(name):
        return (HERE / name).read_text(encoding="ascii")

    # Windows SIM's hiding format is reversible. Protect
    # the entire staging area and remove the cached answer file after setup.
    hidden = base64.b64encode((password + "AdministratorPassword").encode("utf-16le"))
    answer = template("unattend.xml.in").replace("@HOST@", hostname)
    answer = answer.replace("@SECRET@", hidden.decode("ascii"))
    ElementTree.fromstring(answer)
    script = template("SetupComplete.cmd.in").replace("@MAC@", mac.upper())
    script = script.replace("@SCOPE@", _scope(settings["rdp_scope"]))
    script = script.replace("@NETWORK@", _network(settings))
    helper = template("Resolve-Nic.ps1.in").replace("@MAC@", mac.upper().replace(":", "-"))

    root = Path(target).resolve(strict=True)
    windows = root / "Windows"
    scripts = windows / "Setup" / "Scripts"
    files = [
        (scripts / "Resolve-Nic.ps1", helper),
        (scripts / "SetupComplete.cmd", script),
        (windows / "Panther" / "unattend.xml", answer),
    ]
    for path, _ in files:
        if path.resolve() != path or path.exists():
            raise FileExistsError(f"Expected a fresh Windows image: {path.name}")
    for path, text in files:
        path.parent.mkdir(exist_ok=True, parents=True)
        _write_new(path, text)
