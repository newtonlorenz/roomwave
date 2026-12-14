"""Local Sonos discovery and guarded control. Only the selected coordinator is addressed."""

import argparse
import concurrent.futures
import dataclasses
import http.client
import ipaddress
import json
import re
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

SSDP_HOST = "239.255.255.250"
ZONE_PLAYER = "urn:schemas-upnp-org:device:ZonePlayer:1"
DISCOVER = (
    f'M-SEARCH * HTTP/1.1\r\nHOST: {SSDP_HOST}:1900\r\nMAN: "ssdp:discover"\r\n'
    f'MX: 1\r\nST: {ZONE_PLAYER}\r\n\r\n'
).encode("ascii")
LOCAL_NETS = tuple(ipaddress.IPv4Network(net) for net in
                   ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"))
MAX_XML = 1024 * 1024


class UnsafeRoom(ValueError):
    """Room identity or topology could not be verified."""


def is_lan(ip):
    try:
        address = ipaddress.IPv4Address(ip)
    except ipaddress.AddressValueError:
        return False
    return any(address in net for net in LOCAL_NETS)


def local_address(ip):
    """Accept directly attached Ethernet/Wi-Fi only, including USB Ethernet on macOS."""
    if not is_lan(ip):
        raise UnsafeRoom("The speaker must be on the local IPv4 network.")
    try:
        route = subprocess.run(["/sbin/route", "-n", "get", ip], capture_output=True,
                               text=True, timeout=2, check=False)
    except subprocess.TimeoutExpired as exc:
        raise OSError("LAN route lookup timed out.") from exc
    if route.returncode:
        raise OSError("No route to the selected speaker.")
    iface = re.search(r"^\s*interface:\s*(\S+)", route.stdout, re.M)
    flags = re.search(r"^\s*flags:\s*<([^>]+)>", route.stdout, re.M)
    if (not iface or not re.fullmatch(r"en\d+|bridge\d+", iface[1]) or not flags
            or "GATEWAY" in flags[1].split(",")):
        raise UnsafeRoom("The speaker requires a routed or unsupported network interface.")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((ip, 1400))
        local = sock.getsockname()[0]
    if not is_lan(local) or local == ip:
        raise UnsafeRoom("No distinct local LAN address for audio.")
    return local


def parse_xml(data):
    if len(data) > MAX_XML or b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise UnsafeRoom("Unsupported speaker response.")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise UnsafeRoom("Malformed speaker response.") from exc


def request(ip, path, body=None, headers=None):
    # Numeric destination, no proxies, redirects, or endpoints supplied by SSDP/XML.
    conn = http.client.HTTPConnection(ip, 1400, timeout=1.5)
    try:
        conn.request("GET" if body is None else "POST", path, body, headers or {})
        response = conn.getresponse()
        if response.status != 200:
            raise OSError(f"Speaker request failed (HTTP {response.status}).")
        return parse_xml(response.read(MAX_XML + 1))
    except http.client.HTTPException as exc:
        raise OSError("Incomplete speaker response.") from exc
    finally:
        conn.close()


def soap(ip, service, path, action, **args):
    urn = f"urn:schemas-upnp-org:service:{service}:1"
    envelope = ET.Element("{http://schemas.xmlsoap.org/soap/envelope/}Envelope")
    body = ET.SubElement(envelope, "{http://schemas.xmlsoap.org/soap/envelope/}Body")
    command = ET.SubElement(body, f"{{{urn}}}{action}")
    for key, value in args.items():
        ET.SubElement(command, key).text = str(value)
    root = request(ip, path, ET.tostring(envelope, encoding="utf-8"),
                   {"Content-Type": 'text/xml; charset="utf-8"', "SOAPACTION": f'"{urn}#{action}"'})
    result = root.find(f".//{{{urn}}}{action}Response")
    if result is None:
        raise UnsafeRoom("Unexpected speaker response.")
    return {element.tag.rsplit("}", 1)[-1]: element.text or "" for element in result}


def check_topology(state, uid):
    """Accept a single visible coordinator with positively identified bonded partners."""
    groups = [g for g in state.findall(".//ZoneGroup")
              if any(m.get("UUID") == uid for m in g.iter())]
    if len(groups) != 1 or groups[0].get("Coordinator") != uid:
        raise UnsafeRoom("The selected speaker is no longer an independent room.")
    members = list(groups[0])
    nodes = []
    for member in members:
        if member.tag != "ZoneGroupMember" or any(child.tag != "Satellite" or len(child)
                                                  for child in member):
            raise UnsafeRoom("Unrecognised room topology.")
        nodes.extend([member, *member])
    by_id = {node.get("UUID"): node for node in nodes}
    if not all(by_id) or len(by_id) != len(nodes) or uid not in by_id:
        raise UnsafeRoom("Incomplete room topology.")
    main = by_id[uid]
    if main not in members or main.get("Invisible", "0") != "0":
        raise UnsafeRoom("Select a visible room coordinator.")
    if any(n.get("Invisible") != "1" for n in nodes if n is not main):
        raise UnsafeRoom("Ungroup this room in Sonos before connecting.")
    # Same-name rooms are possible. Only the coordinator's explicit channel map
    # proves that a second device belongs to this stereo or home-theatre bond.
    mapped = set()
    for attr in ("ChannelMapSet", "HTSatChanMapSet"):
        mapping = main.get(attr)
        if mapping:
            for entry in mapping.split(";"):
                unit, sep, channels = entry.partition(":")
                if not unit or not sep or not channels:
                    raise UnsafeRoom("Incomplete channel map.")
                mapped.add(unit)
    if (len(nodes) > 1 or mapped) and mapped != set(by_id):
        raise UnsafeRoom("A bonded speaker could not be verified.")
    name = main.get("ZoneName", "").strip()
    if not name:
        raise UnsafeRoom("Room name missing.")
    return name


def identity(ip):
    root = request(ip, "/xml/device_description.xml")
    dev = root.find("{*}device")
    if (dev is None or dev.findtext("{*}deviceType") != ZONE_PLAYER
            or "sonos" not in dev.findtext("{*}manufacturer", "").lower()):
        raise UnsafeRoom("Unrecognised speaker.")
    udn = dev.findtext("{*}UDN", "")
    if not udn.startswith("uuid:") or not udn[5:]:
        raise UnsafeRoom("Missing speaker identity.")
    return udn[5:]


def room_name(ip, uid):
    state = soap(ip, "ZoneGroupTopology", "/ZoneGroupTopology/Control", "GetZoneGroupState")
    return check_topology(parse_xml(state.get("ZoneGroupState", "").encode()), uid)


@dataclasses.dataclass(frozen=True)
class Target:
    uid: str
    ip: str
    local_ip: str
    name: str

    def verify(self):
        if local_address(self.ip) != self.local_ip:
            raise OSError("The LAN interface has changed.")
        if identity(self.ip) != self.uid:
            raise UnsafeRoom("The speaker at this address has changed.")
        room_name(self.ip, self.uid)

    def av(self, action, **kwargs):
        if action not in ("GetMediaInfo", "GetTransportInfo", "SetAVTransportURI", "Play", "Stop"):
            raise UnsafeRoom("Unsupported transport action.")
        if action in ("SetAVTransportURI", "Play", "Stop"):
            self.verify()
        return soap(self.ip, "AVTransport", "/MediaRenderer/AVTransport/Control",
                    action, InstanceID=0, **kwargs)

    def _rendering(self, action, **kwargs):
        return soap(self.ip, "RenderingControl", "/MediaRenderer/RenderingControl/Control",
                    action, InstanceID=0, Channel="Master", **kwargs)

    @staticmethod
    def _volume_result(value):
        if not value.isdigit() or not 0 <= int(value) <= 100:
            raise UnsafeRoom("Invalid volume reported by the speaker.")
        return int(value)

    def read_mute(self):
        """Read the verified coordinator's master mute without changing its level."""
        try:
            raw = self._rendering("GetMute").get("CurrentMute", "")
        except (OSError, UnsafeRoom):
            return None
        return {"1": True, "true": True, "0": False, "false": False}.get(raw.strip().lower())

    def volume(self, value=None):
        if value is not None:
            if not isinstance(value, int) or not 0 <= value <= 100:
                raise ValueError("Volume must be from 0 to 100.")
            self.verify()
            self._rendering("SetVolume", DesiredVolume=value)
        self.verify()
        return self._volume_result(self._rendering("GetVolume").get("CurrentVolume", ""))

    def adjust_playback_volume(self, uri, still_live, delta, mute):
        """Apply native volume changes to the room currently playing this session."""
        result = {}
        actions = []
        if mute is True:
            actions.append(("SetMute", {"DesiredMute": 1}))
        if delta:
            actions.append(("SetRelativeVolume", {"Adjustment": delta}))
        if mute is False:
            actions.append(("SetMute", {"DesiredMute": 0}))
        for action, fields in actions:
            if not still_live():
                break
            self.verify()
            if (self.av("GetTransportInfo").get("CurrentTransportState") != "PLAYING"
                    or self.av("GetMediaInfo").get("CurrentURI") != uri or not still_live()):
                break
            response = self._rendering(action, **fields)
            if action == "SetRelativeVolume":
                result["volume"] = self._volume_result(response.get("NewVolume", ""))
            else:
                result["muted"] = mute
        return result


def discover_addresses():
    found = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        sock.sendto(DISCOVER, (SSDP_HOST, 1900))
        end = time.monotonic() + 1.8
        while len(found) < 64 and time.monotonic() < end:
            sock.settimeout(max(0.001, end - time.monotonic()))
            try:
                reply, (ip, _) = sock.recvfrom(8192)
            except socket.timeout:
                break
            if (is_lan(ip) and reply.startswith(b"HTTP/1.1 200")
                    and ZONE_PLAYER.encode("ascii") in reply):
                found.add(ip)
    return found


def candidates():
    def inspect(ip):
        try:
            local = local_address(ip)
            uid = identity(ip)
            return uid, ip, local
        except (UnsafeRoom, OSError, subprocess.TimeoutExpired):
            return None
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        return [item for item in pool.map(inspect, discover_addresses()) if item]


def resolve(uid):
    if not uid:
        raise UnsafeRoom("Select a room first.")
    matches = [item for item in candidates() if item[0] == uid]
    if not matches:
        raise OSError("Selected speaker unavailable on this LAN.")
    if len(matches) != 1:
        raise UnsafeRoom("More than one device reports the selected identity.")
    _, ip, local = matches[0]
    return Target(uid, ip, local, room_name(ip, uid))


def list_rooms():
    found = candidates()
    rooms = []
    for uid, ip, _ in found:
        if sum(item[0] == uid for item in found) != 1:
            continue
        try:
            rooms.append({"id": uid, "name": room_name(ip, uid)})
        except (OSError, UnsafeRoom):
            continue
    return sorted(rooms, key=lambda room: (room["name"].casefold(), room["id"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    volume = commands.add_parser("volume")
    volume.add_argument("--room", required=True)
    volume.add_argument("--set", type=int, choices=range(101), metavar="0..100")
    args = parser.parse_args()
    try:
        if args.command == "list":
            result = list_rooms()
        else:
            room = resolve(args.room)
            result = {"volume": room.volume(args.set), "muted": room.read_mute()}
        print(json.dumps(result))
    except (OSError, UnsafeRoom, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 3 if isinstance(exc, UnsafeRoom) else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
