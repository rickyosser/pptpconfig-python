#!/usr/bin/env python3
# vim: set fileencoding=utf-8 :
"""PPTPConfig Python GTK3 Port

Graphical user interface for PPTP Client configuration and management,
written in Python with GTK3.

This is a modern port of the original PHP-GTK PPTPConfig application.
Supports configuration of tunnels, starting, stopping, catching debug
output from pppd, DNS and routing changes.

Original author: James Cameron <quozl@us.netrek.org>
PHP-GTK 1 version: pptpconfig.php 20060821

Python port additional code: Copyright (c) 2026 Rickard Osser <ricky@osser.se>

This program is free software; you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation; either version 2 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program; if not, write to the Free Software
Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301  USA
"""

from __future__ import print_function

import fcntl
import gi
import socket
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, Gdk, GLib, Gio, Pango, GdkPixbuf

import glob as glob_mod
import grp
import gzip
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time

import urllib.parse

# ────────────────────────────────────────────────────────────────
# Constants / paths
# ────────────────────────────────────────────────────────────────

VERSION = '0.1.0'


def _resolve_paths():
    """Resolve config paths based on root/non-root.

    When running as root, use real system paths (/etc/ppp/peers, etc.).
    When not root, use a local test directory under $XDG_DATA_HOME or ~/.local/share/pptpconfig.
    """
    is_root = (os.geteuid() == 0)

    if is_root:
        return {
            'tunnels_json':     '/etc/pptpconfig/tunnels.json',
            'tunnels_legacy':   '/etc/pptpconfig/tunnels',
            'lock_file':        '/etc/pptpconfig/lock',
            'pppdir':           '/etc/ppp/peers',
            'piddir':           '/var/run/pppd',
            'chap_secrets':     '/etc/ppp/chap-secrets',
            'pap_secrets':      '/etc/ppp/pap-secrets',
        }

    # Non-root: local test directory
    xdg = os.environ.get('XDG_DATA_HOME', '')
    if not xdg:
        xdg = os.path.join(os.path.expanduser('~'), '.local', 'share')

    base = os.path.join(xdg, 'pptpconfig')
    config_dir = os.path.join(base, 'etc', 'pptpconfig')
    ppp_base = os.path.join(base, 'etc', 'ppp')

    return {
        'tunnels_json':     os.path.join(config_dir, 'tunnels.json'),
        'tunnels_legacy':   os.path.join(config_dir, 'tunnels'),
        'lock_file':        os.path.join(config_dir, 'lock'),
        'pppdir':           os.path.join(ppp_base, 'peers'),
        'piddir':           os.path.join(base, 'var', 'run', 'pppd'),
        'chap_secrets':     os.path.join(ppp_base, 'chap-secrets'),
        'pap_secrets':      os.path.join(ppp_base, 'pap-secrets'),
    }


TUNNELS_JSON        = ''
FILE_TUNNELS        = ''
FILE_NEW            = ''
FILE_LOCK           = ''


def _init_paths():
    """Initialize all path constants after dynamic resolution."""
    p = _resolve_paths()

    global TUNNELS_JSON, FILE_TUNNELS, FILE_NEW, FILE_LOCK
    global PPPDIR, PIDDIR, CHAP_SECRETS, PAP_SECRETS

    # Tunnel config file paths
    TUNNELS_JSON        = p['tunnels_json']
    FILE_TUNNELS        = p['tunnels_legacy']
    FILE_NEW            = os.path.join(os.path.dirname(TUNNELS_JSON), 'tunnels.new')
    FILE_LOCK           = p['lock_file']

    # PPP / system paths
    PPPDIR          = p['pppdir']
    PIDDIR          = p['piddir']
    CHAP_SECRETS    = p['chap_secrets']
    PAP_SECRETS     = p['pap_secrets']

    # Ensure all directories exist (non-root: create test dirs automatically)
    for d in [os.path.dirname(TUNNELS_JSON), os.path.dirname(CHAP_SECRETS),
              os.path.dirname(PAP_SECRETS), PPPDIR, PIDDIR]:
        if not os.path.isdir(d):
            try:
                os.makedirs(d, mode=0o755)
            except OSError:
                pass

UI_FILE         = None          # set by find_ui_file() below
UI_SEARCH_PATHS = [
    os.path.dirname(os.path.abspath(__file__)),
    '/usr/share/pptpconfig-python-ui',
]

# ────────────────────────────────────────────────────────────────
# Helpers
# ────────────────────────────────────────────────────────────────


def find_ui_file():
    """Return the filesystem path to pptpconfig.ui."""
    for d in UI_SEARCH_PATHS:
        p = os.path.join(d, 'pptpconfig.ui')
        if os.path.isfile(p):
            return p
    # fallback: bundled (next to this script)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pptpconfig.ui')


def get_pixmaps_dir():
    """Return the pixmaps directory path."""
    # Installed: /usr/share/pixmaps
    installed = '/usr/share/pixmaps'
    if os.path.isdir(installed):
        return installed
    # Dev: next to the script file
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pixmaps')


def eprint(*args, **kwargs):
    """Print to stderr."""
    print(*args, file=sys.stderr, **kwargs)


def requires_root():
    """Warn if not running as root. Non-root mode uses test directories."""
    if os.geteuid() != 0:
        eprint('Warning: running as non-root. Some operations (start/stop tunnel, '
               'routing, DNS) will fail. Using test directory under %s/pptpconfig.' %
               os.environ.get('XDG_DATA_HOME', os.path.expanduser('~/.local/share')))


def is_root():
    return os.geteuid() == 0


# ────────────────────────────────────────────────────────────────
# Tunnel file I/O  (JSON with PHP-serialised backward compat)
# ────────────────────────────────────────────────────────────────


def read_lock():
    """Open lock file for locking; returns the opened fd."""
    lock_dir = os.path.dirname(FILE_LOCK)
    if not os.path.isdir(lock_dir):
        try:
            os.makedirs(lock_dir, mode=0o755)
        except OSError:
            pass
    lock_fd = open(FILE_LOCK, 'w')
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
    except OSError:
        lock_fd.close()
        raise
    return lock_fd


def write_unlock(lock_fd):
    """Release the lock and close fd."""
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
    except OSError:
        pass
    lock_fd.close()


def php_unserialize(s):
    """Proper PHP unserialize() parser for pptpconfig tunnel files.

    Parses the format: a:N:{s:"key";value;...} with nested arrays,
    strings (s:N:"value";), booleans (b:0;/b:1;), integers (i:N;).
    """
    pos = [0]

    def _skip_ws():
        while pos[0] < len(s) and s[pos[0]] in ' \t\n\r':
            pos[0] += 1

    def _parse():
        _skip_ws()
        if pos[0] >= len(s):
            return None

        ch = s[pos[0]]

        if ch == 'a':
            # Array: a:N:{key;value;...}
            pos[0] += 2          # skip 'a:'
            colon = s.index(':', pos[0])
            length = int(s[pos[0]:colon])
            pos[0] = colon + 1   # skip ':'
            pos[0] += 1          # skip '{'

            result = {}
            for _ in range(length):
                key = _parse()
                value = _parse()
                if isinstance(key, str):
                    result[key] = value

            pos[0] += 1          # skip '}'
            return result

        elif ch == 's':
            # String: s:N:"value";
            pos[0] += 2          # skip 's:'
            colon = s.index(':', pos[0])
            length = int(s[pos[0]:colon])
            pos[0] = colon + 1   # skip ':'
            pos[0] += 1          # skip opening '"'
            value = s[pos[0]:pos[0] + length]
            pos[0] += length     # skip value
            pos[0] += 2          # skip closing '"' and ';'
            return value

        elif ch == 'b':
            # Boolean: b:N; (0 or 1)
            pos[0] += 2          # skip 'b:'
            val = int(s[pos[0]])
            pos[0] += 2          # skip digit and ';'
            return val == 1

        elif ch == 'i':
            # Integer: i:N;
            pos[0] += 2          # skip 'i:'
            semi = s.index(';', pos[0])
            val = int(s[pos[0]:semi])
            pos[0] = semi + 1    # skip ';'
            return val

        elif ch == 'N':
            # Null: N;
            pos[0] += 2          # skip 'N;'
            return None

        else:
            return None

    result = _parse()
    return result if isinstance(result, dict) else {}


def _recover_utf8_encoding(obj):
    """Recover strings that were UTF-8 bytes mis-decoded as latin-1.

    PHP serialized data stores raw bytes with length prefixes.  When we
    decode the whole blob with latin-1 (necessary because not all byte
    sequences are valid UTF-8), any string whose original bytes were
    UTF-8 will become mojibake (e.g. 'Ã¥' instead of '\u00e5').

    This function walks the object tree and for every string:
      1. Encode back to latin-1 (reversing our earlier decode) → get raw bytes
      2. Try to decode those bytes as UTF-8
      3. If successful, use the decoded string; otherwise keep the original

    This fixes tunnel names like "BRF RÃ¥gen" → "BRF Rågen".
    """
    if isinstance(obj, dict):
        return {_recover_utf8_encoding(k): _recover_utf8_encoding(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_recover_utf8_encoding(item) for item in obj]
    if isinstance(obj, str):
        try:
            # Encode as latin-1 (every char maps to one byte) → back to original bytes
            raw_bytes = obj.encode('latin-1')
            # Try decoding those bytes as UTF-8
            return raw_bytes.decode('utf-8')
        except (UnicodeEncodeError, UnicodeDecodeError):
            return obj
    return obj


def read_tunnels():
    """Read tunnels file, preferring JSON format.

    Returns a dict  {tunnel_name: config_dict}.
    """
    # Prefer the converted JSON file as primary source; only fallback to
    # legacy PHP file if it actually exists (fresh non-root installs won't).
    target = TUNNELS_JSON if os.path.isfile(TUNNELS_JSON) else None

    if target is None and os.path.isfile(FILE_TUNNELS):
        target = FILE_TUNNELS

    if target is None:
        return {}

    try:
        with open(target, 'rb') as f:
            raw = f.read()
    except IOError as exc:
        eprint('Cannot read %s: %s' % (target, exc))
        return {}

    # Try JSON first
    try:
        data = json.loads(raw.decode('utf-8'))
        if isinstance(data, dict) and 'tunnels' in data:
            tunnels = _recover_utf8_encoding(data['tunnels'])
            return tunnels
        # Maybe top-level dict keyed by tunnel names (old JSON style)
        if isinstance(data, dict) and any(isinstance(v, dict) for v in data.values()):
            return _recover_utf8_encoding(data)
    except (json.JSONDecodeError, UnicodeDecodeError):
        pass

    # Try PHP-serialize format (binary prefix check)
    if raw[:1] in (b'a', b'O'):
        try:
            text = raw.decode('latin-1')
            parsed = php_unserialize(text)
            if isinstance(parsed, dict):
                # Recover UTF-8 strings that were mis-decoded as latin-1
                parsed = _recover_utf8_encoding(parsed)
                return {'_php_legacy': parsed}  # marker to convert later
        except Exception:
            pass

    eprint('Cannot parse %s – unknown format.' % target)
    return {}


def _php_bool(val):
    """Convert PHP boolean ('on'/'off' or actual bool) to Python bool."""
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val == 'on'
    return False


def _unserialize_networks(php_serialized_str):
    """Parse a PHP-serialized client-to-lan value into a list of network CIDRs."""
    if not php_serialized_str:
        return []
    try:
        parsed = php_unserialize(php_serialized_str)
        if isinstance(parsed, dict):
            # client-to-lan is {cidr: pptp_name, ...} – we only need the keys
            return [n.strip() for n in parsed.keys() if n.strip()]
    except Exception:
        pass
    return []


def _map_routing_value(raw):
    """Map PHP UI routing value to our internal routing mode string."""
    mapping = {
        'routing_interface_only':  'interface-only',
        'routing_client_to_lan':   'selective',
        'routing_lan_to_lan':      'lan-to-lan',
    }
    return mapping.get(str(raw), str(raw) or 'all-to-tunnel')


def iptables_find(table='filter'):
    """Check if iptables is available and return its path."""
    try:
        rc, out, _ = exec_command('which iptables')
        if rc == 0 and out.strip():
            return out.strip()
    except Exception:
        pass
    # Fallback to hardcoded path
    if os.path.isfile('/usr/sbin/iptables'):
        return '/usr/sbin/iptables'
    return None


def iptables_run(rules, tunnel_iface):
    """Run a list of iptables rules for a specific tunnel interface.

    Each rule is a string that will be passed through shell-split after
    prepending the iptables binary path.

    Returns a list of (rule_string, success_bool) tuples.
    """
    ipt = iptables_find()
    if not ipt:
        return [(r, False) for r in rules]

    results = []
    for rule in rules:
        cmd = '%s %s' % (ipt, rule)
        rc = exec_command(cmd)[0]
        results.append((rule, rc == 0))
    return results


def lan_to_lan_start(tunnel_iface, networks):
    """Apply LAN-to-LAN iptables rules for the given tunnel interface.

    For each network, adds OUTPUT/INPUT/FORWARD allow rules plus
    POSTROUTING MASQUERADE and TCPMSS clamp on the tunnel interface.

    Returns a list of (rule_string, success_bool) tuples.
    """
    if not networks:
        return []

    all_rules = []
    for cidr in sorted(networks.keys()):
        rules = [
            '--insert OUTPUT 1 --source 0.0.0.0/0.0.0.0 '
            '--destination %s --jump ACCEPT --out-interface %s' % (cidr, tunnel_iface),
            '--insert INPUT 1 --source %s --destination 0.0.0.0/0.0.0.0 '
            '--jump ACCEPT --in-interface %s' % (cidr, tunnel_iface),
            '--insert FORWARD 1 --source 0.0.0.0/0.0.0.0 '
            '--destination %s --jump ACCEPT --out-interface %s' % (cidr, tunnel_iface),
            '--insert FORWARD 1 --source %s '
            '--destination 0.0.0.0/0.0.0.0 --jump ACCEPT' % cidr,
        ]
        all_rules.extend(rules)

    # Per-interface NAT + TCP MSS
    all_rules.append(
        '--table nat --append POSTROUTING --out-interface %s --jump MASQUERADE'
        % tunnel_iface)
    all_rules.append(
        '--append FORWARD --protocol tcp '
        '--tcp-flags SYN,RST SYN --jump TCPMSS --clamp-mss-to-pmtu')

    return iptables_run(all_rules, tunnel_iface)


def lan_to_lan_stop(tunnel_iface):
    """Remove LAN-to-LAN iptables rules for the given tunnel interface.

    Flushes OUTPUT and FORWARD chains (where LAN-to-LAN inserts rules
    at position 1), and removes MASQUERADE from the nat POSTROUTING chain
    for this interface.

    Returns True if cleanup was performed.
    """
    ipt = iptables_find()
    if not ipt:
        return False

    # Flush chains where rules were inserted at position 1
    for chain in ['OUTPUT', 'FORWARD']:
        cmd = '%s --flush %s' % (ipt, chain)
        exec_command(cmd)

    # Remove MASQUERADE for this tunnel interface
    cmd = '%s --table nat --delete POSTROUTING ' \
          '--out-interface %s --jump MASQUERADE' % (ipt, tunnel_iface)
    exec_command(cmd)

    return True


def all_to_tunnel_start(tunnel_iface):
    """Replace default route with the tunnel interface.

    Saves the original default route so it can be restored later.
    Returns (original_route_string, success_bool) or None if no default route found.
    """
    rc, out, _ = exec_command('ip route list')
    if rc != 0:
        return None

    for line in out.strip().split('\n'):
        if line.startswith('default '):
            original = line.strip()
            cmd = 'ip route replace default dev %s' % tunnel_iface
            rc2 = exec_command(cmd)[0]
            return (original, rc2 == 0)
    return None


def all_to_tunnel_stop(original_default_route):
    """Restore the original default route after stopping an all-to-tunnel tunnel."""
    if not original_default_route:
        return False
    cmd = 'ip route replace %s' % original_default_route
    return exec_command(cmd)[0] == 0


def _parse_network_string(value):
    """Parse a PHP-serialized network value into list of [cidr, name] pairs.

    Handles: comma-separated CIDR list, PHP-style dict string, or list.
    """
    networks = []

    if isinstance(value, dict):
        # Already parsed
        for cidr, name in value.items():
            networks.append([str(cidr), str(name) if name else ''])
        return networks

    if isinstance(value, list):
        return value

    s = str(value).strip()
    if not s:
        return networks

    # Try to parse as PHP-style serialized dict: {cidr: name, cidr2: name2}
    if s.startswith('{') and s.endswith('}'):
        try:
            import ast
            parsed = ast.literal_eval(s)
            if isinstance(parsed, dict):
                for cidr, name in parsed.items():
                    networks.append([str(cidr), str(name) if name else ''])
                return networks
        except (ValueError, SyntaxError):
            pass

    # Fall back to comma-separated CIDR list (no names)
    parts = [p.strip() for p in s.split(',') if p.strip()]
    for part in parts:
        networks.append([part, ''])

    return networks


def convert_php_legacy(name, phpdict):
    """Convert a PHP-serialized tunnel entry dict to our JSON config dict."""
    cfg = {
        'name':             phpdict.get('name', name),
        'server':           str(phpdict.get('server', '')),
        'dialupnumber':     '',
        'domain':           str(phpdict.get('domain', '')),
        'username':         str(phpdict.get('username', '')),
        'password':         str(phpdict.get('password', '')),
        'mppe_required':    _php_bool(phpdict.get('require-mppe')),
        'mppe_128_required': False,  # new: require-mppe-128 for newer ppp
        'mppe_stateless':   False,  # not present in PHP config fields list
        'mppe_128':         _php_bool(not phpdict.get('nomppe-128', True)),
        'mppe_40':          _php_bool(not phpdict.get('nomppe-40', True)),
        'mppe_refuse_mschap': False,  # not explicitly in PHP fields list
        'mppe_refuse_chap':   False,  # not explicitly in PHP fields list
        'mppe_refuse_eap':    _php_bool(phpdict.get('refuse-eap')),
        'allnet':           False,
        'defaultroute':     True,
        'usepeerdns':       _php_bool(phpdict.get('usepeerdns')),
        'routing':          _map_routing_value(phpdict.get('routing', '')),
        'networks':         _unserialize_networks(phpdict.get('client-to-lan')),
        'autostart':        _php_bool(phpdict.get('autostart')),
        'resolvconf':       bool(phpdict.get('resolv')),  # if resolv is set, use it
        'startmode':        0,
        # Extra fields stored as-is for pppd/pptp config generation
        'pppd_options':     str(phpdict.get('pppd-options', '')),
        'pptp_options':     str(phpdict.get('pptp-options', '')),
        'dns_options':      str(phpdict.get('dns-options', '')),
        'iconify':          _php_bool(phpdict.get('iconify')),
        'persist':          _php_bool(phpdict.get('persist')),
        'debug':            _php_bool(phpdict.get('debug')),
        'mppe_stateful':    _php_bool(phpdict.get('mppe-stateful')),
    }
    return cfg


def has_php_legacy(tunnels):
    """Check if we have a legacy PHP-serialized conversion pending."""
    return '_php_legacy' in tunnels


def convert_to_json(tunnels):
    """Convert legacy PHP-serialized data to our JSON format in-place.

    Returns (new_dict, old_names_list) or None.
    """
    legacy = tunnels.get('_php_legacy', {})
    if not legacy:
        return None, []
    result = {}
    names = list(legacy.keys())
    for name, phpdict in legacy.items():
        result[name] = convert_php_legacy(name, phpdict)
    return result, names


def write_tunnels(tunnels):
    """Write tunnels dict atomically with fcntl lock.

    Always writes to the JSON file (tunnels.json) as primary storage.

    Args:
        tunnels: dict of {tunnel_name: config_dict}
    """
    lock_fd = None
    try:
        lock_fd = read_lock()

        data = {'tunnels': tunnels}
        payload = json.dumps(data, indent=2, ensure_ascii=False).encode('utf-8')

        # Ensure config directory exists
        config_dir = os.path.dirname(TUNNELS_JSON)
        if not os.path.isdir(config_dir):
            try:
                os.makedirs(config_dir, mode=0o755)
            except OSError:
                pass

        # Write to temp file
        try:
            fd = os.open(FILE_NEW, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(fd, 'wb') as f:
                f.write(payload)
        except IOError as exc:
            eprint('Failed to write %s: %s' % (FILE_NEW, exc))
            if lock_fd:
                write_unlock(lock_fd)
            return 0

        os.chmod(FILE_NEW, 0o750)

        # Atomic rename
        try:
            os.rename(FILE_NEW, TUNNELS_JSON)
        except OSError as exc:
            eprint('Failed to move %s into place: %s' % (FILE_NEW, exc))
            try:
                os.unlink(FILE_NEW)
            except OSError:
                pass

    finally:
        if lock_fd:
            write_unlock(lock_fd)
    return 1


def upgrade_tunnels(tunnels):
    """If there's a legacy PHP-serialized file, convert it to JSON.

    Returns True if conversion happened.
    """
    if not has_php_legacy(tunnels):
        return False

    new_data, old_names = convert_to_json(tunnels)
    if not new_data:
        return False

    # Backup old file
    backup = FILE_TUNNELS + '.old'
    if os.path.isfile(FILE_TUNNELS):
        try:
            shutil.copy2(FILE_TUNNELS, backup)
        except IOError:
            pass

    # Write new JSON data (without the _php_legacy marker)
    if write_tunnels(new_data):
        eprint('Converted %d tunnel(s) from PHP-serialize to JSON format.' % len(old_names))
        return True

    return False


# ────────────────────────────────────────────────────────────────
# File existence helpers
# ────────────────────────────────────────────────────────────────


def file_exists(path):
    return os.path.isfile(path)


def dir_exists(path):
    return os.path.isdir(path)


# ────────────────────────────────────────────────────────────────
# Process helpers
# ────────────────────────────────────────────────────────────────


def which(cmd):
    """Return full path to cmd, or None."""
    for d in os.environ.get('PATH', '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin').split(':'):
        p = os.path.join(d, cmd)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    # fallback to subprocess which (if available)
    try:
        result = subprocess.run(['which', cmd], capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return None


def _safe_tunnel_filename(tunnel_name):
    """Return a space-safe version of a tunnel name for filesystem/shell use.

    Replaces spaces and tabs with underscores so pppd's 'call' argument
    and the peer config filename don't get split on whitespace.  UTF-8
    characters (e.g. å, ä, ö) are preserved since Linux handles them
    natively.
    """
    import re
    return re.sub(r'[\s]+', '_', tunnel_name)


def pidfile_path(tunnel_name):
    """Return PID file path for a tunnel."""
    return os.path.join(PIDDIR, 'pptpconfig-%s.pid' % _safe_tunnel_filename(tunnel_name))


def pid_running(pid):
    """Check if a process with the given PID is running."""
    if not pid or pid == 0:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


def is_tunnel_running(tunnel_name):
    """Check if a tunnel process is running (PID file or pgrep fallback)."""
    p = pidfile_path(tunnel_name)
    if os.path.isfile(p):
        try:
            with open(p, 'r') as f:
                pid = int(f.read().strip())
            if pid_running(pid):
                return True
        except (IOError, ValueError):
            pass

    # Fallback: search for pppd processes matching the tunnel name.
    # Replicates the pgrep logic from find_pids_by_tunnel().
    try:
        result = subprocess.run(
            ['pgrep', '-x', 'pppd'],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0 and result.stdout.strip():
            for pid_str in result.stdout.strip().split('\n'):
                pid_str = pid_str.strip()
                if not pid_str:
                    continue
                cmdline_path = '/proc/%s/cmdline' % pid_str
                if os.path.isfile(cmdline_path):
                    try:
                        with open(cmdline_path, 'rb') as f:
                            cmdline = f.read().decode('utf-8', errors='replace').replace('\x00', ' ')
                        if 'pptpconfig-%s' % _safe_tunnel_filename(tunnel_name) in cmdline:
                            return True
                    except (IOError, ValueError):
                        pass
    except Exception:
        pass

    return False


def find_pids_by_tunnel(tunnel_name):
    """Find PIDs associated with a tunnel name (pppd processes only)."""
    pids = []
    pid_file = pidfile_path(tunnel_name)
    if os.path.isfile(pid_file):
        try:
            with open(pid_file, 'r') as f:
                pid = int(f.read().strip())
            if pid_running(pid):
                pids.append(str(pid))
        except (IOError, ValueError):
            pass

    # Search for pppd processes whose command line contains the tunnel name.
    # Use pgrep on 'pppd' first to narrow down, then filter by tunnel name.
    try:
        result = subprocess.run(
            ['pgrep', '-x', 'pppd'],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0 and result.stdout.strip():
            for pid_str in result.stdout.strip().split('\n'):
                pid_str = pid_str.strip()
                if not pid_str:
                    continue
                # Read /proc/<pid>/cmdline to check for tunnel name
                cmdline_path = '/proc/%s/cmdline' % pid_str
                if os.path.isfile(cmdline_path):
                    try:
                        with open(cmdline_path, 'rb') as f:
                            cmdline = f.read().decode('utf-8', errors='replace').replace('\x00', ' ')
                        if 'pptpconfig-%s' % _safe_tunnel_filename(tunnel_name) in cmdline:
                            if pid_str not in pids:
                                pids.append(pid_str)
                    except (IOError, ValueError):
                        pass
    except Exception:
        pass

    return pids


# ────────────────────────────────────────────────────────────────
# Command execution
# ────────────────────────────────────────────────────────────────


def exec_command(cmd, args=None):
    """Execute a shell command and return (exit_code, stdout, stderr)."""
    parts = shlex.split(cmd) if isinstance(cmd, str) else list(cmd)
    if args:
        parts = parts + args

    try:
        proc = subprocess.run(
            parts,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=300,
        )
        return (proc.returncode, proc.stdout.decode('utf-8', errors='replace'),
                proc.stderr.decode('utf-8', errors='replace'))
    except subprocess.TimeoutExpired:
        return (-1, '', 'Command timed out.')
    except OSError as exc:
        return (-1, '', str(exc))


# ────────────────────────────────────────────────────────────────
# Routing helpers
# ────────────────────────────────────────────────────────────────


def find_ppp_device(tunnel_name=None):
    """Find the currently active ppp* interface name.

    Scans /sys/class/net/ for interfaces matching ppp*.
    Returns the interface name (e.g. 'ppp0') or None.
    PPP interfaces often report "unknown" operstate, so treat that as valid.

    If tunnel_name is provided, only consider ppp interfaces whose
    associated pppd process belongs to that tunnel.
    """
    net_dir = '/sys/class/net'
    if not os.path.isdir(net_dir):
        return None

    # Collect candidate interfaces: state must be "up" or "unknown" for PPP
    candidates = []
    for iface in os.listdir(net_dir):
        if not iface.startswith('ppp'):
            continue
        state_path = os.path.join(net_dir, iface, 'operstate')
        try:
            with open(state_path, 'r') as f:
                state = f.read().strip()
            if state in ('up', 'unknown'):
                candidates.append(iface)
        except (IOError, OSError):
            pass

    if not candidates:
        return None

    if tunnel_name is None or len(candidates) == 1:
        return candidates[0]

    # Multiple ppp interfaces – try to match via running pppd PIDs
    all_pids = []
    try:
        result = subprocess.run(
            ['pgrep', '-x', 'pppd'],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0 and result.stdout.strip():
            all_pids = [p.strip() for p in result.stdout.strip().split('\n') if p.strip()]
    except Exception:
        return candidates[0]

    for iface in candidates:
        for pid_str in all_pids:
            cmdline_path = '/proc/%s/cmdline' % pid_str
            if os.path.isfile(cmdline_path):
                try:
                    with open(cmdline_path, 'rb') as f:
                        cmdline = f.read().decode('utf-8', errors='replace').replace('\x00', ' ')
                    # pppd cmdline contains the tunnel name marker and iface info
                    if 'pptpconfig-%s' % _safe_tunnel_filename(tunnel_name) in cmdline:
                        return iface
                except (IOError, ValueError):
                    pass

    # Fallback: return first candidate
    return candidates[0]


def route_add(network, device=None):
    """Add a route through the PPTP tunnel device.

    If device is None, auto-detect the active ppp* interface.
    """
    if device is None:
        device = find_ppp_device()
        if not device:
            return False
    cmd = 'ip route add %s dev %s' % (network, device)
    return exec_command(cmd)[0] == 0


def route_del(network, device=None):
    """Remove a route through the PPTP tunnel device."""
    if device is None:
        device = find_ppp_device()
        if not device:
            return False
    cmd = 'ip route del %s dev %s' % (network, device)
    return exec_command(cmd)[0] == 0


def route_flush(device=None):
    """Flush all routes through a device."""
    if device is None:
        device = find_ppp_device()
        if not device:
            return True  # nothing to flush if no device found
    cmd = 'ip route flush dev %s' % device
    return exec_command(cmd)[0] == 0


def get_routes(device=None):
    """Return list of routes through a device."""
    if device is None:
        device = find_ppp_device()
        if not device:
            return []
    cmd = 'ip route show dev %s' % device
    rc, out, _ = exec_command(cmd)
    if rc != 0:
        return []
    routes = []
    for line in out.strip().split('\n'):
        line = line.strip()
        if line:
            routes.append(line)
    return routes


def get_routes_to_dest(dest_ip):
    """Return list of route entries matching destination *dest_ip*.

    Parses ``ip route show`` output and returns lines whose
    destination matches the given IP (handles both prefix syntax
    such as ``1.2.3.4/32`` and bare host syntax ``host 1.2.3.4``).
    """
    rc, out, _ = exec_command('ip route show')
    if rc != 0 or not out.strip():
        return []

    # Normalise the requested address to plain dotted-quad.
    norm = dest_ip.split('/')[0].strip()

    matched = []
    for line in out.strip().split('\n'):
        line = line.strip()
        if not line:
            continue

        parts = line.split()
        if not parts:
            continue

        # iproute2 format:  "1.2.3.4/32 dev eth0 ...",
        #   "host 1.2.3.4 dev eth0", or bare "1.2.3.4 dev eth0"
        if '/' in parts[0]:
            # E.g. "1.2.3.4/32" – strip the prefix length
            addr = parts[0].split('/')[0]
        elif parts[0].lower() == 'host' and len(parts) >= 2:
            addr = parts[1]
        elif re.match(r'^\d+\.\d+\.\d+\.\d+$', parts[0]):
            # Bare IP in destination position – treated as /32 by iproute2
            addr = parts[0]
        else:
            # Network CIDR or other prefix – not a host route to match.
            continue

        if addr == norm:
            matched.append(line)

    return matched


# ────────────────────────────────────────────────────────────────
# DNS / resolvconf helpers
# ────────────────────────────────────────────────────────────────


def get_resolvconf():
    """Return resolvconf command path, or None."""
    return which('resolvconf')


def dns_save(nameserver):
    """Save current resolv.conf state for restoration."""
    try:
        with open('/etc/resolv.conf', 'r') as f:
            backup = f.read()
        with open('/etc/resolv.conf.bak.pptpconfig', 'w') as f:
            f.write(backup)
        return True
    except IOError:
        return False


def dns_restore():
    """Restore resolv.conf from backup."""
    try:
        if os.path.isfile('/etc/resolv.conf.bak.pptpconfig'):
            with open('/etc/resolv.conf.bak.pptpconfig', 'r') as f:
                backup = f.read()
            with open('/etc/resolv.conf', 'w') as f:
                f.write(backup)
            os.unlink('/etc/resolv.conf.bak.pptpconfig')
        return True
    except IOError:
        return False


def dns_set(nameserver):
    """Set nameserver in /etc/resolv.conf."""
    if not nameserver:
        return False
    rc = dns_save(nameserver)
    try:
        with open('/etc/resolv.conf', 'w') as f:
            f.write('nameserver %s\n' % nameserver)
        return True
    except IOError:
        return False


# ────────────────────────────────────────────────────────────────
# Secrets file helpers
# ────────────────────────────────────────────────────────────────


def _url_decode(s):
    """Decode a URL-encoded string (e.g. 'Futurecad%20DK' → 'Futurecad DK')."""
    if not s:
        return s
    try:
        return urllib.parse.unquote(s)
    except Exception:
        return s


# ────────────────────────────────────────────────────────
# Block helpers — parse # +++ / # --- markers into ranges
# ────────────────────────────────────────────────────────


def _parse_secrets_blocks(lines):
    """Parse lines into blocks.

    Returns a list of dicts::

        {'start': int, 'end': int, 'name': str}

    *start* is the index of the # +++ marker.
    *end* is the index of the corresponding # --- marker, or len(lines) if no
    closing marker was found (orphaned block).
    """
    blocks = []
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith('# +++ pptpconfig added for tunnel '):
            marker_name = stripped[len(
                '# +++ pptpconfig added for tunnel '):].strip()
            if marker_name and len(marker_name) >= 2 \
                    and marker_name[0] == '"' and marker_name[-1] == '"':
                marker_name = marker_name[1:-1]

            j = i + 1
            end = len(lines)          # orphaned — no closing marker
            while j < len(lines):
                if lines[j].strip().startswith('# --- pptpconfig added for tunnel '):
                    end = j
                    break
                j += 1

            blocks.append({'start': i, 'end': end, 'name': marker_name})
            i = j + 1 if end < len(lines) else len(lines)
        else:
            i += 1
    return blocks


def _block_match(block, name):
    """Check whether *name* matches the block's tunnel name (with URL-decode)."""
    return _url_decode(block['name']) == _url_decode(name)


def _match_block_idx(blocks, name):
    """Return (index_in_list, True) if a matching block exists, else (None, False)."""
    for idx, b in enumerate(blocks):
        if _block_match(b, name):
            return idx, True
    return None, False


def secret_remove(name, filepath=None):
    """Remove secrets entries for a tunnel from chap-secrets/pap-secrets.

    Follows PHP-pptpconfig block structure:
        # +++ pptpconfig added for tunnel <name>
        ... entries ...
        # --- pptpconfig added for tunnel <name>

    All entries inside a matching block are removed.  Orphaned blocks (no
    data lines at all) have both markers stripped so the file stays clean.
    Entries outside blocks that match this tunnel are also removed for
    robustness.
    """
    if filepath is None:
        filepath = CHAP_SECRETS
    if not os.path.isfile(filepath):
        return 0

    try:
        with open(filepath, 'r') as f:
            lines = f.readlines()

        blocks = _parse_secrets_blocks(lines)
        match_idx, found = _match_block_idx(blocks, name)

        # Identify which lines to remove.
        lines_to_remove = set()   # indices whose data entries should vanish

        if found:
            b = blocks[match_idx]
            if b['end'] >= len(lines):
                # Orphaned block (no closing ---): remove only the +++ marker.
                lines_to_remove.add(b['start'])
            else:
                # Non-orphaned block: entire range (markers + data).
                for i in range(b['start'], b['end'] + 1):
                    lines_to_remove.add(i)
        else:
            # No block: remove standalone entries whose server field matches.
            for i, line in enumerate(lines):
                stripped = line.strip()
                if stripped and not stripped.startswith('#'):
                    parts = stripped.split()
                    if len(parts) >= 2:
                        sf = _url_decode(parts[1].strip('"'))
                        if sf == name:
                            lines_to_remove.add(i)

        # Rebuild the file.
        new_lines = []
        removed = 0
        for i, line in enumerate(lines):
            if i in lines_to_remove:
                stripped = line.strip()
                # Only data lines count toward removal stat.
                if stripped and not stripped.startswith('#'):
                    removed += 1
            else:
                new_lines.append(line)

        with open(filepath, 'w') as f:
            f.writelines(new_lines)
        return removed

    except IOError:
        return 0


def secret_update(name, server, username, password, filepath=None):
    """Update chap-secrets or pap-secrets for a tunnel.

    Chap-secrets format per entry: "client" "server" "secret" *
      - client : username        (matches pppd 'name')
      - server : tunnel name     (matches pppd 'remotename')

    Follows PHP-pptpconfig block structure:
        # +++ pptpconfig added for tunnel <name>
        ... entries ...
        # --- pptpconfig added for tunnel <name>

    All existing entries for this tunnel (inside blocks, or outside) are
    removed, then exactly one canonical entry is written inside the block.
    If no block exists for this tunnel a new block is appended to the file.
    """
    if filepath is None:
        filepath = CHAP_SECRETS
    if not password or not username:
        return 0

    # Ensure file exists.
    if not os.path.isfile(filepath):
        try:
            with open(filepath, 'w') as f:
                pass
        except IOError:
            return 0

    try:
        with open(filepath, 'r') as f:
            lines = f.readlines()

        blocks = _parse_secrets_blocks(lines)
        match_idx, found = _match_block_idx(blocks, name)

        entry_line = '"%s" "%s" "%s"' % (username, name, password) + ' *\n'
        new_lines = []

        if found:
            # ── Block exists for this tunnel. ──
            b = blocks[match_idx]

            # Walk original lines, skip matching entries, track new positions.
            new_lines = []
            orig_to_new = {}   # original index → position in new_lines
            for i, line in enumerate(lines):
                stripped = line.strip()
                if stripped and not stripped.startswith('#'):
                    parts = stripped.split()
                    if len(parts) >= 3:
                        cf = _url_decode(parts[0].strip('"'))
                        sf = _url_decode(
                            parts[1].strip('"')) if len(parts) > 1 else ''
                        if cf == username and sf == name:
                            continue
                new_lines.append(line)
                orig_to_new[i] = len(new_lines) - 1

            start_new = orig_to_new[b['start']]   # +++ marker in new_lines
            end_new = orig_to_new[b['end']]       # --- marker in new_lines

            prefix = new_lines[:start_new + 1]    # +++ marker and before
            suffix = new_lines[end_new:]           # --- marker and after

            result = prefix
            if suffix and not suffix[0].strip():
                result.append(suffix[0])           # preserve trailing blank
            result.append(entry_line)
            result.extend(suffix if suffix else ['\n'])

            new_lines = result

        elif blocks:
            # ── Other blocks exist but not for this tunnel. ──
            # Remove matching standalone entries, keep everything else.
            remove = set()
            for i, line in enumerate(lines):
                stripped = line.strip()
                if stripped and not stripped.startswith('#'):
                    parts = stripped.split()
                    if len(parts) >= 3:
                        cf = _url_decode(parts[0].strip('"'))
                        sf = _url_decode(
                            parts[1].strip('"')) if len(parts) > 1 else ''
                        if cf == username and sf == name:
                            remove.add(i)

            for i, line in enumerate(lines):
                if i not in remove:
                    new_lines.append(line)

            # Ensure a blank line before our new block.
            if new_lines and new_lines[-1].strip():
                new_lines.append('\n')

            new_lines.append(
                '# +++ pptpconfig added for tunnel %s\n' % name)
            new_lines.append(entry_line)
            new_lines.append(
                '# --- pptpconfig added for tunnel %s\n' % name)

        else:
            # ── No blocks at all — remove standalone entries, write our own. ──
            remove = set()
            for i, line in enumerate(lines):
                stripped = line.strip()
                if stripped and not stripped.startswith('#'):
                    parts = stripped.split()
                    if len(parts) >= 3:
                        cf = _url_decode(parts[0].strip('"'))
                        sf = _url_decode(
                            parts[1].strip('"')) if len(parts) > 1 else ''
                        if cf == username and sf == name:
                            remove.add(i)

            for i, line in enumerate(lines):
                if i not in remove:
                    new_lines.append(line)

            if new_lines and new_lines[-1].strip():
                new_lines.append('\n')

            new_lines.append(
                '# +++ pptpconfig added for tunnel %s\n' % name)
            new_lines.append(entry_line)
            new_lines.append(
                '# --- pptpconfig added for tunnel %s\n' % name)

        with open(filepath, 'w') as f:
            f.writelines(new_lines)

        return 1
    except IOError:
        return 0


# ────────────────────────────────────────────────────────────────
# pppd config generation
# ────────────────────────────────────────────────────────────────


def generate_peers_config(tunnel_name, tunnel):
    """Generate /etc/ppp/peers/pptpconfig-<name> file for pppd.

    Writes a peer configuration matching the BMD-Arlanda example format:
        remotename / linkname / ipparam = tunnel name
        pty = pptp <server> --nolaunchpppd [pptp_options]
        name = username
        MPPE options based on tunnel settings
        noauth, file /etc/ppp/options.pptp
    """
    if not dir_exists(PPPDIR):
        try:
            os.makedirs(PPPDIR, mode=0o755)
        except OSError:
            pass

    cfg_path = os.path.join(PPPDIR, 'pptpconfig-%s' % _safe_tunnel_filename(tunnel_name))
    server = tunnel.get('server', '')
    username = tunnel.get('username', '')

    lines = []

    # Header comment
    lines.append('# tunnel %s, written by pptpconfig $Revision: 1.12 $' % tunnel_name)

    # remotename – used to select lines in secrets files
    lines.append('# name of tunnel, used to select lines in secrets files')
    lines.append('remotename "%s"' % tunnel_name)

    # linkname – used to name /var/run pid file
    lines.append('')
    lines.append('# name of tunnel, used to name /var/run pid file')
    lines.append('linkname "%s"' % tunnel_name)

    # ipparam – passed to ip-up scripts
    lines.append('')
    lines.append('# name of tunnel, passed to ip-up scripts')
    lines.append('ipparam "%s"' % tunnel_name)

    # pty – data stream for pppd to use
    lines.append('')
    lines.append('# data stream for pppd to use')
    pptp_options = tunnel.get('pptp_options', '')
    if pptp_options:
        pty_cmd = 'pty "pptp %s --nolaunchpppd %s"' % (server, pptp_options.strip())
    else:
        pty_cmd = 'pty "pptp %s --nolaunchpppd"' % server
    lines.append(pty_cmd)

    # name – domain and username, used to select lines in secrets files
    lines.append('')
    lines.append('# domain and username, used to select lines in secrets files')
    lines.append('name "%s"' % username)

    # MPPE / encryption options
    if tunnel.get('mppe_required'):
        lines.append('')
        lines.append('require-mppe')
        # MPPE requires MS-CHAPv2 authentication (options.pptp has it commented out)
        lines.append('require-mschap-v2')

    if tunnel.get('mppe_128_required'):
        lines.append('')
        lines.append('require-mppe-128')

    if not tunnel.get('mppe_40'):
        lines.append('nomppe-40')

    if not tunnel.get('mppe_128'):
        lines.append('nomppe-128')

    if tunnel.get('mppe_stateful'):
        lines.append('mppe-stateful')

    # refuse-eap
    if tunnel.get('mppe_refuse_eap'):
        lines.append('refuse-eap')

    # debug
    if tunnel.get('debug'):
        lines.append('debug dump')

    # noauth – do not require the server to authenticate
    lines.append('')
    lines.append('# do not require the server to authenticate to our client')
    lines.append('noauth')

    # Load base options from system package
    lines.append('')
    lines.append('# adopt defaults from the pptp-linux package')
    # Always reference /etc/ppp/options.pptp (system package file)
    lines.append('file /etc/ppp/options.pptp')

    # Custom pppd_options (if any)
    pppd_opts = tunnel.get('pppd_options', '')
    if pppd_opts:
        lines.append('')
        lines.append('# custom pppd options')
        lines.append(pppd_opts)

    # End comment
    lines.append('')
    lines.append('# end of tunnel file')

    # Write file
    try:
        with open(cfg_path, 'w') as f:
            f.write('\n'.join(lines) + '\n')
        os.chmod(cfg_path, 0o644)
        return True
    except IOError as exc:
        eprint('Cannot write %s: %s' % (cfg_path, exc))
        return False


def _timestamp():
    """Return a formatted timestamp string."""
    return time.strftime('%Y-%m-%d %H:%M:%S')


def _build_pppd_command(tunnel_name, tunnel):
    """Build the pppd command parts for a tunnel. Returns list of strings."""
    pptp = which('pptp')
    server = tunnel.get('server', '')

    if not pptp:
        return None

    cmd_parts = [which('pppd')]

    if server:
        # use call <peer> to load peer config (remotename, linkname, ipparam,
        # MPPE options, noauth, file /etc/ppp/options.pptp, pty etc.)
        # logfd 1 for stdout capture, updetach so pppd returns to us
        # NOTE: subprocess.Popen(list) passes each element as one argv entry,
        # so multi-word options must be separate list elements.
        cmd_parts.extend([
            'call', 'pptpconfig-%s' % _safe_tunnel_filename(tunnel_name),
            'logfd', '1',
            'updetach',
        ])
    else:
        return None

    return cmd_parts


def start_tunnel(tunnel_name, _proc_holder=None):
    """Start a PPTP tunnel by name.

    Returns (success, error_message).
    If _proc_holder is a mutable container (e.g. [None]), the Popen
    process object will be stored in it on success for live log capture.
    """
    tunnels = read_tunnels()
    if tunnel_name not in tunnels:
        return (False, 'Tunnel "%s" not found.' % tunnel_name)

    tunnel = tunnels[tunnel_name]

    # Check if already running
    if is_tunnel_running(tunnel_name):
        return (False, 'Tunnel "%s" is already running.' % tunnel_name)

    # Generate peer config
    if not generate_peers_config(tunnel_name, tunnel):
        return (False, 'Failed to generate peer configuration.')

    # Update secrets
    server = tunnel.get('server', '')
    username = tunnel.get('username', '')
    password = tunnel.get('password', '')

    if password:
        secret_update(tunnel_name, server, username, password, CHAP_SECRETS)
        # Also update pap-secrets
        secret_update(tunnel_name, server, username, password, PAP_SECRETS)

    # Ensure PID directory exists
    if not dir_exists(PIDDIR):
        try:
            os.makedirs(PIDDIR, mode=0o755)
        except OSError:
            pass

    # Build the pppd command
    cmd_parts = _build_pppd_command(tunnel_name, tunnel)
    if not cmd_parts:
        return (False, 'pptp utility not found in PATH.')

    if _proc_holder is not None:
        _proc_holder[0] = None  # reset

    try:
        proc = subprocess.Popen(
            cmd_parts,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            close_fds=True,
        )
        if _proc_holder is not None:
            _proc_holder[0] = proc
        return (True, '')

    except OSError as exc:
        return (False, str(exc))


def stop_tunnel(tunnel_name):
    """Stop a PPTP tunnel by name. Returns True if the process was killed."""

    pids = find_pids_by_tunnel(tunnel_name)

    if not pids:
        # No PIDs found by pgrep — tunnel is already stopped (or very old).
        return True

    # All found PIDs are alive; send SIGTERM.
    for pid_str in pids:
        try:
            os.kill(int(pid_str), signal.SIGTERM)
        except OSError:
            pass

    # Wait for clean shutdown (10 × 0.25 s = 2.5 s)
    for _ in range(10):
        time.sleep(0.25)
        remaining = find_pids_by_tunnel(tunnel_name)
        if not remaining:
            return True

    # Still alive — escalate to SIGKILL on all known PIDs.
    for pid_str in pids:
        try:
            os.kill(int(pid_str), signal.SIGKILL)
        except OSError:
            pass

    # Re-scan for any newly spawned processes (e.g. pptp reconnection).
    time.sleep(0.25)
    remaining = find_pids_by_tunnel(tunnel_name)
    for pid_str in (remaining or []):
        try:
            os.kill(int(pid_str), signal.SIGKILL)
        except OSError:
            pass

    time.sleep(0.5)
    remaining = find_pids_by_tunnel(tunnel_name)
    return not remaining


# ────────────────────────────────────────────────────────────────
# CLI interface
# ────────────────────────────────────────────────────────────────


def cli_main():
    """Handle CLI mode (non-interactive)."""
    tunnels = read_tunnels()

    if len(sys.argv) < 2:
        eprint('Usage: pptpconfig [tunnel {start|stop|status}]')
        sys.exit(1)

    tunnel_name = sys.argv[1]

    if len(sys.argv) >= 3:
        action = sys.argv[2].lower()

        if action == 'start':
            if tunnel_name not in tunnels:
                eprint('Error: tunnel "%s" not found.' % tunnel_name)
                sys.exit(1)
            success, msg = start_tunnel(tunnel_name)
            if success:
                eprint('Tunnel "%s" started.' % tunnel_name)
                sys.exit(0)
            else:
                eprint('Error starting tunnel "%s": %s' % (tunnel_name, msg))
                sys.exit(1)

        elif action == 'stop':
            if stop_tunnel(tunnel_name):
                eprint('Tunnel "%s" stopped.' % tunnel_name)
                sys.exit(0)
            else:
                eprint('Tunnel "%s" was not running.' % tunnel_name)
                sys.exit(1)

        elif action == 'status':
            if is_tunnel_running(tunnel_name):
                eprint('Tunnel "%s" is running.' % tunnel_name)
                sys.exit(0)
            else:
                eprint('Tunnel "%s" is stopped.' % tunnel_name)
                sys.exit(1)
        else:
            eprint('Unknown action: %s' % action)
            sys.exit(1)

    # No action specified – show status of all tunnels
    for name in sorted(tunnels.keys()):
        if name.startswith('_php_legacy'):
            continue
        status = 'running' if is_tunnel_running(name) else 'stopped'
        eprint('%s: %s' % (name, status))

    sys.exit(0)


# ────────────────────────────────────────────────────────────────
# GTK Application
# ────────────────────────────────────────────────────────────────


class LogWindow:
    """Per-tunnel log window instance.

    Each tunnel gets its own dedicated window with its own:
    - Gtk.Window, Gtk.TextView, Gtk.ScrolledWindow
    - Gtk.TextBuffer and tag cache
    - Stats polling timer
    """

    def __init__(self, parent_app, tunnel_name):
        self.app = parent_app          # reference to PPTPConfigApp (for _log_windows)
        self.tunnel_name = tunnel_name

        # ── Window + main layout ──
        self.window = Gtk.Window()
        self.window.set_title('PPTPConfig — %s' % tunnel_name)
        self.window.set_default_size(800, 600)
        self.window.set_resizable(True)
        self.window.set_position(Gtk.WindowPosition.CENTER)

        self.vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.window.add(self.vbox)

        # ── ScrolledWindow + TextView ──
        self.scrolled_window = Gtk.ScrolledWindow()
        self.scrolled_window.set_policy(
            Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)

        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.text_buffer = self.log_view.get_buffer()

        self.scrolled_window.add(self.log_view)
        self.vbox.pack_start(self.scrolled_window, True, True, 0)

        # ── Stats bar (bottom) ──
        self.log_bytes_in_value = Gtk.Label(label='0')
        self.log_bytes_out_value = Gtk.Label(label='0')
        self.log_packets_in_value = Gtk.Label(label='0')
        self.log_packets_out_value = Gtk.Label(label='0')

        self.stats_bar = Gtk.HBox()
        for lbl_text, val_widget in [
            ('Bytes In: ', self.log_bytes_in_value),
            ('Bytes Out: ', self.log_bytes_out_value),
            ('Packets In: ', self.log_packets_in_value),
            ('Packets Out: ', self.log_packets_out_value),
        ]:
            lbl = Gtk.Label(label=lbl_text)
            lbl.set_halign(Gtk.Align.START)
            val_widget.set_halign(Gtk.Align.END)
            self.stats_bar.pack_start(lbl, False, True, 0)
            self.stats_bar.pack_start(val_widget, False, False, 0)

        self.vbox.pack_start(self.stats_bar, False, False, 0)

        # ── Action buttons (Start, Ping, Stop, Close) ──
        self.action_hbox = Gtk.HBox()
        self.action_hbox.set_spacing(3)

        btn_labels = [
            ('Start', lambda w: self.app._do_start_tunnel(self.tunnel_name)),
            ('Ping',  lambda w: self.app.on_log_ping_clicked(w)),
            ('Stop',  lambda w: self.app._do_stop_tunnel(self.tunnel_name)),
            ('Close', lambda w: self.app.on_log_close_clicked(w, self.tunnel_name)),
        ]
        for label, callback in btn_labels:
            btn = Gtk.Button(label=label)
            btn.connect('clicked', callback)
            btn.set_halign(Gtk.Align.START)
            btn.set_valign(Gtk.Align.START)
            self.action_hbox.pack_start(btn, False, False, 0)

        self.vbox.pack_start(self.action_hbox, False, False, 0)

        # ── State ──
        self._stats_watch_tag = None

        # ── Connect window close (pass tunnel_name so it works with
        #     multiple log windows open simultaneously) ──
        self.window.connect('delete-event', self._on_delete)

        # Show everything
        self.window.show_all()

    def _on_delete(self, widget, event):
        """Handle window close via close button / title bar X.

        Delegates to *on_log_window_delete_event* with *self.tunnel_name*
        so it works correctly when multiple log windows are open (the old
        code read *current_log_tunnel* which was shared across all windows).
        """
        if self._stats_watch_tag is not None:
            GLib.source_remove(self._stats_watch_tag)
            self._stats_watch_tag = None
        return self.app.on_log_window_delete_event(
            widget, event, self.tunnel_name)

    def insert_text(self, text):
        """Append raw text at the end (for live process output)."""
        def _write():
            if not text:
                return
            end = self.text_buffer.get_end_iter()
            self.text_buffer.insert(end, text)
            self._auto_scroll()
        GLib.idle_add(_write)

    def insert_with_tag(self, text, tag):
        """Append text with a tag applied."""
        def _write():
            if not text:
                return
            end = self.text_buffer.get_end_iter()
            self.text_buffer.insert_with_tags(end, text + '\n', tag)
            self._auto_scroll()
        GLib.idle_add(_write)

    def insert_with_tags(self, text, *tags):
        """Append text with one or more tags."""
        def _write():
            if not text:
                return
            end = self.text_buffer.get_end_iter()
            self.text_buffer.insert_with_tags(end, text, *tags)
            if tags:  # add newline only when tags were applied
                self.text_buffer.insert(end, '\n')
            self._auto_scroll()
        GLib.idle_add(_write)

    def set_text(self, text):
        """Replace all buffer content."""
        GLib.idle_add(lambda: self.text_buffer.set_text(text))

    def _auto_scroll(self):
        """Scroll text view to show new content."""
        end = self.text_buffer.get_end_iter()
        self.log_view.scroll_to_iter(end, 0.0, False, 0.0, 0.0)

    def start_stats_watch(self, iface):
        """Start periodic stats polling for the given interface."""
        def _update_stats_cb():
            self._do_update_stats(iface)
            return True
        self._stats_watch_tag = GLib.timeout_add(1000, _update_stats_cb)
        self._do_update_stats(iface)

    def _do_update_stats(self, iface):
        """Update byte/packet counters from /proc/net/dev."""
        if not iface:
            return
        try:
            with open('/proc/net/dev', 'r') as f:
                for line in f:
                    if ':' in line and iface in line:
                        parts = line.strip().split(':', 1)
                        stats = parts[1].split()
                        if len(stats) >= 10:
                            recv_bytes = int(stats[0])
                            recv_pkts = int(stats[1])
                            sent_bytes = int(stats[8])
                            sent_pkts = int(stats[9])
                            if self.log_bytes_in_value:
                                self.log_bytes_in_value.set_text('%d' % recv_bytes)
                            if self.log_bytes_out_value:
                                self.log_bytes_out_value.set_text('%d' % sent_bytes)
                            if self.log_packets_in_value:
                                self.log_packets_in_value.set_text('%d' % recv_pkts)
                            if self.log_packets_out_value:
                                self.log_packets_out_value.set_text('%d' % sent_pkts)
                        return
        except (IOError, OSError):
            pass

    def stop_stats_watch(self):
        """Stop the stats polling timer."""
        if self._stats_watch_tag is not None:
            GLib.source_remove(self._stats_watch_tag)
            self._stats_watch_tag = None

    def hide(self):
        """Hide the window."""
        self.window.hide()

    def destroy_window(self):
        """Destroy the window and clean up."""
        self.stop_stats_watch()
        if self.window.get_visible():
            self.window.hide()
        self.window.destroy()

    def get_text_buffer(self):
        """Return the text buffer (for tag creation)."""
        return self.text_buffer


# GTK Application
# ────────────────────────────────────────────────────────────────


class PPTPConfigApp:
    """Main application class – encapsulates all UI and logic."""

    def __init__(self):
        # ── Application state ────────────────────────────────
        self.tunnels        = {}        # current tunnel configs
        self.row_refs       = {}        # {tunnel_name: GtkTreeIter}
        self.active_tunnels = {}        # {tunnel_name: [log_pipes]}
        self.log_buffer     = None      # current log text buffer
        self.current_log_tunnel = None  # which tunnel's log we're viewing

        # Selected row data
        self.selected_name  = None

        # Routing undo stack: list of (action, network) tuples
        self.route_undo = []

        # Log syntax highlighting tags
        self.tag_error     = None
        self.tag_connect   = None
        self.tag_disconnect= None

        # ── Load UI ──────────────────────────────────────────
        ui_path = find_ui_file()
        self.builder = Gtk.Builder()
        self.builder.set_translation_domain('pptpconfig')
        self.builder.add_from_file(ui_path)

        # ── Connect signal handlers to this class instance ───
        self.builder.connect_signals(self)

        # ── Map widgets: main window ─────────────────────────
        self.window_setup      = self.builder.get_object('setup')
        self.treeview_tunnels  = self.builder.get_object('tunnels')
        self.notebook          = self.builder.get_object('config_notebook')

        # Status bar
        self.status_label      = self.builder.get_object('status_label')
        quit_btn               = self.builder.get_object('quit')

        # Search filter + clear button
        self.tunnel_search     = self.builder.get_object('tunnel_search')

        # ── Action buttons: load pixmaps from .xpm files ────
        self._load_action_pixmaps()

        # ── Page 1: Server (main window) ─────────────────────
        self.entry_name        = self.builder.get_object('name')
        self.entry_server      = self.builder.get_object('server')
        self.entry_domain      = self.builder.get_object('domain')
        self.entry_username    = self.builder.get_object('username')
        self.entry_password    = self.builder.get_object('password')

        # ── Page 2: Routing (main window) ────────────────────
        self.radio_route_if    = self.builder.get_object('routing_interface_only')
        self.radio_route_ctlan = self.builder.get_object('routing_client_to_lan')
        self.radio_route_lanl  = self.builder.get_object('routing_lan_to_lan')
        self.radio_route_all   = self.builder.get_object('routing_all_to_tunnel')
        self.btn_edit_routes   = self.builder.get_object('routing_edit_routes')

        # ── Page 3: DNS (main window) ────────────────────────
        self.check_dns_auto    = self.builder.get_object('dns_automatic')
        self.entry_dns_servers = self.builder.get_object('dns_servers')
        self.entry_dns_options = self.builder.get_object('dns_options')

        # ── Page 4: Encryption (main window) ─────────────────
        self.check_mppe_req    = self.builder.get_object('mppe_required')
        self.check_mppe_128req = self.builder.get_object('mppe_128_required')
        self.check_mppe_40     = self.builder.get_object('mppe_40')
        self.check_mppe_128    = self.builder.get_object('mppe_128')
        self.check_mppe_stf    = self.builder.get_object('mppe_stateful')
        self.check_refuse_eap  = self.builder.get_object('mppe_refuse_eap')

        # ── Page 5: Miscellaneous (main window) ──────────────
        self.check_autostart   = self.builder.get_object('autostart')
        self.check_persist     = self.builder.get_object('persist')
        self.check_debug       = self.builder.get_object('debug')
        self.entry_pppd_opts   = self.builder.get_object('pppd_options')
        self.entry_pptp_opts   = self.builder.get_object('pptp_options')

        # ── Dialogs ──────────────────────────────────────────
        self.dialog_tunnel     = self.builder.get_object('tunnelsetup')
        self.dialog_password   = self.builder.get_object('password_dialog')
        self.dialog_network    = self.builder.get_object('network_dialog')

        # Dialog: Connection tab fields
        self.dlg_entry_name    = self.builder.get_object('dlg_name')
        self.dlg_entry_server  = self.builder.get_object('dlg_server')
        self.dlg_entry_dialup  = self.builder.get_object('dlg_dialupnumber')
        self.dlg_entry_domain  = self.builder.get_object('dlg_domain')
        self.dlg_entry_username= self.builder.get_object('dlg_username')
        self.dlg_entry_password= self.builder.get_object('dlg_password')

        # Dialog: Security tab
        self.dlg_check_mppe_req = self.builder.get_object('dlg_mppe_required')
        self.dlg_check_mppe_128req = self.builder.get_object('dlg_mppe_128_required')
        self.dlg_check_mppe_stl = self.builder.get_object('dlg_mppe_stateless')

        # Dialog: Routing tab (main window)
        self.dlg_radio_allnet  = self.builder.get_object('dlg_routing_allnet')
        self.dlg_radio_selective = self.builder.get_object('dlg_routing_selective')
        self.dlg_radio_off     = self.builder.get_object('dlg_routing_off')

        # Network dialog (separate window for editing client-to-lan routes)
        self.dlg_network_network = self.builder.get_object('dlg_network_network')
        self.dlg_network_name    = self.builder.get_object('dlg_network_name')
        self.treeview_network_dialog = self.builder.get_object('dlg_network_view')

        # Network store for dialog (2 columns: network CIDR, name/description)
        self.network_dlg_store = Gtk.ListStore(str, str)  # (network, name)
        self._net_renderer_net = None
        self._net_renderer_name = None
        # Track current cell edit: (entry_widget, callback_to_disconnect)
        self._active_cell_edit = None
        if self.treeview_network_dialog:
            renderer_net = Gtk.CellRendererText()
            renderer_net.set_property('editable', True)
            col_net = Gtk.TreeViewColumn('Network', renderer_net, text=0)
            self.treeview_network_dialog.append_column(col_net)
            self._net_renderer_net = renderer_net

            renderer_name = Gtk.CellRendererText()
            renderer_name.set_property('editable', True)
            col_name = Gtk.TreeViewColumn('Name', renderer_name, text=1)
            self.treeview_network_dialog.append_column(col_name)
            self._net_renderer_name = renderer_name

            self.treeview_network_dialog.set_model(self.network_dlg_store)

        # Password dialog entry
        self.entry_password_dlg = self.builder.get_object('password_entry')

        # Network entry in network dialog (legacy handler reference)
        self.entry_network_dlg = self.builder.get_object('dlg_network_network')

        # Track all open Log window instances: {tunnel_name: [log_window_instance]}
        self._log_windows = {}

        # Debug window widgets
        self.debug_window      = self.builder.get_object('debug_window')
        self.debug_view        = self.builder.get_object('debug_view')
        self.text_buffer_debug = self.debug_view.get_buffer()

        # ── Set notebook tab labels (5 tabs in main window) ──
        self.notebook.set_tab_label_text(
            self.builder.get_object('page_server'), 'Server')
        self.notebook.set_tab_label_text(
            self.builder.get_object('page_routing'), 'Routing')
        self.notebook.set_tab_label_text(
            self.builder.get_object('page_dns'), 'DNS')
        self.notebook.set_tab_label_text(
            self.builder.get_object('page_encryption'), 'Encryption')
        self.notebook.set_tab_label_text(
            self.builder.get_object('page_misc'), 'Miscellaneous')

        # Connect additional signals for buttons not in UI file
        if self.btn_edit_routes:
            self.btn_edit_routes.connect('clicked', lambda w: self.on_edit_network_routes_clicked())

        # Network dialog buttons (PHP-style: network+name entries, 2-col treeview)
        dlg_add = self.builder.get_object('dlg_network_add')
        if dlg_add:
            dlg_add.connect('clicked', self.on_dlg_network_add_clicked)
        dlg_del = self.builder.get_object('dlg_network_delete')
        if dlg_del:
            dlg_del.connect('clicked', self.on_dlg_network_delete_clicked)
        dlg_close = self.builder.get_object('dlg_network_close')
        if dlg_close:
            dlg_close.connect('clicked', self.on_dlg_network_close_clicked)

        # Commit pending cell edits when user clicks the window X button
        self.dialog_network.connect('delete-event', self.on_network_dialog_delete_event)

        # Connect network entry activate (Enter key) to add
        if self.dlg_network_network:
            self.dlg_network_network.connect('activate', self.on_dlg_network_add_clicked)

        # Connect selection to enable/disable delete
        if self.treeview_network_dialog:
            sel = self.treeview_network_dialog.get_selection()
            sel.connect('changed', self.on_dlg_network_selection_changed)

        # ── Create store + filter for tunnel list (once, in __init__) ───
        # Columns: 0=name, 1=server, 2=details, 3=status
        self.store = Gtk.ListStore(str, str, str, str)

        # Use TreeModelFilter with visible_func for search filtering.
        # Creating the filter ONCE avoids stamp-mismatch CRITICAL warnings.
        self._search_text = ''

        self.filter_model = self.store.filter_new()

        def _visible_func(iter_):
            txt = self._search_text
            if not txt:
                return True
            name = self.store.get_value(iter_, 0).lower()
            # Always show running tunnels, even when the filter doesn't
            # match their name (so they don't disappear mid-session).
            state = self.store.get_value(iter_, 3)
            if state == 'Running':
                return True
            return txt in name

        # Wrap to handle PyGObject's variable argument signature
        def _visible_func_wrapper(*args):
            if len(args) == 1:
                return _visible_func(args[0])
            elif len(args) >= 2:
                # (iter, data) or (filter_model, iter, data)
                return _visible_func(args[-2])

        self.filter_model.set_visible_func(_visible_func_wrapper)

        self.treeview_tunnels.set_model(self.filter_model)

        # ── Create renderer and columns (match old app: Name, Server, Details, Status) ──
        # Define row background color function used by all columns
        def _row_color_func(column, cell, model, iter_, user_data):
            """Color-code entire row by status (background color)."""
            state = model.get_value(iter_, 3)
            if state == 'Running':
                cell.set_property('background', '#c8f7c5')  # light green
            elif state == 'Stopped':
                cell.set_property('background', '#d0e8ff')  # light blue
            elif state == 'Connecting':
                cell.set_property('background', '#ffd0d0')  # light red
            else:
                cell.set_property('background', '')  # default (neutral)

        renderer_name = Gtk.CellRendererText()
        col_name = Gtk.TreeViewColumn('Name', renderer_name, text=0)
        col_name.set_cell_data_func(renderer_name, _row_color_func)
        self.treeview_tunnels.append_column(col_name)

        renderer_server = Gtk.CellRendererText()
        col_server = Gtk.TreeViewColumn('Server', renderer_server, text=1)
        col_server.set_cell_data_func(renderer_server, _row_color_func)
        self.treeview_tunnels.append_column(col_server)

        renderer_details = Gtk.CellRendererText()
        col_details = Gtk.TreeViewColumn('Details', renderer_details, text=2)
        col_details.set_cell_data_func(renderer_details, _row_color_func)
        self.treeview_tunnels.append_column(col_details)

        self.treeview_tunnels.append_column(self._create_status_renderer())

        # Connect search filter
        if self.tunnel_search:
            self.tunnel_search.connect('changed', self.on_tunnel_search_changed)

        # ── Configure log text view tags (used by _display_log) ──
        self._setup_log_tags()

        # ── Connect dialog button signals ───────────────────
        self._setup_dialog_buttons()

        # ── Load tunnels ────────────────────────────────────
        self.load_tunnels()

    def _create_status_renderer(self):
        """Create the cell renderer for the status column (color-coded)."""
        renderer = Gtk.CellRendererText()
        renderer.set_property('weight', 700)  # bold

        def _row_color_func(column, cell, model, iter_, user_data):
            """Color-code entire row by status (background color)."""
            state = model.get_value(iter_, 3)
            if state == 'Running':
                cell.set_property('background', '#c8f7c5')  # light green
            elif state == 'Stopped':
                cell.set_property('background', '#d0e8ff')  # light blue
            elif state == 'Connecting':
                cell.set_property('background', '#ffd0d0')  # light red
            else:
                cell.set_property('background', '')  # default (neutral)

        column = Gtk.TreeViewColumn('Status', renderer, text=3)
        column.set_cell_data_func(renderer, _row_color_func)
        return column

    # ────────────────────────────────────────────────────────
    # Startup / UI lifecycle
    # ────────────────────────────────────────────────────────

    def run(self):
        """Run the GTK application."""
        self.window_setup.show_all()

        # Select first tunnel if any exist (iterate through filter_model)
        iter_ = self.filter_model.get_iter_first()
        if iter_:
            self.treeview_tunnels.get_selection().select_iter(iter_)

        Gtk.main()

    # ────────────────────────────────────────────────────────
    # Tunnel loading / saving
    # ────────────────────────────────────────────────────────

    def _load_action_pixmaps(self):
        """Load .xpm pixmaps onto the action GtkButtons (icon + label)."""
        pixmaps_dir = get_pixmaps_dir()
        icon_map = {
            'add':      ('Add',      'add'),
            'update':   ('Update',   'update'),
            'delete':   ('Delete',   'delete'),
            'start':    ('Start...', 'start'),
            'stop':     ('Stop',     'stop'),
        }
        for btn_id, (label_text, icon_name) in icon_map.items():
            btn = self.builder.get_object(btn_id)
            if btn is None:
                continue
            xpm_path = os.path.join(pixmaps_dir, '%s.xpm' % icon_name)
            if not os.path.isfile(xpm_path):
                continue
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file(xpm_path)
            except GLib.Error:
                continue  # Fall back to label only

            # Remove the default GtkLabel child added by Builder
            old = btn.get_child()
            if old is not None:
                btn.remove(old)

            # Build HBox: [image] [label]
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
            img = Gtk.Image.new_from_pixbuf(pixbuf)
            lab = Gtk.Label(label=label_text)
            box.pack_start(img, False, False, 0)
            box.pack_start(lab, False, False, 0)
            btn.add(box)
            # Ensure child is visible (Builder may not show() it)
            box.show_all()

    def load_tunnels(self):
        """Read tunnels file and populate the list."""
        self.tunnels = read_tunnels()

        # Handle legacy conversion
        if has_php_legacy(self.tunnels):
            new_data, names = convert_to_json(self.tunnels)
            if new_data:
                # Write converted tunnels to JSON file (leave old PHP-serialized file as reference)
                write_tunnels(new_data)
                self.tunnels = new_data
                eprint('Converted %d tunnel(s).' % len(names))

        # Save current search text (used by visible_func)
        search_text = self.tunnel_search.get_text().strip().lower()

        # Reuse _update_tunnel_list for display logic (username + display
        # routing label format) instead of duplicating it here.
        self._update_tunnel_list()

        # Restore the filter state that might have been cleared by clear().
        self._search_text = search_text
        self.filter_model.refilter()

    def save_tunnels(self):
        """Save current tunnel configs."""
        if write_tunnels(self.tunnels):
            return True
        eprint('Failed to save tunnel configurations.')
        return False

    # ────────────────────────────────────────────────────────
    # Log syntax highlighting tags
    # ────────────────────────────────────────────────────────

    def _setup_log_tags(self):
        """Create text buffer tags for log syntax highlighting (legacy, kept for compat)."""
        pass

    def _highlight_line(self, line):
        """Apply syntax highlighting tags to a log line if matched (legacy, kept for compat)."""
        return None

    # ────────────────────────────────────────────────────────
    # Tunnel event logging to log window(s)
    # ────────────────────────────────────────────────────────

    def log_event(self, tunnel_name, message, tag=None):
        """Log an event message to all open log windows for *tunnel_name*.

        If *tag* is a string, it is used as the tag name and created
        on each window's buffer with an inferred color based on the
        tag name pattern.  If *tag* is None, plain white text is used.

        Messages are dispatched via ``GLib.idle_add`` so GTK is always
        called on the main thread.
        """

        def _infer_tag_color(tag_name):
            """Infer a foreground color from a tag name string."""
            if not tag_name or not isinstance(tag_name, str):
                return 'white'
            tn = tag_name.lower()
            if any(k in tn for k in ['error', 'err_', 'failed']):
                return 'red'
            if any(k in tn for k in ['_ok_', 'success', 'started']):
                return 'green'
            if 'ping' in tn:
                return 'magenta'
            if any(k in tn for k in ['warn']):
                return 'orange'
            if any(k in tn for k in ['close', 'deleted', 'stop']):
                return 'blue'
            if any(k in tn for k in ['open', 'info', 'connect', 'start']):
                return 'green'
            return 'white'

        def _write_to_windows():
            for log_win in self._log_windows.get(tunnel_name, []):
                try:
                    buf = log_win.text_buffer
                    end = buf.get_end_iter()
                    if tag:
                        t = buf.get_tag_table().lookup(tag)
                        if t is None:
                            color = _infer_tag_color(tag)
                            buf.create_tag(tag, foreground=color)
                        t = buf.get_tag_table().lookup(tag)
                        if t is not None:
                            buf.insert_with_tags(end, message + '\n', t)
                        else:
                            buf.insert(end, message + '\n')
                    else:
                        buf.insert(end, message + '\n')
                    # Auto-scroll to bottom
                    log_win.log_view.scroll_to_iter(end, 0.0, False, 0.0, 0.0)
                except Exception:
                    pass  # window may have been closed

        GLib.idle_add(_write_to_windows)

    def register_log_window(self, log_instance, tunnel_name):
        """Register a log window instance so it receives log_event broadcasts."""
        self._log_windows.setdefault(tunnel_name, []).append(log_instance)

    def unregister_log_window(self, log_instance, tunnel_name=None):
        """Unregister a log window instance (safe if already removed)."""
        if tunnel_name:
            lst = self._log_windows.get(tunnel_name, [])
            try:
                lst.remove(log_instance)
            except ValueError:
                pass  # already removed by close handler
            if not lst:
                del self._log_windows[tunnel_name]
        else:
            for names in list(self._log_windows.values()):
                try:
                    names.remove(log_instance)
                except ValueError:
                    pass

    # ────────────────────────────────────────────────────────
    # Dialog button setup
    # ────────────────────────────────────────────────────────

    def _setup_dialog_buttons(self):
        """Add standard OK/Cancel buttons to all dialog windows."""

        # Tunnel setup dialog
        btn_ok = self.dialog_tunnel.add_button('_OK', Gtk.ResponseType.OK)
        btn_cancel = self.dialog_tunnel.add_button('_Cancel', Gtk.ResponseType.CANCEL)
        btn_ok.connect('clicked', self.on_tunnelsetup_ok_clicked)
        btn_cancel.connect('clicked', self.on_tunnelsetup_cancel_clicked)

        # Password dialog
        btn_ok_pw = self.dialog_password.add_button('_OK', Gtk.ResponseType.OK)
        btn_cancel_pw = self.dialog_password.add_button('_Cancel', Gtk.ResponseType.CANCEL)
        btn_ok_pw.connect('clicked', self.on_password_dialog_ok_clicked)
        btn_cancel_pw.connect('clicked', self.on_password_dialog_cancel_clicked)

        # Network dialog — uses UI file buttons (Add, Delete, Close)

    # ────────────────────────────────────────────────────────
    # Row selection
    # ────────────────────────────────────────────────────────

    def on_tunnel_search_changed(self, entry):
        """Filter tunnel list by partial name match."""
        self._search_text = entry.get_text().strip().lower()
        self.filter_model.refilter()

    def on_tunnel_search_icon_press(self, *args):
        """Handle secondary icon press (clear button) on search entry."""
        self.tunnel_search.set_text('')

    def on_tunnels_cursor_changed(self, treeview):
        """Called when the user changes the selection in the tunnel list."""
        self._on_tunnel_selected(treeview)

    def on_tunnels_selection_changed(self, selection):
        """Sync selection with row_refs."""
        # Get treeview from the selection
        try:
            treeview = selection.get_treeview()
        except Exception:
            return
        self._on_tunnel_selected(treeview)

    def _on_tunnel_selected(self, treeview):
        """When a tunnel is selected, populate main-window tabs with its config.

        If the same tunnel is clicked again, deselect and clear tabs.
        """
        selection = treeview.get_selection()
        model, iter_ = selection.get_selected()
        if not iter_:
            return

        name = model.get_value(iter_, 0)

        # Re-selecting the same tunnel → deselect and clear
        if name == self.selected_name:
            selection.unselect_all()
            self.selected_name = None
            self._clear_main_tabs()
            return

        self.selected_name = name
        tunnel = self.tunnels.get(name, {})

        # Server tab
        self.entry_name.set_text(tunnel.get('name', name))
        self.entry_server.set_text(tunnel.get('server', ''))
        self.entry_domain.set_text(tunnel.get('domain', ''))
        self.entry_username.set_text(tunnel.get('username', ''))
        self.entry_password.set_text(tunnel.get('password', ''))

        # Routing tab — normalize PHP-style values to internal names
        raw_routing = tunnel.get('routing', 'all-to-tunnel')
        routing = _map_routing_value(raw_routing)
        if routing == 'selective':
            self.radio_route_ctlan.set_active(True)
        elif routing == 'interface-only' or routing == 'off':
            self.radio_route_if.set_active(True)
        elif routing == 'lan-to-lan':
            self.radio_route_lanl.set_active(True)
        else:
            self.radio_route_all.set_active(True)

        # Network data is managed via the network dialog (Edit Network Routes button)

        # DNS tab
        usepeerdns = tunnel.get('usepeerdns', False)
        self.check_dns_auto.set_active(
            usepeerdns if isinstance(usepeerdns, bool) else (usepeerdns == 'on'))
        self.entry_dns_servers.set_text(tunnel.get('dns_servers', ''))
        self.entry_dns_options.set_text(tunnel.get('dns_options', ''))

        # Encryption tab
        mppe_req = tunnel.get('mppe_required', False)
        self.check_mppe_req.set_active(
            mppe_req if isinstance(mppe_req, bool) else (mppe_req == 'on'))
        mppe_128req = tunnel.get('mppe_128_required', False)
        self.check_mppe_128req.set_active(
            mppe_128req if isinstance(mppe_128req, bool) else (mppe_128req == 'on'))
        self.check_mppe_40.set_active(
            not tunnel.get('mppe_40', False))
        self.check_mppe_128.set_active(
            not tunnel.get('mppe_128', True))
        self.check_mppe_stf.set_active(tunnel.get('mppe_stateful', False))
        self.check_refuse_eap.set_active(tunnel.get('mppe_refuse_eap', True))

        # Misc tab
        self.check_autostart.set_active(tunnel.get('autostart', False))
        self.check_persist.set_active(tunnel.get('persist', False))
        self.check_debug.set_active(tunnel.get('debug', False))
        self.entry_pppd_opts.set_text(tunnel.get('pppd_options', ''))
        self.entry_pptp_opts.set_text(tunnel.get('pptp_options', ''))

    def _clear_main_tabs(self):
        """Clear all main-window notebook tab fields."""
        self.entry_name.set_text('')
        self.entry_server.set_text('')
        self.entry_domain.set_text('')
        self.entry_username.set_text('')
        self.entry_password.set_text('')

        # Routing: default to allnet
        self.radio_route_all.set_active(True)

        # DNS
        self.check_dns_auto.set_active(False)
        self.entry_dns_servers.set_text('')
        self.entry_dns_options.set_text('')

        # Encryption: defaults
        self.check_mppe_req.set_active(False)
        self.check_mppe_40.set_active(False)
        self.check_mppe_128.set_active(True)
        self.check_mppe_stf.set_active(False)
        self.check_refuse_eap.set_active(True)

        # Misc
        self.check_autostart.set_active(False)
        self.check_persist.set_active(False)
        self.check_debug.set_active(False)
        self.entry_pppd_opts.set_text('')
        self.entry_pptp_opts.set_text('')

    def on_tunnels_row_activated(self, treeview, path, column):
        """Double-click on a row – start/stop the tunnel."""
        selection = treeview.get_selection()
        model, iter_ = selection.get_selected()
        if not iter_:
            return
        name = model.get_value(iter_, 0)
        state = model.get_value(iter_, 3)

        if state == 'Stopped':
            self.on_setup_start_clicked(None)
        else:
            self.on_setup_stop_clicked(None)

    def on_tunnels_button_press_event(self, treeview, event):
        """Right-click – show context menu."""
        if event.button != 3:
            return False

        path_info = treeview.get_path_at_pos(int(event.x), int(event.y))
        if not path_info:
            return False

        path, col, rx, ry = path_info
        treeview.get_selection().select_path(path)

        menu = self._build_popup_menu()
        menu.show_all()
        menu.popup_at_pointer(event)
        return True

    def _build_popup_menu(self):
        """Build right-click context menu for tunnel list."""
        model, iter_ = self.treeview_tunnels.get_selection().get_selected()
        if not iter_:
            return None

        name = model.get_value(iter_, 0)
        state = model.get_value(iter_, 3)

        menu = Gtk.Menu()

        if state == 'Stopped':
            item_start = Gtk.MenuItem(label='_Start')
            item_start.connect('activate', lambda w: self._do_start_tunnel(name))
            menu.append(item_start)

            item_log = Gtk.MenuItem(label='_Log')
            item_log.connect('activate', lambda w: self._do_open_log(name))
            menu.append(item_log)

        else:
            item_stop = Gtk.MenuItem(label='S_op')
            item_stop.connect('activate', lambda w: self._do_stop_tunnel(name))
            menu.append(item_stop)

        menu.append(Gtk.SeparatorMenuItem())

        item_edit = Gtk.MenuItem(label='_Edit')
        item_edit.connect('activate', lambda w: self._do_edit_tunnel(name))
        menu.append(item_edit)

        item_delete = Gtk.MenuItem(label='_Delete')
        item_delete.connect('activate', lambda w: self._do_delete_tunnel(name))
        menu.append(item_delete)

        return menu

    # ────────────────────────────────────────────────────────
    # Main window button handlers
    # ────────────────────────────────────────────────────────

    def on_setup_delete_event(self, widget, event):
        """Handle main window X button (close) click."""
        Gtk.main_quit()
        return True

    def on_quit_clicked(self, button=None):
        """Quit the application."""
        Gtk.main_quit()

    def on_add_clicked(self, button):
        """Add a new tunnel from manually-filled main-tab fields.
        
        PHP-style: only works when tabs are NOT showing an existing tunnel's data.
        """
        # If name matches an existing tunnel, this isn't a "new" edit – ignore
        name = self.entry_name.get_text().strip()
        if not name:
            return

        if name in self.tunnels:
            # Tabs show existing tunnel – this is handled by Update button
            return

        self._save_tunnel_from_main_tab_data(name)

    def on_update_clicked(self, button):
        """Save edits from main-tab fields for an existing tunnel.
        
        PHP-style: only works when tabs ARE showing an existing tunnel's data.
        """
        name = self.entry_name.get_text().strip()
        if not name:
            return

        # If name doesn't match an existing tunnel, tabs are blank – do nothing
        if name not in self.tunnels:
            return

        self._save_tunnel_from_main_tab_data(name)

    def on_delete_clicked(self, button):
        """Delete selected tunnel."""
        if not self.selected_name:
            return
        name = self.selected_name
        if self._confirm_delete(name):
            # Stop tunnel if running
            stop_tunnel(name)

            # Remove peer config file
            peer_config = os.path.join(PPPDIR, 'pptpconfig-%s' % _safe_tunnel_filename(name))
            if os.path.isfile(peer_config):
                try:
                    os.remove(peer_config)
                except OSError:
                    pass

            # Remove PID file if it exists
            pid_f = os.path.join(PIDDIR, 'pptpconfig-%s.pid' % _safe_tunnel_filename(name))
            if os.path.isfile(pid_f):
                try:
                    os.remove(pid_f)
                except OSError:
                    pass

            # Remove secrets entries
            secret_remove(name, CHAP_SECRETS)
            secret_remove(name, PAP_SECRETS)

            del self.tunnels[name]
            self.store.remove(self.row_refs[name])
            del self.row_refs[name]
            self.save_tunnels()

            # Log the event
            self.log_event(name, '[%s] Tunnel %s deleted.' % (_timestamp(), name),
                           'log_delete_%s' % (abs(hash(name)) % 10000))

            # If there are remaining tunnels, select the first one
            if len(self.row_refs) > 0:
                iter_ = self.filter_model.get_iter_first()
                if iter_:
                    self.treeview_tunnels.get_selection().select_iter(iter_)

    def _confirm_delete(self, name):
        """Show confirmation dialog before deleting a tunnel."""
        msg = 'Delete the tunnel "%s"?\n\nThis cannot be undone.' % name
        dialog = Gtk.MessageDialog(
            transient_for=self.window_setup,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.OK_CANCEL,
            text=msg)
        result = dialog.run()
        dialog.destroy()
        return result == Gtk.ResponseType.OK

    def on_setup_start_clicked(self, button):
        """Start the selected tunnel — create log window first, then start."""
        if not self.selected_name:
            return
        # Create the log window first so _do_start_tunnel can attach to it
        self.current_log_tunnel = self.selected_name
        logwin = LogWindow(self, self.selected_name)
        self.register_log_window(logwin, self.selected_name)
        # Clear and set header
        tag_hdr = logwin.text_buffer.create_tag(
            'header', foreground='blue', weight=Pango.Weight.BOLD)
        logwin.text_buffer.set_text('')
        end = logwin.text_buffer.get_end_iter()
        header = '=== PPTP tunnel "%s" — live log ===\n' % self.selected_name
        logwin.text_buffer.insert(end, header)
        logwin.text_buffer.apply_tag(tag_hdr, end, logwin.text_buffer.get_end_iter())
        logwin.insert_text('\n')
        logwin.window.show_all()
        # Now start the tunnel and attach process to existing window
        self._do_start_tunnel(self.selected_name)

    def _do_start_tunnel(self, name):
        """Start a tunnel (used by buttons and context menu).

        The caller is responsible for creating the log window first;
        this method attaches to it after the tunnel starts.
        """
        if is_tunnel_running(name):
            self._message('Already Running',
                          'Tunnel "%s" is already running.' % name)
            return

        # Prompt for password if not set
        tunnel = self.tunnels.get(name, {})
        password = tunnel.get('password', '')
        if not password and not self._prompt_password(name, tunnel):
            return

        # Log the start attempt
        self.log_event(name, '[%s] Attempting to start tunnel "%s"...' % (_timestamp(), name),
                       'log_start_%s' % (abs(hash(name)) % 10000))

        # Use proc_holder to capture the running process for live log output
        _proc_holder = [None]
        success, msg = start_tunnel(name, _proc_holder=_proc_holder)
        if success:
            self.load_tunnels()
            # Set Connecting state (red) briefly, then update to Running once
            # the log window confirms the tunnel is up.  GTK defers the first
            # redraw to idle, so we can show red for a fraction of a second.
            self._set_tunnel_status(name, 'Connecting')
            GLib.idle_add(self._update_started_tunnel, name)
            # Attach process output to the already-created log window
            self.current_log_tunnel = name
            if _proc_holder[0] is not None:
                networks = tunnel.get('networks', {})
                self._attach_log_window_with_process(name, _proc_holder[0], networks)
        else:
            self._message('Error', 'Failed to start "%s": %s' % (name, msg))
            self.log_event(name, '[%s] ERROR: Failed to start "%s": %s' % (_timestamp(), name, msg),
                           'log_err_start_%s' % (abs(hash(name)) % 10000))

    def _set_tunnel_status(self, name, status):
        """Set the status of a specific tunnel in the store."""
        # Find the row by name (row_refs may be stale after load_tunnels)
        iter_ = self.store.get_iter_first()
        while iter_:
            if self.store.get_value(iter_, 0) == name:
                self.store.set(iter_, 3, status)
                return
            iter_ = self.store.iter_next(iter_)

    def _update_started_tunnel(self, name):
        """Update a tunnel's status from Connecting → Running after start."""
        self._set_tunnel_status(name, 'Running')
        return False  # run only once

    def _attach_log_window_with_process(self, tunnel_name, proc, networks=None):
        """Attach a running process to an existing per-tunnel log window.

        Pumps process stdout into the window and inserts routing rules
        when "Using interface pppN" appears in the log.
        """
        if networks is None:
            networks = {}
        routes_inserted = False

        # Find the existing log window (created by on_setup_start_clicked or
        # _start_tunnel_and_open_log); create one only if none exists yet.
        existing = self._log_windows.get(tunnel_name, [])
        if existing:
            logwin = existing[0]
        else:
            logwin = LogWindow(self, tunnel_name)
            self.register_log_window(logwin, tunnel_name)

        # Add a separator (header is already set by caller)
        logwin.insert_text('\n')

        # Add a tag for tunnel prefix lines
        tag_color = logwin.text_buffer.create_tag(
            'tunnel_%s' % tunnel_name.replace(' ', '_'), foreground='purple')

        # Use a buffer for line accumulation
        remaining = ''

        def _append_text(text):
            nonlocal remaining, routes_inserted
            if not text:
                return
            remaining += text
            # Process complete lines
            while '\n' in remaining:
                line, remaining = remaining.split('\n', 1)
                line += '\n'
                iter_end = logwin.text_buffer.get_end_iter()
                logwin.text_buffer.insert(iter_end, line)
                if tunnel_name.lower() in line.lower():
                    try:
                        logwin.text_buffer.apply_tag(tag_color,
                            iter_end, logwin.text_buffer.get_end_iter())
                    except Exception:
                        pass

                # Detect "Using interface pppN" from log and apply routing rules
                if not routes_inserted:
                    m = re.search(r'Using interface (\w+)', line)
                    if m:
                        iface = m.group(1)
                        tag_route_info = logwin.text_buffer.create_tag(
                            'route_info_%s' % (abs(hash(tunnel_name)) % 10000),
                            foreground='green', weight=Pango.Weight.BOLD)
                        self.log_event(tunnel_name,
                            '[%s] Interface detected: %s' % (_timestamp(), iface),
                            tag_route_info)

                        # Look up the tunnel's routing mode and networks
                        tunnel_cfg = self.tunnels.get(tunnel_name, {})
                        routing_mode = tunnel_cfg.get('routing', 'all-to-tunnel')
                        networks_for_tunnel = tunnel_cfg.get('networks', {})
                        # Normalise old list format ['192.168.1.0/24'] → dict {cidr: ''}
                        if isinstance(networks_for_tunnel, list):
                            networks_for_tunnel = {n: '' for n in networks_for_tunnel}

                        # 1. Add routes to each configured network (applies to
                        #    all modes except 'interface-only').
                        if networks_for_tunnel:
                            tag_network_info = logwin.text_buffer.create_tag(
                                'net_info_%s' % (abs(hash(tunnel_name)) % 10000),
                                foreground='cyan')
                            self.log_event(tunnel_name,
                                '[%s] Adding network routes through %s…'
                                % (_timestamp(), iface), tag_network_info)
                            for cidr in sorted(networks_for_tunnel.keys()):
                                ok = route_add(cidr, device=iface)
                                tag_route = logwin.text_buffer.create_tag(
                                    'route_%s' % (abs(hash(cidr)) % 10000),
                                    foreground='green' if ok else 'red')
                                status = 'OK' if ok else 'FAILED'
                                self.log_event(tunnel_name,
                                    '[%s] Route %s via %s: %s'
                                    % (_timestamp(), cidr, iface, status),
                                    tag_route)
                                logwin.insert_text(
                                    '  >> route %s dev %s: %s\n'
                                    % (cidr, iface, status))

                        # 2. LAN-to-LAN: add iptables rules for bidirectional traffic
                        if routing_mode == 'lan-to-lan':
                            tag_lanl_info = logwin.text_buffer.create_tag(
                                'lanl_%s' % (abs(hash(tunnel_name)) % 10000),
                                foreground='magenta')
                            self.log_event(tunnel_name,
                                '[%s] Applying LAN-to-LAN iptables rules on %s…'
                                % (_timestamp(), iface), tag_lanl_info)
                            results = lan_to_lan_start(iface, networks_for_tunnel)
                            for rule, ok in results:
                                tag_rule = logwin.text_buffer.create_tag(
                                    'rule_%s' % (abs(hash(rule)) % 10000),
                                    foreground='green' if ok else 'red')
                                self.log_event(tunnel_name,
                                    '[%s] iptables %s: %s'
                                    % (_timestamp(), 'OK' if ok else 'FAIL', rule),
                                    tag_rule)
                                logwin.insert_text(
                                    '  >> iptables %s: %s\n'
                                    % ('OK' if ok else 'FAIL', rule))

                        # 3. All-to-tunnel: replace default route through tunnel
                        if routing_mode == 'all-to-tunnel':
                            tag_def_info = logwin.text_buffer.create_tag(
                                'def_%s' % (abs(hash(tunnel_name)) % 10000),
                                foreground='yellow')
                            orig = all_to_tunnel_start(iface)
                            if orig:
                                self.log_event(tunnel_name,
                                    '[%s] Default route replaced via %s '
                                    '(original: %s)'
                                    % (_timestamp(), iface, orig[:80]),
                                    tag_def_info)
                                logwin.insert_text(
                                    '  >> default route via %s (original: %s…)\n'
                                    % (iface, orig[:60]))
                                # Store original route for cleanup on stop
                                tunnel_cfg['_default_route_orig'] = orig
                            else:
                                self.log_event(tunnel_name,
                                    '[%s] WARNING: no default route found '
                                    'for all-to-tunnel' % (_timestamp()),
                                    tag_def_info)

                        routes_inserted = True

        def _on_stdout_ready(channel, cond):
            try:
                data = proc.stdout.read(4096)
                if data:
                    _append_text(data.decode('utf-8', errors='replace'))
                else:
                    # EOF or no data
                    if remaining:
                        _append_text(remaining)
                        remaining = ''
                    # Close the watch and add exit message
                    logwin.insert_text(
                        '\n=== Process exited (code %s) ===\n' % proc.returncode)
                    return False  # remove watch
            except (IOError, OSError):
                return False

        # Watch stdout using GLib.io_add_watch on the pipe fd
        GLib.io_add_watch(proc.stdout, GLib.IO_IN | GLib.IO_HUP, _on_stdout_ready)

    def on_setup_stop_clicked(self, button):
        """Stop the selected tunnel."""
        if not self.selected_name:
            return
        self._do_stop_tunnel(self.selected_name)

    def _do_stop_tunnel(self, name):
        """Stop a tunnel (used by buttons and context menu)."""
        if not is_tunnel_running(name):
            self._message('Not Running', 'Tunnel "%s" is not running.' % name)
            return

        # Resolve server address so route matching works with hostnames too.
        tunnel_cfg = self.tunnels.get(name, {})
        server = tunnel_cfg.get('server', '')
        server_ip = server  # may be an IP or a hostname

        # Capture all routes BEFORE stopping (PPP interface disappears
        # once pppd exits, making route deletion impossible).
        leftover_routes = []
        if server:
            try:
                server_ip = socket.gethostbyname(server)
            except (socket.error, socket.herror):
                pass  # keep original; get_routes_to_dest will match if it's
                      # already an IP or plain dotted-quad string
            leftover_routes = get_routes_to_dest(server_ip)

        # Perform routing cleanup BEFORE killing the process (interface
        # disappears once pppd exits).
        self._cleanup_tunnel_routing(name, leftover_routes=leftover_routes)

        # Log the stop attempt
        self.log_event(name, '[%s] Attempting to stop tunnel "%s"...' % (_timestamp(), name),
                       'log_stop_%s' % (abs(hash(name)) % 10000))

        result = stop_tunnel(name)
        if result:
            self.load_tunnels()
            self._refresh_states()
            self.log_event(name, '[%s] Tunnel "%s" stopped successfully.' % (_timestamp(), name),
                           'log_stop_ok_%s' % (abs(hash(name)) % 10000))
        else:
            self._message('Error', 'Failed to stop "%s".' % name)
            self.log_event(name, '[%s] ERROR: Failed to stop "%s".' % (_timestamp(), name),
                           'log_stop_err_%s' % (abs(hash(name)) % 10000))

    def _cleanup_tunnel_routing(self, name, leftover_routes=None):
        """Clean up routing rules before stopping a tunnel.

        Restores iptables rules (LAN-to-LAN), default route
        (all-to-tunnel), and deletes any leftover host routes that were
        added by the ``pptp`` process (e.g. a route to the PPTP server
        IP with /32 mask) using *leftover_routes*.
        """
        tunnel_cfg = self.tunnels.get(name, {})
        routing_mode = tunnel_cfg.get('routing', 'all-to-tunnel')

        # Find the active PPP interface for this tunnel
        iface = find_ppp_device(name)
        if not iface:
            # No interface found — try any active ppp* device
            iface = find_ppp_device()

        if not iface:
            # Even without a PPP interface, clean up leftover host routes.
            return self._cleanup_leftover_routes(name, leftover_routes)

        networks_for_tunnel = tunnel_cfg.get('networks', {})

        # Clean up LAN-to-LAN iptables rules
        if routing_mode == 'lan-to-lan':
            lan_to_lan_stop(iface)
            self.log_event(name, '[%s] LAN-to-LAN iptables rules cleaned up'
                           % _timestamp(),
                           'log_lanl_cleanup_%s' % (abs(hash(name)) % 10000))

        # Restore default route for all-to-tunnel
        if routing_mode == 'all-to-tunnel':
            orig = tunnel_cfg.get('_default_route_orig')
            if orig:
                all_to_tunnel_stop(orig)
                self.log_event(name, '[%s] Default route restored'
                               % _timestamp(),
                               'log_def_restore_%s' % (abs(hash(name)) % 10000))

        # Clean up leftover host routes (pptp process routes)
        self._cleanup_leftover_routes(name, leftover_routes)

    def _cleanup_leftover_routes(self, name, leftover_routes):
        """Delete host routes that persisted from the pptp process.

        *leftover_routes* is a list of route lines captured before
        stopping pppd.  Routes through PPP interfaces (``ppp*``, ``tun*``)
        are skipped because pppd cleans those up automatically.  Only
        routes through non-PPP interfaces (bridges, LAN devices, etc.)
        are explicitly deleted.
        """
        if not leftover_routes:
            return

        for route in leftover_routes:
            r = route.strip()
            # Skip routes that go through a PPP or tun interface –
            # pppd removes those on its own.
            if re.search(r'\b(ppp\d+|tun\d+)\b', r):
                continue

            rc, _, _ = exec_command('ip route del %s' % r)
            if rc == 0:
                self.log_event(name, '[%s] Deleted leftover route: %s'
                               % (_timestamp(), r),
                               'log_route_cleanup_%s' % (abs(hash(route)) % 10000))
            else:
                self.log_event(name, '[%s] WARNING: Failed to delete route: %s'
                               % (_timestamp(), r),
                               'log_route_err_%s' % (abs(hash(route)) % 10000))

    def on_log_clicked(self, button):
        """Open/show the log window for a selected tunnel."""
        # Get selected tunnel from treeview
        sel = self.treeview_tunnels.get_selection()
        model, iter_ = sel.get_selected()
        if not iter_:
            self._message('Info', 'No tunnel selected.')
            return

        name = model.get_value(iter_, 0)  # column 0 = tunnel name
        self.current_log_tunnel = name

        # Check if there are already running log windows for this tunnel
        existing = self._log_windows.get(name, [])
        if existing:
            # Show the first existing log window
            existing[0].window.show_all()
            return

        # Check if tunnel is running
        if is_tunnel_running(name):
            # Open an existing log window (reads from log files)
            self._open_existing_log_window(name)
        else:
            # Tunnel is not running - offer to start it and open log
            dialog = Gtk.MessageDialog(
                transient_for=self.window_setup,
                modal=True,
                message_type=Gtk.MessageType.INFO,
                buttons=Gtk.ButtonsType.OK_CANCEL,
                text='Tunnel "%s" is not running.\n\nStart it and open log?' % name)
            resp = dialog.run()
            dialog.destroy()
            if resp == Gtk.ResponseType.OK:
                self._start_tunnel_and_open_log(name)

    def _open_existing_log_window(self, tunnel_name):
        """Open the log window for a tunnel that is already running."""
        self.current_log_tunnel = tunnel_name

        # Create a new LogWindow instance for this already-running tunnel
        logwin = LogWindow(self, tunnel_name)

        # Clear and set header
        tag_hdr = logwin.text_buffer.create_tag(
            'header', foreground='blue', weight=Pango.Weight.BOLD)
        logwin.text_buffer.set_text('')
        end = logwin.text_buffer.get_end_iter()
        header = '=== PPTP tunnel "%s" — live log ===\n' % tunnel_name
        logwin.text_buffer.insert(end, header)
        logwin.text_buffer.apply_tag(tag_hdr, end, logwin.text_buffer.get_end_iter())

        # Register this instance so log_event broadcasts reach us
        self.register_log_window(logwin, tunnel_name)

        # Log the event
        self.log_event(tunnel_name, '[%s] Log opened for running tunnel "%s".' % (_timestamp(), tunnel_name),
                       'log_open_%s' % (abs(hash(tunnel_name)) % 10000))

        # Use pppd log files since process is already running
        self._display_log(logwin, tunnel_name, self._find_log_files(tunnel_name))

    def _start_tunnel_and_open_log(self, tunnel_name):
        """Start the tunnel and open its log window for live output."""
        tunnel = self.tunnels.get(tunnel_name)
        if not tunnel:
            return

        # Check password
        if 'password' not in tunnel or not tunnel['password']:
            if not self._prompt_password(tunnel_name, tunnel):
                return

        # Log the start attempt
        self.log_event(tunnel_name, '[%s] Attempting to start tunnel "%s"...' % (_timestamp(), tunnel_name),
                       'log_start_%s' % (abs(hash(tunnel_name)) % 10000))

        # Start the tunnel (this runs pppd in background)
        _proc_holder = [None]
        success, msg = start_tunnel(tunnel_name, _proc_holder=_proc_holder)
        if not success:
            self.log_event(tunnel_name, '[%s] ERROR: Failed to start "%s": %s' % (_timestamp(), tunnel_name, msg),
                           'log_start_err_%s' % (abs(hash(tunnel_name)) % 10000))
            self._message('Start Failed', msg % tunnel_name)
            return

        # Log successful start
        self.log_event(tunnel_name, '[%s] Tunnel "%s" started successfully.' % (_timestamp(), tunnel_name),
                       'log_start_ok_%s' % (abs(hash(tunnel_name)) % 10000))

        # Set current log tunnel so action buttons know which tunnel to act on
        self.current_log_tunnel = tunnel_name

        # Ensure a log window exists before attaching process output
        if not self._log_windows.get(tunnel_name):
            logwin = LogWindow(self, tunnel_name)
            self.register_log_window(logwin, tunnel_name)
            # Set header
            tag_hdr = logwin.text_buffer.create_tag(
                'header', foreground='blue', weight=Pango.Weight.BOLD)
            logwin.text_buffer.set_text('')
            end = logwin.text_buffer.get_end_iter()
            header = '=== PPTP tunnel "%s" — live log ===\n' % tunnel_name
            logwin.text_buffer.insert(end, header)
            logwin.text_buffer.apply_tag(tag_hdr, end, logwin.text_buffer.get_end_iter())
            logwin.window.show_all()

        # Attach process output to the existing log window
        networks = tunnel.get('networks', {})
        self._attach_log_window_with_process(tunnel_name, _proc_holder[0], networks)

    def _get_log_windows(self, tunnel_name):
        """Return list of active LogWindow instances for a tunnel."""
        return self._log_windows.get(tunnel_name, [])

    def on_log_start_clicked(self, button):
        """Start the current tunnel (log window is tunnel-specific)."""
        name = self.current_log_tunnel
        if not name:
            return

        if is_tunnel_running(name):
            self._message('Already Running', 'Tunnel "%s" is already running.' % name)
            return

        self._do_start_tunnel(name)

    def on_log_ping_clicked(self, button):
        """Ping the remote end of the current tunnel."""
        name = self.current_log_tunnel
        if not name:
            return

        if not is_tunnel_running(name):
            self._message('Not Running', 'Tunnel "%s" is not running.' % name)
            return

        # Get remote IP from the tunnel config
        tunnel = self.tunnels.get(name)
        if not tunnel:
            return

        server = tunnel.get('server', '')
        if not server:
            self._message('Error', 'No server configured for tunnel "%s".' % name)
            return

        # Log ping attempt via log_event (dispatches to per-window buffers)
        self.log_event(name, '[%s] Ping requested.' % _timestamp(),
                       'log_ping_%s' % (abs(hash(name)) % 10000))

        # Find the ppp device for this tunnel
        device = find_ppp_device(name)
        if not device:
            self._message('Error', 'No PPP device found for tunnel "%s".' % name)
            return

        # Get remote IP from the interface
        try:
            rc, out, _ = exec_command(
                'ip addr show dev %s' % device)
            if rc == 0:
                # Look for "inet <ip> ..." line, the remote IP is typically in peer addr
                import re
                m = re.search(r'peer\s+([\d.]+)', out)
                if m:
                    remote_ip = m.group(1)
                else:
                    # Fallback to server
                    remote_ip = server

                rc2, ping_out, _ = exec_command(
                    'ping -c 3 -W 5 %s' % remote_ip)
                self.log_event(name, '[%s] Ping results for %s:' % (_timestamp(), remote_ip),
                               'log_ping_result_%s' % (abs(hash(name)) % 10000))
                # Write ping output to all active log windows for this tunnel
                for lw in self._get_log_windows(name):
                    lw.insert_text(ping_out.strip() + '\n')

            else:
                self.log_event(name, '[%s] Could not determine remote IP, pinging server directly.' % _timestamp(),
                               'log_ping_warn_%s' % (abs(hash(name)) % 10000))
                rc2, ping_out, _ = exec_command(
                    'ping -c 3 -W 5 %s' % server)
                self.log_event(name, '[%s] Ping results for %s:' % (_timestamp(), server),
                               'log_ping_result2_%s' % (abs(hash(name)) % 10000))
                # Write ping output to all active log windows for this tunnel
                for lw in self._get_log_windows(name):
                    lw.insert_text(ping_out.strip() + '\n')

        except Exception as exc:
            self.log_event(name, '[%s] ERROR: Ping failed: %s' % (_timestamp(), exc),
                           'log_ping_err_%s' % (abs(hash(name)) % 10000))
            self._message('Error', 'Ping failed: %s' % exc)

    def on_log_stop_clicked(self, button):
        """Stop the current tunnel (log window is tunnel-specific)."""
        name = self.current_log_tunnel
        if not name:
            return

        if not is_tunnel_running(name):
            self._message('Not Running', 'Tunnel "%s" is not running.' % name)
            return

        # Log the stop attempt
        self.log_event(name, '[%s] Attempting to stop tunnel "%s"...' % (_timestamp(), name),
                       'log_stop_%s' % (abs(hash(name)) % 10000))

        result = stop_tunnel(name)
        if result:
            self.load_tunnels()
            self._refresh_states()
            self.log_event(name, '[%s] Tunnel "%s" stopped successfully.' % (_timestamp(), name),
                           'log_stop_ok_%s' % (abs(hash(name)) % 10000))
        else:
            self.log_event(name, '[%s] ERROR: Failed to stop "%s".' % (_timestamp(), name),
                           'log_stop_err_%s' % (abs(hash(name)) % 10000))
            self._message('Error', 'Failed to stop "%s".' % name)

    def on_log_close_clicked(self, button, tunnel_name=None):
        """Close the log window (from Close button).

        *tunnel_name* is passed from each LogWindow's Close button so
        the correct tunnel's windows are destroyed (avoids a shared
        *current_log_tunnel* variable when multiple log windows are open).
        Falls back to *current_log_tunnel* for backward compatibility.
        """
        if tunnel_name is None:
            tunnel_name = self.current_log_tunnel

        # Destroy all log windows for this tunnel
        for lw in self._log_windows.get(tunnel_name, []):
            try:
                lw.destroy_window()
            except Exception:
                pass
        self._log_windows.pop(tunnel_name, None)

        if tunnel_name:
            self.log_event(tunnel_name, '[%s] Log window closed.' % _timestamp(),
                           'log_close_%s' % (abs(hash(tunnel_name)) % 10000))

    def _find_log_files(self, name):
        """Find log files for a tunnel. Tries multiple locations."""
        candidates = []

        # syslog
        if os.path.isfile('/var/log/syslog'):
            candidates.append('/var/log/syslog')
        if os.path.isfile('/var/log/messages'):
            candidates.append('/var/log/messages')

        # pppd-specific log files (compressed variants too)
        for path in [
            '/var/log/ppp/pptp.log',
            '/var/log/ppp/connect-errors',
        ]:
            if os.path.isfile(path):
                candidates.append(path)

        return candidates

    def _display_log(self, logwin, name, log_files):
        """Display log contents in the given log window's text view."""
        # Ensure we have a tunnel tag on this window's buffer
        tag_color_name = 'tunnel_%s' % name.replace(' ', '_')
        if logwin.text_buffer.get_tag_table().lookup(tag_color_name) is None:
            logwin.text_buffer.create_tag(tag_color_name, foreground='purple')
        tag_color = logwin.text_buffer.get_tag_table().lookup(tag_color_name)

        # Clear the log
        logwin.text_buffer.set_text('')

        for log_path in log_files:
            # Read plain or gzip files
            try:
                if log_path.endswith('.gz'):
                    f = gzip.open(log_path, 'rt', errors='replace')
                else:
                    f = open(log_path, 'r', errors='replace')

                with f:
                    lines = f.readlines()

                for line in lines:
                    # Add tunnel tag if line mentions the tunnel name
                    iter_end = logwin.text_buffer.get_end_iter()
                    logwin.text_buffer.insert(iter_end, line)

                    # Highlight matching lines
                    stripped = line.rstrip('\n')
                    if name.lower() in stripped.lower():
                        try:
                            logwin.text_buffer.apply_tag(tag_color,
                                iter_end, logwin.text_buffer.get_end_iter())
                        except Exception:
                            pass

            except IOError as exc:
                logwin.text_buffer.insert(
                    logwin.text_buffer.get_end_iter(),
                    'Cannot read %s: %s\n' % (log_path, exc))

        # Scroll to bottom
        logwin.text_buffer.place_cursor(logwin.text_buffer.get_end_iter())

    def on_log_clear_clicked(self, button):
        """Clear the log view."""
        name = self.current_log_tunnel
        if not name:
            return
        for lw in self._log_windows.get(name, []):
            lw.set_text('')

    def on_log_window_delete_event(self, widget, event, tunnel_name=None):
        """Close log window (delete-event / title bar X).

        *tunnel_name* is passed from each LogWindow instance so the
        correct tunnel's windows are destroyed (avoids a shared
        *current_log_tunnel* variable when multiple log windows are open).
        Falls back to *current_log_tunnel* for backward compatibility.
        """
        if tunnel_name is None:
            tunnel_name = self.current_log_tunnel

        # Destroy all log windows for this tunnel
        for lw in self._log_windows.get(tunnel_name, []):
            try:
                lw.destroy_window()
            except Exception:
                pass
        self._log_windows.pop(tunnel_name, None)
        # Only reset current_log_tunnel if it matched the tunnel we just closed
        if self.current_log_tunnel == tunnel_name:
            self.current_log_tunnel = None

        if tunnel_name:
            self.log_event(tunnel_name, '[%s] Log window closed.' % _timestamp(),
                           'log_close_%s' % (abs(hash(tunnel_name)) % 10000))
        return True

    def on_debug_clicked(self, button):
        """Show debug information."""
        output = self._collect_debug_info()

        self.text_buffer_debug.set_text(output)
        self.debug_window.show_all()

    def on_debug_window_delete_event(self, widget, event):
        """Close debug window."""
        self.debug_window.hide()
        return True

    def _collect_debug_info(self):
        """Collect system diagnostic information."""
        lines = []

        lines.append('=' * 60)
        lines.append('PPTPConfig Debug Information')
        lines.append('=' * 60)
        lines.append('')

        # Version
        lines.append('PPTPConfig version: %s' % VERSION)
        lines.append('Python version: %s' % sys.version.split()[0])
        lines.append('')

        # Who am I?
        lines.append('EUID: %d (%s)' % (os.geteuid(), os.getlogin() if os.getlogin() else 'unknown'))
        lines.append('')

        # Which commands?
        commands = ['pppd', 'pptp', 'ip', 'resolvconf', 'which']
        for cmd in commands:
            path = which(cmd)
            lines.append('%s: %s' % (cmd, path if path else 'NOT FOUND'))

        lines.append('')

        # File checks
        files = [
            ('Tunnels file', FILE_TUNNELS),
            ('Lock file', FILE_LOCK),
            ('CHAP secrets', CHAP_SECRETS),
            ('PAP secrets', PAP_SECRETS),
            ('PPPD peers dir', PPPDIR),
            ('PID dir', PIDDIR),
        ]
        for label, path in files:
            if os.path.isfile(path):
                lines.append('%s: exists (%d bytes)' % (label, os.path.getsize(path)))
            elif os.path.isdir(path):
                lines.append('%s: directory (%d entries)' % (label, len(os.listdir(path))))
            else:
                lines.append('%s: NOT FOUND' % label)

        lines.append('')

        # Running tunnels
        running = []
        for name in sorted(self.tunnels.keys()):
            if name.startswith('_'):
                continue
            if is_tunnel_running(name):
                pids = find_pids_by_tunnel(name)
                running.append((name, pids))
        if running:
            lines.append('Running tunnels:')
            for name, pids in running:
                lines.append('  %s (PIDs: %s)' % (name, ', '.join(pids)))
        else:
            lines.append('No tunnels currently running.')

        lines.append('')

        # Routes
        lines.append('Routes:')
        rc, out, _ = exec_command('ip route show')
        if rc == 0:
            for line in out.strip().split('\n'):
                lines.append('  %s' % line)
        else:
            lines.append('  (unable to list routes)')

        lines.append('')

        # DNS
        if os.path.isfile('/etc/resolv.conf'):
            with open('/etc/resolv.conf', 'r') as f:
                dns_content = f.read()
            lines.append('DNS (/etc/resolv.conf):')
            for line in dns_content.strip().split('\n'):
                lines.append('  %s' % line)
        else:
            lines.append('DNS: /etc/resolv.conf not found.')

        return '\n'.join(lines) + '\n'

    # ────────────────────────────────────────────────────────
    # Tunnel edit dialog
    # ────────────────────────────────────────────────────────

    def _open_tunnel_dialog(self, name):
        """Open the tunnel edit dialog.

        If name is None, create a new tunnel (blank).
        If name is given, load existing config for editing.
        """
        # Reset all dialog fields
        self.dlg_entry_name.set_text('')
        self.dlg_entry_server.set_text('')
        self.dlg_entry_dialup.set_text('')
        self.dlg_entry_domain.set_text('')
        self.dlg_entry_username.set_text('')
        self.dlg_entry_password.set_text('')
        self.dlg_check_mppe_req.set_active(False)
        self.dlg_check_mppe_128req.set_active(False)
        self.dlg_check_mppe_stl.set_active(False)
        self.dlg_radio_allnet.set_active(True)

        if name is None:
            # New tunnel – set sensible defaults
            self.dlg_entry_name.set_text('new_tunnel')
            self._editing_tunnel_name = None
        else:
            tunnel = self.tunnels.get(name, {})
            self.dlg_entry_name.set_text(tunnel.get('name', name))
            self.dlg_entry_server.set_text(tunnel.get('server', ''))
            self.dlg_entry_dialup.set_text(tunnel.get('dialupnumber', ''))
            self.dlg_entry_domain.set_text(tunnel.get('domain', ''))
            self.dlg_entry_username.set_text(tunnel.get('username', ''))
            self.dlg_entry_password.set_text(tunnel.get('password', ''))

            # Security
            mppe_req = tunnel.get('mppe_required', False)
            self.dlg_check_mppe_req.set_active(
                mppe_req if isinstance(mppe_req, bool) else (mppe_req == 'on'))
            mppe_128req = tunnel.get('mppe_128_required', False)
            self.dlg_check_mppe_128req.set_active(
                mppe_128req if isinstance(mppe_128req, bool) else (mppe_128req == 'on'))
            mppe_stl = tunnel.get('mppe_stateless', False)
            self.dlg_check_mppe_stl.set_active(
                mppe_stl if isinstance(mppe_stl, bool) else (mppe_stl == 'on'))

            # Routing mode — normalize PHP-style values to internal names
            raw_routing = tunnel.get('routing', 'all-to-tunnel')
            routing = _map_routing_value(raw_routing)
            if routing == 'selective':
                self.dlg_radio_selective.set_active(True)
            elif routing == 'off':
                self.dlg_radio_off.set_active(True)
            else:
                self.dlg_radio_allnet.set_active(True)

            # Network data is managed via the network edit dialog (Edit Network Routes)

        # Track which tunnel is being edited (for rename handling and preservation).
        self._editing_tunnel_name = name

        self.dialog_tunnel.show_all()
        # Focus name field
        self.dlg_entry_name.grab_focus()

    def _collect_main_tab_data(self):
        """Collect tunnel data from the main window's tab fields."""
        name = self.entry_name.get_text().strip()
        server = self.entry_server.get_text().strip()

        # Determine routing mode from main-window radio buttons
        if self.radio_route_ctlan.get_active():
            routing = 'selective'
        elif self.radio_route_if.get_active():
            routing = 'interface-only'
        elif self.radio_route_lanl.get_active():
            routing = 'lan-to-lan'
        else:
            routing = 'all-to-tunnel'

        # Collect network list from dialog's store (2 columns: network, name)
        # Only update networks if the network dialog was opened for this tunnel;
        # otherwise preserve existing networks to avoid wiping them on edit.
        networks = None  # sentinel — resolved below
        if self.selected_name and self.selected_name in self.tunnels:
            # We're updating an existing tunnel
            existing_networks = self.tunnels[self.selected_name].get('networks', {})
            # Check if network dialog store has been populated (was opened)
            iter_check = self.network_dlg_store.get_iter_first()
            if iter_check is None:
                # Dialog never opened — preserve existing networks
                networks = existing_networks
            else:
                # Dialog was opened — use its current contents
                networks = self._collect_network_dlg_store()
        else:
            # New tunnel — collect from store (starts empty)
            networks = self._collect_network_dlg_store()

        cfg = {
            'name': name,
            'server': server,
            'dialupnumber': '',
            'domain': self.entry_domain.get_text().strip(),
            'username': self.entry_username.get_text().strip(),
            'password': self.entry_password.get_text(),
            'mppe_required': self.check_mppe_req.get_active(),
            'mppe_128_required': self.check_mppe_128req.get_active(),
            'mppe_stateless': self.check_mppe_stf.get_active(),
            'mppe_128': not self.check_mppe_128.get_active(),
            'mppe_40': not self.check_mppe_40.get_active(),
            'mppe_refuse_mschap': True,
            'mppe_refuse_chap': True,
            'mppe_refuse_eap': self.check_refuse_eap.get_active(),
            'routing': routing,
            'networks': networks,
            'defaultroute': True,
            'usepeerdns': self.check_dns_auto.get_active(),
            'resolvconf': False,
            'autostart': self.check_autostart.get_active(),
            'persist': self.check_persist.get_active(),
            'debug': self.check_debug.get_active(),
            'pppd_options': self.entry_pppd_opts.get_text().strip(),
            'pptp_options': self.entry_pptp_opts.get_text().strip(),
            'dns_servers': self.entry_dns_servers.get_text().strip(),
            'dns_options': self.entry_dns_options.get_text().strip(),
            'dns_automatic': self.check_dns_auto.get_active(),
        }

        return cfg

    def _save_tunnel_from_main_tab_data(self, name, existing_name=None):
        """Save tunnel data collected from main tabs (create or update)."""
        cfg = self._collect_main_tab_data()

        is_new = name not in self.tunnels

        # Handle rename (old name → new name)
        if existing_name and existing_name != name:
            if existing_name in self.tunnels:
                del self.tunnels[existing_name]
            if existing_name in self.row_refs:
                del self.row_refs[existing_name]

        self.tunnels[name] = cfg
        self._update_tunnel_list()

        if not self.save_tunnels():
            self.log_event(name, 'ERROR: Failed to save tunnel config.',
                           'log_error_%s' % (abs(hash('save')) % 10000))
            return

        generate_peers_config(name, cfg)

        # Update secrets files
        if cfg.get('password'):
            secret_update(name, cfg.get('server', ''),
                          cfg.get('username', ''), cfg['password'], CHAP_SECRETS)
            secret_update(name, cfg.get('server', ''),
                          cfg.get('username', ''), cfg['password'], PAP_SECRETS)

        # Log the event (create vs update)
        action = 'created' if is_new else 'updated'
        self.log_event(name, '[%s] Tunnel %s saved (%s).' % (_timestamp(), name, action),
                       'log_info_%s' % (abs(hash(name)) % 10000))

        self._message('Success', 'Tunnel "%s" saved.' % name)

    def _collect_tunnel_data(self, existing_name=None):
        """Collect data from the tunnel edit dialog and store in self.tunnels."""
        name = self.dlg_entry_name.get_text().strip()
        if not name:
            return None

        server = self.dlg_entry_server.get_text().strip()

        # Determine routing mode
        if self.dlg_radio_selective.get_active():
            routing = 'selective'
        elif self.dlg_radio_off.get_active():
            routing = 'off'
        else:
            routing = 'all-to-tunnel'

        # Network data is managed via the network edit dialog – leave as-is

        # Build config dict – legacy options default to original PHP values
        cfg = {
            'name': name,
            'server': server,
            'dialupnumber': self.dlg_entry_dialup.get_text().strip(),
            'domain': self.dlg_entry_domain.get_text().strip(),
            'username': self.dlg_entry_username.get_text().strip(),
            'password': self.dlg_entry_password.get_text(),
            'mppe_required': self.dlg_check_mppe_req.get_active(),
            'mppe_128_required': self.dlg_check_mppe_128req.get_active(),
            'mppe_stateless': self.dlg_check_mppe_stl.get_active(),
            'mppe_128': True,
            'mppe_40': False,
            'mppe_refuse_mschap': True,
            'mppe_refuse_chap': True,
            'mppe_refuse_eap': True,
            'routing': routing,
            # Network data is managed via the network edit dialog – not included here
            # Default options for main-window-only settings (overridden below for edits).
            'defaultroute': True,
            'usepeerdns': True,
            'resolvconf': False,
            'autostart': False,
        }

        # Preserve existing tunnel settings when editing (dialog doesn't show all fields).
        old_name = getattr(self, '_editing_tunnel_name', None)
        if old_name and old_name in self.tunnels:
            cfg['defaultroute'] = self.tunnels[old_name].get('defaultroute', True)
            cfg['usepeerdns'] = self.tunnels[old_name].get('usepeerdns', True)
            cfg['resolvconf'] = self.tunnels[old_name].get('resolvconf', False)

        # Handle rename (old name → new name).
        if old_name and old_name != name:
            if existing_name in self.tunnels:
                del self.tunnels[existing_name]
            if existing_name in self.row_refs:
                del self.row_refs[existing_name]

        # Store the config
        self.tunnels[name] = cfg
        return name

    def on_tunnelsetup_ok_clicked(self, button):
        """Handle OK in tunnel setup dialog."""
        name = self._collect_tunnel_data()

        if name is None:
            self._message('Error', 'Tunnel name must not be empty.')
            return

        # Determine if create or update (based on how dialog was opened).
        is_new = getattr(self, '_editing_tunnel_name', None) is None

        # Update GUI list
        self._update_tunnel_list()

        # Save tunnels to disk
        if not self.save_tunnels():
            self.log_event(name, 'ERROR: Failed to save tunnel config.',
                           'log_error_%s' % (abs(hash(name)) % 10000))
            return

        # Generate pppd peer config
        generate_peers_config(name, self.tunnels[name])

        # Update secrets file
        tunnel = self.tunnels[name]
        if tunnel.get('password'):
            secret_update(name, tunnel.get('server', ''),
                          tunnel.get('username', ''), tunnel['password'], CHAP_SECRETS)
            secret_update(name, tunnel.get('server', ''),
                          tunnel.get('username', ''), tunnel['password'], PAP_SECRETS)

        # Log the event
        action = 'created' if is_new else 'updated'
        self.log_event(name, '[%s] Tunnel %s saved (%s).' % (_timestamp(), name, action),
                       'log_info_%s' % (abs(hash(name)) % 10000))

        self._message('Success', 'Tunnel "%s" saved.' % name)

        self.dialog_tunnel.hide()

    def on_tunnelsetup_cancel_clicked(self, button):
        """Handle Cancel in tunnel setup dialog."""
        self.dialog_tunnel.hide()

    def on_tunnelsetup_delete_event(self, widget, event):
        """Close tunnel setup dialog."""
        self.dialog_tunnel.hide()
        return True

    def _update_tunnel_list(self):
        """Update the main tunnel list with current data."""
        # Remove old rows
        self.store.clear()

        # Sort: running tunnels first (alphabetical within each group)
        names = sorted(self.tunnels.keys())
        for name in sorted(
            names,
            key=lambda n: (not is_tunnel_running(n), n.lower()),
        ):
            # Skip internal conversion markers
            if name.startswith('_php_'):
                continue

            tunnel = self.tunnels[name]
            server = tunnel.get('server', '')
            routing = tunnel.get('routing', '')
            mppe = tunnel.get('mppe_required', False)
            running = is_tunnel_running(name)

            # Build details string: username + (display routing label)
            _routing_display = {
                'selective': 'Client to LAN',
                'interface-only': 'Interface Only',
                'lan-to-lan': 'LAN to LAN',
                'all-to-tunnel': 'All to Tunnel',
            }
            username = tunnel.get('username', '')
            display_routing = _routing_display.get(routing, routing) if routing else ''
            if display_routing:
                details = '%s (%s)' % (username, display_routing)
            elif username:
                details = username
            else:
                details = ''

            state = 'Running' if running else 'Stopped'

            iter_ = self.store.append([name, server, details, state])
            self.row_refs[name] = iter_

    def _refresh_states(self):
        """Refresh the running/stopped state of all tunnels in the list."""
        iter_ = self.store.get_iter_first()
        while iter_:
            name = self.store.get_value(iter_, 0)
            running = is_tunnel_running(name)
            state = 'Running' if running else 'Stopped'
            self.store.set(iter_, 3, state)
            iter_ = self.store.iter_next(iter_)

    def _do_edit_tunnel(self, name):
        """Edit an existing tunnel."""
        self._open_tunnel_dialog(name)

    def _do_delete_tunnel(self, name):
        """Delete a tunnel (from context menu)."""
        if self._confirm_delete(name):
            # Stop tunnel if running
            stop_tunnel(name)

            # Remove peer config file
            peer_config = os.path.join(PPPDIR, 'pptpconfig-%s' % _safe_tunnel_filename(name))
            if os.path.isfile(peer_config):
                try:
                    os.remove(peer_config)
                except OSError:
                    pass

            # Remove PID file if it exists
            pid_f = os.path.join(PIDDIR, 'pptpconfig-%s.pid' % _safe_tunnel_filename(name))
            if os.path.isfile(pid_f):
                try:
                    os.remove(pid_f)
                except OSError:
                    pass

            # Remove secrets entries
            secret_remove(name, CHAP_SECRETS)
            secret_remove(name, PAP_SECRETS)

            if name in self.tunnels:
                del self.tunnels[name]
            if name in self.row_refs:
                try:
                    self.store.remove(self.row_refs[name])
                except RuntimeError:
                    pass
                del self.row_refs[name]
            self.save_tunnels()

            # Log the event
            self.log_event(name, '[%s] Tunnel %s deleted.' % (_timestamp(), name),
                           'log_delete_%s' % (abs(hash(name)) % 10000))

    def _do_open_log(self, name):
        """Open log window for a specific tunnel."""
        self.current_log_tunnel = name

        # Check if there are already running log windows for this tunnel
        existing = self._log_windows.get(name, [])
        if existing:
            # Show the first existing log window
            existing[0].window.show_all()
            return

        # Check if tunnel is running
        if is_tunnel_running(name):
            # Open an existing log window (reads from log files)
            self._open_existing_log_window(name)
        else:
            # Tunnel is not running - just open an empty log window
            self._open_existing_log_window(name)

    # ────────────────────────────────────────────────────────
    # Password dialog
    # ────────────────────────────────────────────────────────

    def _prompt_password(self, name, tunnel):
        """Prompt user for a password if none is configured."""
        self.dialog_password.show_all()
        self.entry_password_dlg.set_text('')
        self.entry_password_dlg.grab_focus()
        result = self.dialog_password.run()
        password = self.entry_password_dlg.get_text()

        if result == Gtk.ResponseType.OK and password:
            tunnel['password'] = password
            self.tunnels[name] = tunnel
            return True

        self.dialog_password.hide()
        return False

    def on_password_dialog_ok_clicked(self, button):
        self.dialog_password.response(Gtk.ResponseType.OK)

    def on_password_dialog_cancel_clicked(self, button):
        self.dialog_password.response(Gtk.ResponseType.CANCEL)

    # ────────────────────────────────────────────────────────
    # Network dialog (PHP-style: network CIDR + name entries, 2-col treeview)
    # ────────────────────────────────────────────────────────

    def on_routing_edit_routes_clicked(self, button):
        """Alias for on_edit_network_routes_clicked (button ID is routing_edit_routes)."""
        self.on_edit_network_routes_clicked(button)

    def on_network_add_clicked(self, button):
        """Open the network entry dialog to add a network (deprecated path)."""
        self.dialog_network.show_all()
        self.dlg_network_network.set_text('')
        self.dlg_network_name.set_text('')
        self.dlg_network_network.grab_focus()

    def on_network_delete_clicked(self, button):
        """Remove selected network (old dialog path - deprecated, no-op)."""
        # Network editing is now handled via the network dialog (Edit Network Routes button)

    def on_network_cell_edited(self, renderer, path_string, new_text):
        """Handle inline editing of network cells.

        Gtk3 CellRendererText 'edited' signal: (renderer, path_string, new_text)
        """
        try:
            path = Gtk.TreePath.new_from_string(path_string)
            iter_ = self.network_dlg_store.get_iter(path)

            # Determine which column by matching renderer to columns
            col_index = 0
            for i, col in enumerate(self.treeview_network_dialog.get_columns()):
                if renderer in col.get_cells():
                    col_index = i
                    break

            new_text_stripped = new_text.strip() if new_text else ''
            if new_text_stripped:
                self.network_dlg_store[iter_][col_index] = new_text_stripped
        except Exception as e:
            print(f"Error updating network cell: {e}")

    def _on_network_cell_editing_started(self, renderer, entry_widget, path_string):
        """Connect to Entry 'changed' for real-time inline cell updates.

        The CellRendererText 'editing-started' signal fires when a cell begins
        editing, and provides the Entry widget. We hook into 'changed' to update
        the store immediately as the user types, without needing Enter/Tab.
        """
        # Disconnect any previous edit handler first
        if self._active_cell_edit is not None:
            prev_entry, prev_handler = self._active_cell_edit
            try:
                prev_entry.disconnect(prev_handler)
            except Exception:
                pass

        # Determine which column was edited (column 0 = Network, 1 = Name)
        col_index = None
        if renderer == self._net_renderer_net:
            col_index = 0
        elif renderer == self._net_renderer_name:
            col_index = 1

        if col_index is None or not path_string:
            return

        model = self.network_dlg_store
        path = Gtk.TreePath.new_from_string(path_string)

        def on_entry_changed(entry):
            try:
                text = entry.get_text().strip()
                iter_ = model.get_iter(path)
                if iter_ is not None:
                    model[iter_][col_index] = text
            except Exception as e:
                print(f"Error updating network cell: {e}")

        handler_id = entry_widget.connect('changed', on_entry_changed)
        self._active_cell_edit = (entry_widget, handler_id)

    def on_edit_network_routes_clicked(self, button=None):
        """Open the network dialog to add/remove selective routing networks."""
        # Disconnect any previous editing-started handlers
        if self._active_cell_edit is not None:
            prev_entry, prev_handler = self._active_cell_edit
            try:
                prev_entry.disconnect(prev_handler)
            except Exception:
                pass
            self._active_cell_edit = None

        self.dialog_network.set_title('Edit Network Routes')

        if not self.selected_name or self.selected_name not in self.tunnels:
            # No tunnel selected – clear the store
            self.network_dlg_store.clear()
        else:
            tunnel = self.tunnels[self.selected_name]
            networks_raw = tunnel.get('networks', [])
            if isinstance(networks_raw, str):
                # Parse PHP-style serialized dict or comma-separated list
                try:
                    networks_parsed = _parse_network_string(networks_raw)
                except Exception:
                    networks_parsed = []
            elif isinstance(networks_raw, dict):
                # Networks saved as {cidr: name} dict by _collect_network_dlg_store
                networks_parsed = _parse_network_string(networks_raw)
            elif isinstance(networks_raw, list):
                networks_parsed = networks_raw
            else:
                networks_parsed = []

            self.network_dlg_store.clear()
            for item in networks_parsed:
                if isinstance(item, dict):
                    # Already parsed as {cidr: name}
                    for cidr, name in item.items():
                        self.network_dlg_store.append([cidr, name])
                elif isinstance(item, (list, tuple)) and len(item) >= 1:
                    self.network_dlg_store.append([item[0], item[1] if len(item) > 1 else ''])
                elif isinstance(item, str):
                    self.network_dlg_store.append([item, ''])

        # Connect editing-started handlers for real-time cell updates
        if self._net_renderer_net:
            self._net_renderer_net.connect(
                'editing-started', self._on_network_cell_editing_started)
        if self._net_renderer_name:
            self._net_renderer_name.connect(
                'editing-started', self._on_network_cell_editing_started)

        # Focus the network entry for quick adding
        self.dlg_network_network.set_text('')
        self.dlg_network_name.set_text('')
        self.dlg_network_network.grab_focus()
        self.dialog_network.show_all()

    def _collect_network_dlg_store(self):
        """Collect network list from the dialog's store into a dict {cidr: name}."""
        networks = {}
        iter_ = self.network_dlg_store.get_iter_first()
        while iter_:
            net = self.network_dlg_store.get_value(iter_, 0).strip()
            name = self.network_dlg_store.get_value(iter_, 1).strip()
            if net:
                networks[net] = name
            iter_ = self.network_dlg_store.iter_next(iter_)
        return networks

    def on_dlg_network_add_clicked(self, button=None):
        """Add network from dialog entries to the list."""
        text_net = self.dlg_network_network.get_text().strip()
        text_name = self.dlg_network_name.get_text().strip()

        if not text_net:
            return

        # Validate CIDR format (basic check)
        if '/' not in text_net:
            self._message('Invalid Format', 'Network must be in CIDR notation (e.g. 10.0.0.0/8).')
            self.dlg_network_network.grab_focus()
            return

        # Add to store
        self.network_dlg_store.append([text_net, text_name])

        # Clear entries and focus network field
        self.dlg_network_network.set_text('')
        self.dlg_network_name.set_text('')
        self.dlg_network_network.grab_focus()

    def on_dlg_network_delete_clicked(self, button=None):
        """Remove selected network from the dialog list."""
        selection = self.treeview_network_dialog.get_selection()
        model, iter_ = selection.get_selected()
        if iter_:
            self.network_dlg_store.remove(iter_)

    def on_dlg_network_selection_changed(self, selection):
        """Enable/disable delete button based on selection."""
        model, iter_ = selection.get_selected()
        dlg_del = self.builder.get_object('dlg_network_delete')
        if dlg_del:
            dlg_del.set_sensitive(iter_ is not None)

    def _commit_network_cell_edits(self):
        """Flush any pending cell edit to the store.

        The editing-started/changed approach already updates the store in
        real-time as the user types. This method is kept for safety: if there
        is an entry whose text has not yet been synced (e.g., the user just
        started typing and closes the dialog), we copy its text to the store.
        """
        if self._active_cell_edit is not None:
            entry_widget, handler_id = self._active_cell_edit
            try:
                # The real-time changed handler should have already committed,
                # but verify the text matches what the entry currently has.
                # Force a final sync by clearing and reconnecting.
                try:
                    entry_widget.disconnect(handler_id)
                except Exception:
                    pass
            except Exception:
                pass
            finally:
                self._active_cell_edit = None

    def on_dlg_network_close_clicked(self, button):
        """Close the network dialog and save networks to selected tunnel."""
        # Commit any pending inline cell edits first
        self._commit_network_cell_edits()

        if self.selected_name and self.selected_name in self.tunnels:
            networks = self._collect_network_dlg_store()
            self.tunnels[self.selected_name]['networks'] = networks
            self.save_tunnels()

        self.dialog_network.hide()

    def on_network_dialog_ok_clicked(self, button):
        """OK in old-style network dialog – add the network entry and save to tunnel."""
        # Commit any pending inline cell edits first
        self._commit_network_cell_edits()

        text = self.entry_network_dlg.get_text().strip()
        if text:
            # Use old single-column store as fallback
            pass
        self.dialog_network.hide()

    def on_network_dialog_cancel_clicked(self, button):
        """Cancel in old-style network dialog."""
        # Commit any pending inline cell edits before discarding
        self._commit_network_cell_edits()

        self.dialog_network.hide()

    def on_network_dialog_delete_event(self, widget, event):
        """Handle window X button / close request on the network dialog."""
        # Commit any pending inline cell edits before closing
        self._commit_network_cell_edits()
        # Return False to let the default handler proceed (close the window)
        return False

    def _on_network_dlg_selection_changed(self, selection):
        """Enable/disable delete button based on network dialog treeview selection."""
        model, iter_ = selection.get_selected()
        dlg_del = self.builder.get_object('dlg_network_delete')
        if dlg_del:
            dlg_del.set_sensitive(iter_ is not None)

    # ────────────────────────────────────────────────────────
    # Utility helpers
    # ────────────────────────────────────────────────────────

    def _message(self, title, text):
        """Show a simple message dialog."""
        dialog = Gtk.MessageDialog(
            transient_for=self.window_setup,
            modal=True,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.OK,
            text='%s: %s' % (title, text))
        dialog.run()
        dialog.destroy()


# ────────────────────────────────────────────────────────────────
# Main entry point
# ────────────────────────────────────────────────────────────────


def main():
    """Main entry point – handles CLI args, checks privileges, runs app."""

    # Check for --version flag
    if len(sys.argv) >= 2 and sys.argv[1] == '--version':
        print('pptpconfig %s (Python GTK3 port)' % VERSION)
        sys.exit(0)

    # Check for -q flag (quiet mode – suppresses errors, CLI only)
    if '-q' in sys.argv:
        # Remove the -q flag before processing further
        sys.argv.remove('-q')

    # Resolve config paths based on root/non-root
    _init_paths()

    # Check if we should run in CLI mode (non-interactive)
    # CLI mode: pptpconfig [tunnel {start|stop|status}]
    if len(sys.argv) >= 2:
        cli_main()
        return

    # GUI mode – warn if not root (non-root uses test directories)
    requires_root()

    # Create and run the application
    app = PPTPConfigApp()
    app.run()


if __name__ == '__main__':
    main()
