import os
import json
import unittest
import tempfile
import src.speedtest_stats as speedtest_stats


class TestSpeedtestStats(unittest.TestCase):

    # Required params and their defaults (mirrors default_config in speedtest_stats.py)
    default_config = {
        'speedtest_stats_debug': False,
        'destination': 'influxdb',
        'file_path': 'speedtest_stats.jsonl',
        'sleep_interval': 3600,
        'sleep_jitter': 600,
        'speedtest_cmd': 'speedtest',
        'speedtest_server_id': None,
        'speedtest_timeout': 120,
        'exit_on_error': False,
        'sleep_before_exit': True,
        'influx_host': 'localhost',
        'influx_port': 8086,
        'influx_database': 'cable_modem_stats',
        'influx_username': None,
        'influx_password': None,
        'influx_use_ssl': False,
        'influx_verify_ssl': True,
    }

    # A representative Ookla `speedtest --format=json` result.  download/upload
    # "bandwidth" is BYTES/sec: 118750000 * 8 / 1e6 = 950.0 Mbps, 5000000 => 40.0 Mbps.
    OOKLA_JSON = json.dumps({
        "type": "result",
        "timestamp": "2026-08-05T12:00:00Z",
        "ping": {"jitter": 1.23, "latency": 12.5, "low": 11.0, "high": 14.0},
        "download": {"bandwidth": 118750000, "bytes": 1200000000, "elapsed": 10000},
        "upload": {"bandwidth": 5000000, "bytes": 60000000, "elapsed": 8000},
        "packetLoss": 0.0,
        "isp": "Comcast",
        "server": {"id": 12345, "name": "Chicago", "location": "Chicago, IL", "host": "chi.example.net"},
        "result": {"id": "abc123", "url": "https://www.speedtest.net/result/c/abc123", "persisted": True},
    })

    def test_get_config(self):
        """ Test speedtest_stats.get_config() with defaults, a config file, and ENV """
        default_config = self.default_config.copy()

        config = speedtest_stats.get_config()
        for param in default_config:
            self.assertEqual(config[param], default_config[param])

        # Write a config file and read it back
        config_file = tempfile.NamedTemporaryFile(mode='w', delete=False)
        for param in default_config:
            config_file.write("%s = %s\n" % (param, default_config[param]))
        config_file.close()

        config = speedtest_stats.get_config(config_file.name)
        for param in default_config:
            self.assertEqual(config[param], default_config[param])

        # ENV overrides the file (string + int + bool coercion)
        os.environ['destination'] = 'file'
        os.environ['sleep_interval'] = '900'
        os.environ['speedtest_stats_debug'] = 'true'
        try:
            config = speedtest_stats.get_config(config_file.name)
            self.assertEqual(config['destination'], 'file')
            self.assertEqual(config['sleep_interval'], 900)
            self.assertIsInstance(config['sleep_interval'], int)
            self.assertIs(config['speedtest_stats_debug'], True)
        finally:
            del os.environ['destination'], os.environ['sleep_interval'], os.environ['speedtest_stats_debug']

    def test_config_file(self):
        """ speedtest_config.ini must list exactly the same keys as default_config """
        default_config = self.default_config.copy()
        with open('src/speedtest_config.ini') as configfile:
            for line in configfile.read().splitlines():
                if not line.strip() or line.strip().startswith('#'):
                    continue
                param = line.split('=')[0].strip()
                self.assertIn(param, default_config)  # key in the ini must exist in default_config
                del default_config[param]
        self.assertEqual(default_config, {})  # every default_config key must appear in the ini

    def test_parse_speedtest(self):
        """ Ookla JSON -> normalized stats with correct bytes/s -> Mbps conversion """
        stats = speedtest_stats.parse_speedtest(self.OOKLA_JSON)

        self.assertEqual(stats['download_mbps'], 950.0)
        self.assertEqual(stats['upload_mbps'], 40.0)
        self.assertEqual(stats['ping_ms'], 12.5)
        self.assertEqual(stats['jitter_ms'], 1.23)
        self.assertEqual(stats['packet_loss'], 0.0)
        self.assertEqual(stats['server_id'], '12345')
        self.assertEqual(stats['server_name'], 'Chicago')
        self.assertEqual(stats['isp'], 'Comcast')
        self.assertEqual(stats['timestamp'], '2026-08-05T12:00:00Z')
        self.assertEqual(stats['result_url'], 'https://www.speedtest.net/result/c/abc123')

    def test_parse_speedtest_missing_packet_loss(self):
        """ packetLoss is absent on some servers -> None, and dropped from the point """
        payload = json.loads(self.OOKLA_JSON)
        del payload['packetLoss']
        stats = speedtest_stats.parse_speedtest(json.dumps(payload))
        self.assertIsNone(stats['packet_loss'])

        point = speedtest_stats.build_point(stats)
        self.assertNotIn('packet_loss', point['fields'])  # None fields are not written

    def test_parse_speedtest_invalid(self):
        """ Non-JSON and non-result output yield None, not an exception """
        self.assertIsNone(speedtest_stats.parse_speedtest('not json at all'))
        self.assertIsNone(speedtest_stats.parse_speedtest(json.dumps({"type": "log", "message": "starting"})))
        # A result missing bandwidth is unusable
        self.assertIsNone(speedtest_stats.parse_speedtest(json.dumps({"type": "result", "download": {}})))

    def test_build_point(self):
        """ The InfluxDB point has the right measurement, tags, and typed fields """
        stats = speedtest_stats.parse_speedtest(self.OOKLA_JSON)
        point = speedtest_stats.build_point(stats)

        self.assertEqual(point['measurement'], 'speedtest')
        self.assertEqual(point['tags']['server_id'], '12345')
        self.assertEqual(point['tags']['isp'], 'Comcast')
        self.assertEqual(point['time'], '2026-08-05T12:00:00Z')
        self.assertEqual(point['fields']['download_mbps'], 950.0)
        self.assertEqual(point['fields']['upload_mbps'], 40.0)
        self.assertEqual(point['fields']['ping_ms'], 12.5)
        self.assertEqual(point['fields']['download_bytes'], 1200000000)

    def test_send_to_file(self):
        """ The file destination writes the point as one JSON line """
        stats = speedtest_stats.parse_speedtest(self.OOKLA_JSON)
        out = tempfile.NamedTemporaryFile(mode='r', delete=False)
        out.close()

        speedtest_stats.send_to_file(stats, {'file_path': out.name})

        with open(out.name) as handle:
            lines = [json.loads(line) for line in handle if line.strip()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]['measurement'], 'speedtest')
        self.assertEqual(lines[0]['fields']['download_mbps'], 950.0)

    def test_next_sleep_interval(self):
        """ Jittered sleep stays within [base-jitter, base+jitter]; 0 jitter => base """
        config = {'sleep_interval': 3600, 'sleep_jitter': 600}
        for _ in range(200):
            sleep_for = speedtest_stats.next_sleep_interval(config)
            self.assertGreaterEqual(sleep_for, 3000)
            self.assertLessEqual(sleep_for, 4200)

        self.assertEqual(speedtest_stats.next_sleep_interval({'sleep_interval': 3600, 'sleep_jitter': 0}), 3600)


if __name__ == '__main__':
    unittest.main()
