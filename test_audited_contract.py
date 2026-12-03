from __future__ import annotations
import ast, json, re
from pathlib import Path
ROOT=Path(__file__).parents[1]
PKG=ROOT/'lg_musicflow'

def test_manifest_and_public_identity():
    m=json.loads((PKG/'manifest.json').read_text())
    assert m['domain']=='lg_musicflow' and m['type']=='player'
    assert m['codeowners']==['@mightybees76']
    assert all('://' not in req for req in m['requirements'])
    public_files=[ROOT/'README.md', ROOT/'LICENSE', PKG/'manifest.json', PKG/'strings.json']
    all_text='\n'.join(path.read_text(errors='ignore') for path in public_files)
    forbidden='christian' + 'beeston'
    assert forbidden not in all_text.lower()

def test_setup_flow_and_no_legacy_setup_form():
    assert (PKG/'setup_flow.py').is_file()
    init=(PKG/'__init__.py').read_text()
    assert 'get_config_entries' not in init
    setup=(PKG/'setup_flow.py').read_text()
    assert 'ConfigEntryType.STRING' in setup and 'ConfigEntryType.INTEGER' in setup
    assert 'session.finish' in setup

def test_provider_contract_shape():
    text=(PKG/'provider.py').read_text()
    assert 'handle_async_init' in text and 'discover_players' in text
    assert 'mass.players.register(protocol)' in text
    assert 'self.protocols =' not in text
    assert 'DEFAULT_STREAM_PORT' in text

def test_protocol_contract_shape():
    text=(PKG/'player.py').read_text()
    assert 'class LGMusicFlowProtocol(PlayerProtocol)' in text
    assert 'PlayerFeature.PLAY_MEDIA' in text
    assert 'PlayerFeature.PLAY,' not in text and 'PlayerFeature.STOP' not in text
    assert 'ProtocolRole.NATIVE' in text
    assert 'IdentifierType.MAC_ADDRESS' in text
    assert 'requires_flow_mode' in text

def test_flow_adapter_preserves_multitrack_fix():
    text=(PKG/'stream.py').read_text()
    assert '"/flow/" in original_parsed.path' in text
    assert 'probe_url=upstream_url' in text
    assert 'FLOW_STREAM_BYTES' in text and 'FLOW_STREAM_TTL_SECONDS' in text
    assert 'ID3V1_TAG_BYTES' in text

def test_all_python_parses():
    for path in PKG.glob('*.py'):
        ast.parse(path.read_text(), filename=str(path))
