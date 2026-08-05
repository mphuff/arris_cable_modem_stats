import os
import re
import json
import unittest
import tempfile
import src.arris_stats as arris_stats
import src.modems.netgear_cm1000 as netgear_cm1000


class TestArrisStats(unittest.TestCase):

    # Required params and their defaults that we need to get from the config file or ENV
    default_config = {

        # Main
        'arris_stats_debug': False,
        'destination': 'influxdb',
        'file_path': 'modem_stats.jsonl',
        'sleep_interval': 300,
        'modem_url': 'https://192.168.100.1/cmconnectionstatus.html',
        'modem_verify_ssl': False,
        'modem_auth_required': False,
        'modem_username': 'admin',
        'modem_password': None,
        'modem_model': 'sb8200',
        'poll_event_log': False,
        'exit_on_auth_error': True,
        'exit_on_html_error': True,
        'clear_auth_token_on_html_error': True,
        'sleep_before_exit': True,
        'heartbeat_url': None,

        # Influx
        'influx_host': 'localhost',
        'influx_port': 8086,
        'influx_database': 'cable_modem_stats',
        'influx_username': None,
        'influx_password': None,
        'influx_use_ssl': False,
        'influx_verify_ssl': True,
    }

    def test_get_config(self):
        """ Test arris_stats.get_config() """
        default_config = self.default_config.copy()

        # Get the config without a config file or any ENV vars set, we should get the same dict as above
        config = arris_stats.get_config()
        for param in default_config:
            self.assertEqual(config[param], default_config[param])

        # Now test a config file
        default_config_dump = str(default_config)
        config_file = tempfile.NamedTemporaryFile(mode='w', delete=False)
        for param in default_config:
            line = "%s = %s\n" % (param, default_config[param])
            config_file.write(line)
        config_file.close()

        config = arris_stats.get_config(config_file.name)
        for param in default_config:
            self.assertEqual(config[param], default_config[param])

        # Set ENV values for each parameter
        for param in default_config:
            # For string params just set a value and see if we get it back
            if isinstance(default_config, str):
                os.environ[param] = 'test_value'

            # For boolean params let's flip the value
            if isinstance(default_config, bool):
                os.environ[param] = not default_config[param]

        # See if what we got back matches
        config = arris_stats.get_config()
        for param in default_config:
            # For string params just set a value and see if we get it back
            if isinstance(default_config, str):
                self.assertIsInstance(config[param], str)
                self.assertEqual(config[param], 'test_value')

            # For boolean params let's flip the value
            if isinstance(default_config, bool):
                self.assertIsInstance(config[param], bool)
                self.assertEqual(config[param], not default_config[param])

        # Do it again but ensure we're overriding the config file with ENV vars
        config = arris_stats.get_config(config_file.name)
        for param in default_config:
            # For string params just set a value and see if we get it back
            if isinstance(default_config, str):
                self.assertIsInstance(config[param], str)
                self.assertEqual(config[param], 'test_value')

            # For boolean params let's flip the value
            if isinstance(default_config, bool):
                self.assertIsInstance(config[param], bool)
                self.assertEqual(config[param], not default_config[param])

    def test_dockerfile(self):
        """ Ensure the docker file has the same hard coded ENV defaults """
        default_config = self.default_config.copy()
        path = 'Dockerfile'
        with open(path, "r") as dockerfile:
            dockerfile_contents = dockerfile.read().splitlines()

        # We need to search each line until we find the ENV line, then find the end of the list of ENV variables
        env_lines = []
        first = None
        for line in dockerfile_contents:

            # Find the first line
            if not first and re.match(r'^ENV \S+ \S+$', line):
                # ENV arris_stats_debug=False \
                first = line.split('ENV ')[1].split(' \\')[0].strip()
                env_lines.append(first)
            # Find the rest of the lines
            elif first:
                if re.match(r'\s*\S.+=\S.', line):
                    env_lines.append(line.split(' \\')[0].strip())
                # If the line isn't just whitespace or a comment, consider this the end of the ENV block
                elif line.strip() == '' or re.match(r'^#', line.strip()):
                    continue
                else:
                    break
        # Now we have all the lines, test the values
        for line in env_lines:
            param = line.split('=')[0]
            value = line.split('=')[1]
            self.assertEqual(str(default_config[param]), value)  # Param is in Dockerfile but not default_config, or default values do not match
            del default_config[param]  # Delete it once found so we can identify missing params

        empty_dict = {}
        self.assertEqual(default_config, empty_dict)  # default_config should be empty, if not then the Dockerfile is missing params

    # Trimmed but faithful reproduction of a real CM1000v2 DocsisStatus.asp: live data
    # is in the server-rendered tables (dsTable / usTable / d31dsTable / d31usTable),
    # while the JS InitDsTableTagValue() carries STALE placeholder values that must be
    # ignored.  Not-locked channels report channel_id 0 and should be skipped.
    CM1000_DOCSIS_STATUS_HTML = """
    <html><head><script language="javascript" type="text/javascript">
        function InitDsTableTagValue() {
            // stale placeholder data that must NOT be parsed
            var tagValueList = '8|1|Locked|QAM64|143|453000000 Hz|-2.5|48.5|2|Not Locked|Unknown|0|0 Hz|0.0|0.0';
            return tagValueList.split("|");
        }
    </script></head><body>
      <table border="1" id="dsTable" class="TableStyle">
        <tr><td><span class="thead">Channel</span></td><td><span class="thead">Lock Status</span></td><td><span class="thead">Modulation</span></td><td><span class="thead">Channel ID</span></td><td><span class="thead">Frequency</span></td><td><span class="thead">Power</span></td><td><span class="thead">SNR / MER</span></td><td><span class="thead">Unerrored Codewords</span></td><td><span class="thead">Correctable Codewords</span></td><td><span class="thead">Uncorrectable Codewords</span></td></tr>
        <tr><td>1</td><td>Locked</td><td>QAM256</td><td>20</td><td>501000000 Hz</td><td>-2.4 dBmV</td><td>40.6 dB</td><td>2774670126</td><td>1</td><td>0</td></tr>
        <tr><td>2</td><td>Locked</td><td>QAM256</td><td>13</td><td>459000000 Hz</td><td>-2.1 dBmV</td><td>40.2 dB</td><td>2774682192</td><td>3</td><td>0</td></tr>
      </table>
      <table border="1" id="usTable" class="TableStyle">
        <tr><td><span class="thead">Channel</span></td><td><span class="thead">Lock Status</span></td><td><span class="thead">Modulation</span></td><td><span class="thead">Channel ID</span></td><td><span class="thead">Frequency</span></td><td><span class="thead">Power</span></td></tr>
        <tr><td>1</td><td>Locked</td><td>ATDMA</td><td>1</td><td>16400000 Hz</td><td>49.3 dBmV</td></tr>
        <tr><td>2</td><td>Locked</td><td>ATDMA</td><td>2</td><td>22800000 Hz</td><td>48.5 dBmV</td></tr>
        <tr><td>5</td><td>Not Locked</td><td>Unknown</td><td>0</td><td>0 Hz</td><td> 0.0 dBmV</td></tr>
      </table>
      <table border="1" id="d31dsTable" class="TableStyle">
        <tr><td><span class="thead">Channel</span></td><td><span class="thead">Lock Status</span></td><td><span class="thead">Modulation / Profile ID</span></td><td><span class="thead">Channel ID</span></td><td><span class="thead">Frequency</span></td><td><span class="thead">Power</span></td><td><span class="thead">SNR / MER</span></td><td><span class="thead">Active Subcarrier Number Range</span></td><td><span class="thead">Unerrored Codewords</span></td><td><span class="thead">Correctable Codewords</span></td><td><span class="thead">Uncorrectable Codewords</span></td></tr>
        <tr><td>1</td><td>Locked</td><td>0, 1, 2, 3</td><td>193</td><td>722000000 Hz</td><td>-6.6 dBmV</td><td>33.3 dB</td><td>448 ~ 3647</td><td>9376233741</td><td>9191740626</td><td>87931</td></tr>
      </table>
      <table border="1" id="d31usTable" class="TableStyle">
        <tr><td><span class="thead">Channel</span></td><td><span class="thead">Lock Status</span></td><td><span class="thead">Modulation / Profile ID</span></td><td><span class="thead">Channel ID</span></td><td><span class="thead">Frequency</span></td><td><span class="thead">Power</span></td></tr>
        <tr><td>1</td><td>Not Locked</td><td>Unknown</td><td>0</td><td>0 Hz</td><td>0 dBmV</td></tr>
      </table>
    </body></html>
    """

    def test_parse_html_cm1000(self):
        """ Test parsing of a real CM1000v2 DocsisStatus.asp (server-rendered tables) """

        stats = netgear_cm1000.parse(self.CM1000_DOCSIS_STATUS_HTML)

        # Downstream = 2 locked QAM (dsTable) + 1 locked OFDM (d31dsTable). The stale
        # JS placeholder and the not-locked rows are not counted.
        self.assertEqual(len(stats['downstream']), 3)

        first_down = stats['downstream'][0]
        self.assertEqual(first_down['channel_id'], '20')
        self.assertEqual(first_down['frequency'], '501000000')
        self.assertEqual(first_down['power'], '-2.4')
        self.assertEqual(first_down['snr'], '40.6')
        self.assertEqual(first_down['corrected'], '1')          # Correctable Codewords col
        self.assertEqual(first_down['uncorrectables'], '0')     # Uncorrectable Codewords col

        # The OFDM (DOCSIS 3.1) channel is picked up with its shifted columns.
        ofdm = stats['downstream'][-1]
        self.assertEqual(ofdm['channel_id'], '193')
        self.assertEqual(ofdm['power'], '-6.6')
        self.assertEqual(ofdm['corrected'], '9191740626')
        self.assertEqual(ofdm['uncorrectables'], '87931')

        # Upstream = 2 locked ATDMA (usTable); the not-locked (channel_id 0) rows in
        # usTable and d31usTable are skipped.
        self.assertEqual(len(stats['upstream']), 2)
        first_up = stats['upstream'][0]
        self.assertEqual(first_up['channel_id'], '1')
        self.assertEqual(first_up['frequency'], '16400000')
        self.assertEqual(first_up['power'], '49.3')

        # The parsed values must survive the same numeric casts send_to_influx() applies
        self.assertEqual(int(first_down['frequency']), 501000000)
        self.assertEqual(float(first_down['power']), -2.4)
        self.assertEqual(int(ofdm['corrected']), 9191740626)
        self.assertEqual(float(first_up['power']), 49.3)

    # A slice of a real CM1000v2 EventLog.asp: the events live only in the JS
    # InitTagValue() pseudo-XML string.  Includes a Critical T3-timeout event.
    CM1000_EVENT_LOG_HTML = """
    <html><head><script language="javascript" type="text/javascript">
        function InitTagValue()
        {
            var xmlFormat = '<docsDevEventTable><tr><docsDevEvIndex>1</docsDevEvIndex><docsDevEvFirstTime>2026-07-22, 03:32:16</docsDevEvFirstTime><docsDevEvLastTime>2026-07-22, 03:32:16</docsDevEvLastTime><docsDevEvCounts>1</docsDevEvCounts><docsDevEvLevel>Notice (6)</docsDevEvLevel><docsDevEvId>74010100</docsDevEvId><docsDevEvText>CM-STATUS message sent. Event Type Code: 24; Chan ID: 193 194;CM-VER=3.1;</docsDevEvText></tr><tr><docsDevEvIndex>2</docsDevEvIndex><docsDevEvFirstTime>2026-07-21, 06:02:00</docsDevEvFirstTime><docsDevEvLastTime>2026-07-21, 14:58:35</docsDevEvLastTime><docsDevEvCounts>2</docsDevEvCounts><docsDevEvLevel>Critical (3)</docsDevEvLevel><docsDevEvId>82000500</docsDevEvId><docsDevEvText>Started Unicast Maintenance Ranging - No Response received - T3 time-out;CM-VER=3.1;</docsDevEvText></tr></docsDevEventTable>';
            return xmlFormat;
        }
        function BodyInit() { drawTableFromXML('eventlog_table', InitTagValue(), onAddRowCB); }
    </script></head><body></body></html>
    """

    def test_parse_event_log_cm1000(self):
        """ Test parsing of the Netgear CM1000v2 event log JS string """

        events = netgear_cm1000.parse_event_log(self.CM1000_EVENT_LOG_HTML)

        self.assertEqual(len(events), 2)

        first = events[0]
        self.assertEqual(first['index'], '1')
        self.assertEqual(first['first_time'], '2026-07-22, 03:32:16')
        self.assertEqual(first['counts'], '1')
        self.assertEqual(first['level'], 'Notice (6)')
        self.assertEqual(first['level_name'], 'Notice')
        self.assertEqual(first['priority'], '6')
        self.assertEqual(first['event_id'], '74010100')
        self.assertIn('CM-STATUS message sent', first['text'])

        # The Critical T3-timeout event is captured with its level split out.
        critical = events[1]
        self.assertEqual(critical['level_name'], 'Critical')
        self.assertEqual(critical['priority'], '3')
        self.assertIn('T3 time-out', critical['text'])
        self.assertEqual(critical['counts'], '2')

    def test_parse_event_log_cm1000_missing(self):
        """ A page without the event log string yields an empty list, not an error """
        self.assertEqual(netgear_cm1000.parse_event_log('<html><body>nope</body></html>'), [])

    # The CM1000v2 "you are currently logged in from another device" interstitial the
    # modem serves (with a 200) when a prior admin session is still held -- e.g. the
    # stale pre-outage session, which is exactly what stalled recovery.  The webToken
    # is rendered UNQUOTED, and the "Yes" button takes over the session.
    CM1000_MULTI_LOGIN_HTML = """
    <html><head></head><body>
      <form method="post" action="/goform/MultiLogin" name="MultiLogin">
        <p>You are currently logged in from another device. Do you want to log in?</p>
        <input type="hidden" name="Act" value="" />
        <input type="hidden" name="RetailSessionId" value="" />
        <input type="hidden" name="webToken" value=1785152279 />
        <button type="SUBMIT" value="yes" name="yes">Yes</button>
        <button type="SUBMIT" value="no" name="no">No</button>
      </form>
    </body></html>
    """

    def test_is_multi_login_page(self):
        """ The multi-login interstitial is detected; the real pages are not """
        self.assertTrue(netgear_cm1000.is_multi_login_page(self.CM1000_MULTI_LOGIN_HTML))
        # A normal status page and the login form are not multi-login interstitials.
        self.assertFalse(netgear_cm1000.is_multi_login_page(self.CM1000_DOCSIS_STATUS_HTML))
        self.assertFalse(netgear_cm1000.is_multi_login_page('<form action="/goform/GenieLogin">'))
        self.assertFalse(netgear_cm1000.is_multi_login_page(''))
        self.assertFalse(netgear_cm1000.is_multi_login_page(None))

    def test_get_web_token_multi_login(self):
        """ The unquoted webToken is scraped from the multi-login interstitial """
        self.assertEqual(netgear_cm1000.get_web_token(self.CM1000_MULTI_LOGIN_HTML), '1785152279')

    def test_hidden_form_fields_multi_login(self):
        """ The takeover payload is built from the interstitial's real hidden inputs
            (Act / RetailSessionId / webToken), not guessed empties, so the modem sees
            its own session identifiers.  webToken is unquoted and must still be caught.
        """
        fields = netgear_cm1000._hidden_form_fields(self.CM1000_MULTI_LOGIN_HTML)
        self.assertEqual(fields.get('webToken'), '1785152279')
        self.assertIn('Act', fields)
        self.assertIn('RetailSessionId', fields)
        # The <button> "yes"/"no" controls are not <input>s, so they are not harvested
        # here -- login() adds yes=yes explicitly.
        self.assertNotIn('no', fields)

    def test_send_to_file(self):
        """ The file destination writes InfluxDB-style points as JSON Lines """
        stats = {
            'downstream': [{'channel_id': '20', 'frequency': '501000000', 'power': '-2.4',
                            'snr': '40.6', 'corrected': '1', 'uncorrectables': '0'}],
            'upstream': [{'channel_id': '1', 'frequency': '16400000', 'power': '49.3'}],
        }
        out = tempfile.NamedTemporaryFile(mode='r', delete=False)
        out.close()
        config = {'file_path': out.name}

        arris_stats.send_to_file(stats, config)

        with open(out.name) as handle:
            lines = [json.loads(line) for line in handle if line.strip()]

        self.assertEqual(len(lines), 2)
        measurements = {line['measurement'] for line in lines}
        self.assertEqual(measurements, {'downstream_statistics', 'upstream_statistics'})

        down = next(line for line in lines if line['measurement'] == 'downstream_statistics')
        self.assertEqual(down['tags']['channel_id'], 20)
        self.assertEqual(down['fields']['power'], -2.4)
        self.assertEqual(down['fields']['frequency'], 501000000)

    def test_send_heartbeat_disabled(self):
        """ send_heartbeat is a no-op (no network) when heartbeat_url is unset """
        # Should simply return without raising; None means the feature is off.
        self.assertIsNone(arris_stats.send_heartbeat({'heartbeat_url': None}))
        self.assertIsNone(arris_stats.send_heartbeat({'heartbeat_url': ''}))

    def test_config_file(self):
        """ Ensure config.ini.example lists exactly the same keys as default_config.

            config.ini.example is a filled-in template (real modem_url, modem_model,
            sleep_interval, a modem_password placeholder, etc.), so its VALUES may
            legitimately differ from the code defaults -- we only guard against the set
            of settings drifting out of sync when a key is added or removed.
        """
        default_config = self.default_config.copy()
        path = 'src/config.ini.example'
        with open(path, "r") as configfile:
            config_contents = configfile.read().splitlines()
        for line in config_contents:
            if not line.strip() or line.strip().startswith('#'):
                continue
            param = line.split('=')[0].strip()
            self.assertIn(param, default_config)  # key in the example must exist in default_config
            del default_config[param]  # Delete it once found so we can identify missing params

        empty_dict = {}
        self.assertEqual(default_config, empty_dict)  # every default_config key must appear in the example


if __name__ == '__main__':
    unittest.main()
