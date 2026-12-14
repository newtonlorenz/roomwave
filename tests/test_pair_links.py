"""Both members must agree before the read-only link check reports a pair."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
import pair_links as links


class PairLinks(unittest.TestCase):
    def use_patch(self, replacement):
        mock = replacement.start()
        self.addCleanup(replacement.stop)
        return mock

    def setUp(self):
        self.xml = ('<ZoneGroups><ZoneGroup Coordinator="a">'
                    '<ZoneGroupMember UUID="a" ZoneName="Fixture" EthLink="1" ChannelMapSet="a:RF,RF;b:LF,LF"/>'
                    '<ZoneGroupMember UUID="b" Invisible="1" EthLink="0"/>'
                    '</ZoneGroup></ZoneGroups>')
        self.candidates = [('a', 'primary', 'interface'), ('b', 'peer', 'interface')]
        self.use_patch(patch.object(links.rooms, 'candidates', return_value=self.candidates))
        self.use_patch(patch.object(links.rooms, 'local_address', return_value='interface'))
        self.identity = self.use_patch(patch.object(links.rooms, 'identity',
                                                     side_effect={'primary': 'a', 'peer': 'b'}.__getitem__))
        self.soap = self.use_patch(patch.object(links.rooms, 'soap', return_value={'ZoneGroupState': self.xml}))

    def test_reads_both_without_reporting_device_identifiers(self):
        self.assertEqual(links.report('a'), ['Left: Ethernet no link reported', 'Right (coordinator): Ethernet link up'])
        self.assertEqual([call.args for call in self.soap.call_args_list],
                         [(ip, 'ZoneGroupTopology', '/ZoneGroupTopology/Control', 'GetZoneGroupState')
                          for ip in ('primary', 'peer')])

    def test_ambiguity_and_changed_identity(self):
        self.candidates.append(('b', 'duplicate', 'interface'))
        with self.assertRaises(links.rooms.UnsafeRoom):
            links.report('a')
        self.candidates.pop()
        self.identity.side_effect = ['a', 'changed']
        with self.assertRaises(links.rooms.UnsafeRoom):
            links.report('a')

    def test_conflicting_reports(self):
        self.soap.side_effect = [{'ZoneGroupState': self.xml},
                                 {'ZoneGroupState': self.xml.replace('EthLink="0"', 'EthLink="1"')}]
        with self.assertRaises(links.rooms.UnsafeRoom):
            links.report('a')

    def test_grouped_or_invalid_topology(self):
        for xml in (self.xml.replace('Invisible="1"', ''), self.xml.replace('LF,LF', 'RF,RF'),
                    self.xml.replace('ChannelMapSet', 'HTSatChanMapSet')):
            self.soap.return_value = {'ZoneGroupState': xml}
            with self.assertRaises(links.rooms.UnsafeRoom):
                links.report('a')
            self.assertEqual(self.soap.call_count, 1)
            self.soap.reset_mock()
