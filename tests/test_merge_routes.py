import ipaddress
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from dns.resolver import NoAnswer

from merge_routes import main, merge_routes, subtract_exclusions


class MergeRoutesTests(unittest.TestCase):
    def test_collapse_preserves_addresses_and_interfaces(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'routes.txt'
            source.write_text(
                'ip route 192.0.2.0/32 Wireguard1 auto !Openai\n'
                'ip route 192.0.2.1/32 Wireguard1 auto !Custom\n'
                'ip route 192.0.2.1/32 Wireguard1 auto !Duplicate\n'
                'ip route 192.0.2.4/32 Wireguard1 auto !Openai\n'
                'ip route 192.0.2.0/24 Wireguard2 auto !Other\n'
                'ip route 2001:db8::/128 Wireguard1 auto !IPv6\n'
                'ip route 2001:db8::1/128 Wireguard1 auto !IPv6\n',
                encoding='utf-8',
            )
            routes, counts = merge_routes([source])
            wireguard1 = [net for net, meta in routes if meta[0] == 'Wireguard1' and net.version == 4]
            self.assertEqual(wireguard1, [ipaddress.ip_network('192.0.2.0/31'),
                                          ipaddress.ip_network('192.0.2.4/32')])
            self.assertEqual({ip for net in wireguard1 for ip in net},
                             {ipaddress.ip_address(f'192.0.2.{i}') for i in (0, 1, 4)})
            self.assertIn((ipaddress.ip_network('192.0.2.0/24'),
                           ('Wireguard2', 'auto', '!Other')), routes)
            self.assertIn((ipaddress.ip_network('2001:db8::/127'),
                           ('Wireguard1', 'auto', '!IPv6')), routes)
            self.assertEqual(counts[0][1], 7)

    def test_missing_and_empty_inputs_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'routes.txt'
            with self.assertRaises(FileNotFoundError):
                merge_routes([source])
            source.write_text('invalid\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                merge_routes([source])

    def test_subtracts_hosts_and_subnets_preserving_other_routes(self):
        routes = [
            (ipaddress.ip_network('213.59.0.0/16'), ('Wireguard1', 'auto', '!Youtube')),
            (ipaddress.ip_network('2001:db8::/32'), ('Wireguard1', 'auto', '!IPv6')),
        ]
        exclusions = {ipaddress.ip_network('213.59.197.0/24'), ipaddress.ip_network('213.59.198.6')}
        filtered = subtract_exclusions(routes, exclusions)
        remaining = {network for network, metadata in filtered if metadata == routes[0][1]}
        self.assertEqual(sum(network.num_addresses for network in remaining), 65536 - 256 - 1)
        self.assertFalse(any(network.overlaps(excluded) for network in remaining for excluded in exclusions))
        self.assertIn(routes[1], filtered)

    def test_main_resolves_exclusions_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'routes.txt'
            source.write_text('ip route 192.0.2.0/30 Wireguard1 auto !Youtube\n', encoding='utf-8')
            exclusions = root / 'exclude.conf'
            exclusions.write_text('domain www.example.test\n', encoding='utf-8')
            output = root / 'out.txt'
            output.write_text('previous result\n', encoding='utf-8')
            arguments = ['merge_routes.py', str(source), '--exclude-file', str(exclusions),
                         '--exclude-dns', '192.0.2.53', '-o', str(output)]
            with patch('sys.argv', arguments), patch('dns.resolver.Resolver') as resolver:
                dns = resolver.return_value
                dns.resolve.side_effect = NoAnswer()
                with patch('sys.stderr'), self.assertRaises(SystemExit) as failed:
                    main()
                self.assertEqual(failed.exception.code, 1)
                self.assertEqual(output.read_text(), 'previous result\n')

                dns.resolve.side_effect = None
                dns.resolve.return_value = [SimpleNamespace(address='192.0.2.1')]
                with patch('builtins.print'):
                    main()
                self.assertEqual(dns.nameservers, ['192.0.2.53'])
                dns.resolve.assert_called_with('www.example.test', 'A', search=False, lifetime=5)
                self.assertEqual(output.read_text().splitlines(), [
                    'ip route 192.0.2.0/32 Wireguard1 auto !Youtube',
                    'ip route 192.0.2.2/31 Wireguard1 auto !Youtube',
                ])


if __name__ == '__main__':
    unittest.main()
