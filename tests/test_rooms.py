"""Regression cases for room isolation. All identifiers and topologies are synthetic."""

import pathlib
import sys
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "engine"))
import rooms


def topology():
    root = ET.Element("ZoneGroups")
    group = ET.SubElement(root, "ZoneGroup", Coordinator="main")
    ET.SubElement(group, "ZoneGroupMember", UUID="main", ZoneName="Studio")
    return root


class RoomIsolation(unittest.TestCase):
    def setUp(self):
        self.state = topology()
        self.group = self.state[0]
        self.main = self.group[0]

    def test_single_coordinator(self):
        self.assertEqual(rooms.check_topology(self.state, "main"), "Studio")

    def test_bonded_pair(self):
        self.main.set("ChannelMapSet", "main:LF,LF;partner:RF,RF")
        ET.SubElement(self.group, "ZoneGroupMember", UUID="partner", Invisible="1")
        self.assertEqual(rooms.check_topology(self.state, "main"), "Studio")

    def test_home_theatre_satellite(self):
        self.main.set("HTSatChanMapSet", "main:LF,RF;sub:SW")
        ET.SubElement(self.main, "Satellite", UUID="sub", Invisible="1")
        self.assertEqual(rooms.check_topology(self.state, "main"), "Studio")

    def test_same_name_grouped_room(self):
        ET.SubElement(self.group, "ZoneGroupMember", UUID="other", ZoneName="Studio")
        with self.assertRaises(rooms.UnsafeRoom):
            rooms.check_topology(self.state, "main")

    def test_hidden_unmapped_member(self):
        ET.SubElement(self.group, "ZoneGroupMember", UUID="other", Invisible="1")
        with self.assertRaises(rooms.UnsafeRoom):
            rooms.check_topology(self.state, "main")

    def test_incomplete_pair(self):
        self.main.set("ChannelMapSet", "main:LF,LF;missing:RF,RF")
        with self.assertRaises(rooms.UnsafeRoom):
            rooms.check_topology(self.state, "main")

    def test_duplicate_coordinator_identity(self):
        self.state.append(topology()[0])
        with self.assertRaises(rooms.UnsafeRoom):
            rooms.check_topology(self.state, "main")

    def test_member_cannot_be_selected(self):
        self.group.set("Coordinator", "other")
        with self.assertRaises(rooms.UnsafeRoom):
            rooms.check_topology(self.state, "main")

    def test_network_filters(self):
        for invalid in ("localhost", "127.0.0.1", "0.0.0.0", "224.0.0.1", "8.8.8.8", "::1"):
            self.assertFalse(rooms.is_lan(invalid))

    def test_identity_change_prevents_commands(self):
        target = rooms.Target("main", "private-peer", "local-interface", "Studio")
        with patch.object(rooms, "local_address", return_value=target.local_ip), \
                patch.object(rooms, "identity", return_value="replacement"), \
                patch.object(rooms, "soap") as soap:
            with self.assertRaises(rooms.UnsafeRoom):
                target.av("Play", Speed="1")
            with self.assertRaises(rooms.UnsafeRoom):
                target.volume(30)
            soap.assert_not_called()

    def test_ambiguous_endpoint(self):
        endpoints = [("main", "one", "local"), ("main", "two", "local")]
        with patch.object(rooms, "candidates", return_value=endpoints), \
                self.assertRaises(rooms.UnsafeRoom):
            rooms.resolve("main")


if __name__ == "__main__":
    unittest.main()
