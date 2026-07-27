import os
import re
import unittest
import tempfile
import src.godaddy_ddns as godaddy_ddns


class TestGoDaddyDDNS(unittest.TestCase):

    # Required params and their defaults that we need to get from the config file or ENV
    default_config = {
        'godaddy_ddns_debug': False,
        'sleep_interval': 3600,
        'ip_lookup_urls': 'https://api.ipify.org,https://checkip.amazonaws.com,https://ifconfig.me/ip',
        'ip_lookup_timeout': 10,
        'godaddy_api_url': 'https://api.godaddy.com',
        'godaddy_api_token': None,
        'godaddy_api_key': None,
        'godaddy_api_secret': None,
        'godaddy_domain': None,
        'godaddy_record_name': '@',
        'godaddy_record_type': 'A',
        'godaddy_record_ttl': 3600,
        'godaddy_api_timeout': 15,
        'exit_on_error': False,
        'sleep_before_exit': True,
    }

    def test_get_config(self):
        """ Test godaddy_ddns.get_config() """
        default_config = self.default_config.copy()

        # Get the config without a config file or any ENV vars set, we should get the same dict as above
        config = godaddy_ddns.get_config()
        for param in default_config:
            self.assertEqual(config[param], default_config[param])

        # Now test a config file
        config_file = tempfile.NamedTemporaryFile(mode='w', delete=False)
        for param in default_config:
            line = "%s = %s\n" % (param, default_config[param])
            config_file.write(line)
        config_file.close()

        config = godaddy_ddns.get_config(config_file.name)
        for param in default_config:
            self.assertEqual(config[param], default_config[param])

    def test_dockerfile(self):
        """ Ensure the docker file has the same hard coded ENV defaults """
        default_config = self.default_config.copy()
        path = 'Dockerfile.godaddy_ddns'
        with open(path, "r") as dockerfile:
            dockerfile_contents = dockerfile.read().splitlines()

        # We need to search each line until we find the ENV line, then find the end of the list of ENV variables
        env_lines = []
        first = None
        for line in dockerfile_contents:

            # Find the first line
            if not first and re.match(r'^ENV \S+ \S+$', line):
                # ENV godaddy_ddns_debug=False \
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
            value = line.split('=', 1)[1]
            self.assertEqual(str(default_config[param]), value)  # Param is in Dockerfile but not default_config, or default values do not match
            del default_config[param]  # Delete it once found so we can identify missing params

        empty_dict = {}
        self.assertEqual(default_config, empty_dict)  # default_config should be empty, if not then the Dockerfile is missing params

    def test_config_file(self):
        """ Ensure the config file has the same hard coded defaults as default_config """

        default_config = self.default_config.copy()
        path = 'src/godaddy_ddns_config.ini'
        with open(path, "r") as configfile:
            config_contents = configfile.read().splitlines()
        for line in config_contents:
            param = line.split(' = ')[0]
            value = line.split(' = ')[1]
            self.assertEqual(str(default_config[param]), value)  # Param is in config file but not default_config, or default values do not match
            del default_config[param]  # Delete it once found so we can identify missing params

        empty_dict = {}
        self.assertEqual(default_config, empty_dict)  # default_config should be empty, if not then the config file is missing params

    def test_is_valid_ipv4(self):
        """ Test the IPv4 sanity checker """
        for good in ['1.2.3.4', '0.0.0.0', '255.255.255.255', '192.168.100.1', '8.8.8.8']:
            self.assertTrue(godaddy_ddns.is_valid_ipv4(good), '%s should be valid' % good)

        for bad in ['', None, '1.2.3', '1.2.3.4.5', '256.1.1.1', '1.2.3.256',
                    'abc', '1.2.3.a', '01.2.3.4', ' 1.2.3.4', '2001:db8::1']:
            self.assertFalse(godaddy_ddns.is_valid_ipv4(bad), '%s should be invalid' % str(bad))

    def test_build_fqdn(self):
        """ Test the human readable record name builder """
        config = self.default_config.copy()
        config['godaddy_domain'] = 'example.com'

        config['godaddy_record_name'] = '@'
        self.assertEqual(godaddy_ddns.build_fqdn(config), 'example.com')

        config['godaddy_record_name'] = 'home'
        self.assertEqual(godaddy_ddns.build_fqdn(config), 'home.example.com')

    def test_godaddy_record_url(self):
        """ Test the GoDaddy record API url builder """
        config = self.default_config.copy()
        config['godaddy_domain'] = 'example.com'
        config['godaddy_record_name'] = 'home'
        config['godaddy_record_type'] = 'A'
        self.assertEqual(
            godaddy_ddns.godaddy_record_url(config),
            'https://api.godaddy.com/v1/domains/example.com/records/A/home',
        )


    def test_godaddy_headers_auth(self):
        """ Prefer a PAT (Bearer), fall back to sso-key key/secret """
        # Personal access token -> Bearer
        config = self.default_config.copy()
        config['godaddy_api_token'] = 'my_pat_token'
        config['godaddy_api_key'] = 'key'
        config['godaddy_api_secret'] = 'secret'
        headers = godaddy_ddns.godaddy_headers(config)
        self.assertEqual(headers['Authorization'], 'Bearer my_pat_token')

        # No token, key + secret -> sso-key
        config = self.default_config.copy()
        config['godaddy_api_key'] = 'key'
        config['godaddy_api_secret'] = 'secret'
        headers = godaddy_ddns.godaddy_headers(config)
        self.assertEqual(headers['Authorization'], 'sso-key key:secret')

    def test_validate_config(self):
        """ A PAT alone, or a key + secret pair, is sufficient; domain is required """
        # Token alone is enough
        config = self.default_config.copy()
        config['godaddy_domain'] = 'example.com'
        config['godaddy_api_token'] = 'my_pat_token'
        godaddy_ddns.validate_config(config)  # should not raise/exit

        # key + secret is enough
        config = self.default_config.copy()
        config['godaddy_domain'] = 'example.com'
        config['godaddy_api_key'] = 'key'
        config['godaddy_api_secret'] = 'secret'
        godaddy_ddns.validate_config(config)  # should not raise/exit

        # No credentials at all -> exit
        config = self.default_config.copy()
        config['godaddy_domain'] = 'example.com'
        with self.assertRaises(SystemExit):
            godaddy_ddns.validate_config(config)

        # No domain -> exit
        config = self.default_config.copy()
        config['godaddy_api_token'] = 'my_pat_token'
        with self.assertRaises(SystemExit):
            godaddy_ddns.validate_config(config)


if __name__ == '__main__':
    unittest.main()
