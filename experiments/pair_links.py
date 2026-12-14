"""Read-only Ethernet check for a selected Sonos stereo pair. No audio or changes."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import rooms


def pair(state, uid):
    rooms.check_topology(state, uid)
    group = next(g for g in state.findall(".//ZoneGroup") if g.get("Coordinator") == uid)
    members = {m.get("UUID"): m for m in group}
    if len(members) != 2 or any(len(m) for m in group):
        raise rooms.UnsafeRoom("Expected exactly two bonded stereo speakers.")
    sides = {"LF,LF": "Left", "RF,RF": "Right"}
    result = {}
    for entry in members[uid].get("ChannelMapSet", "").split(";"):
        member, _, channels = entry.partition(":")
        if member not in members or channels not in sides or member in result:
            raise rooms.UnsafeRoom("Unrecognised stereo map.")
        result[member] = (sides[channels], members[member].get("EthLink"))
    if {side for side, _ in result.values()} != {"Left", "Right"}:
        raise rooms.UnsafeRoom("Expected left and right stereo channels.")
    return result


def view(ip, uid):
    response = rooms.soap(ip, "ZoneGroupTopology", "/ZoneGroupTopology/Control", "GetZoneGroupState")
    return pair(rooms.parse_xml(response.get("ZoneGroupState", "").encode()), uid)


def report(uid):
    # Use verified discovery results only. Never follow URLs supplied in group XML.
    discovered = rooms.candidates()

    def address(member):
        matches = [(ip, local) for key, ip, local in discovered if member == key]
        if len(matches) != 1:
            raise rooms.UnsafeRoom("Both speakers must be uniquely discoverable. Try again.")
        ip, local = matches[0]
        if rooms.local_address(ip) != local or rooms.identity(ip) != member:
            raise rooms.UnsafeRoom("Speaker identity or network route changed.")
        return ip, local

    primary, interface = address(uid)
    first = view(primary, uid)
    other = next(key for key in first if key != uid)
    peer, local = address(other)
    if local != interface or peer == primary or first != view(peer, uid):
        raise rooms.UnsafeRoom("The pair or its Ethernet reports disagree. Try again.")
    states = {"1": "link up", "0": "no link reported"}
    rows = [(side, key == uid, states.get(link, "unknown")) for key, (side, link) in first.items()]
    return [f"{side}{' (coordinator)' if main else ''}: Ethernet {link}" for side, main, link in sorted(rows)]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--room", required=True, help="Selected stereo room ID")
    try:
        for line in report(parser.parse_args().room):
            print(line)
    except rooms.UnsafeRoom as error:
        sys.exit(str(error))
    except OSError:
        sys.exit("Speaker unavailable on the local network.")
