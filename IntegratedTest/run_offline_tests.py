"""Run pilot tests without an external network connection or existing DB."""
import ipaddress
import os
from pathlib import Path
import socket
import sys
import tempfile

base = Path(__file__).resolve().parent
sys.path.insert(0, str(base / '.pilot-test-deps'))
os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] = '1'
os.environ['STREAMLIT_BROWSER_GATHER_USAGE_STATS'] = 'false'
os.environ.pop('GOOGLE_MAPS_API_KEY', None)
os.environ.pop('ROUTES_PILOT_OFFLINE', None)
os.environ['ROUTES_PILOT_BASELINE_TEST'] = '1'
original_connect = socket.socket.connect
original_connect_ex = socket.socket.connect_ex
original_getaddrinfo = socket.getaddrinfo


def check(address):
    if not isinstance(address, tuple):
        raise OSError('Non-loopback connection blocked by Routes test runner')
    host, port = address[:2]
    try:
        local = ipaddress.ip_address(host).is_loopback
    except (TypeError, ValueError):
        local = host in ('localhost', None)
    if not local or port == 11435:
        raise OSError('External connections and local Ollama are blocked during tests')


def connect(channel, address):
    check(address)
    return original_connect(channel, address)


def connect_ex(channel, address):
    check(address)
    return original_connect_ex(channel, address)


def getaddrinfo(host, port, *a, **k):
    check((host, port))
    return original_getaddrinfo(host, port, *a, **k)


socket.socket.connect = connect
socket.socket.connect_ex = connect_ex
socket.getaddrinfo = getaddrinfo

with tempfile.TemporaryDirectory(prefix='routes-pilot-test-', ignore_cleanup_errors=True) as temp:
    os.environ['ROUTES_DB_PATH'] = str(Path(temp) / 'routes.db')
    os.environ['ROUTES_REQUEST_JOURNAL_PATH'] = str(Path(temp) / 'journal.db')
    import pytest
    sys.exit(pytest.main(['-q', '-p', 'no:cacheprovider', *sys.argv[1:]]))
