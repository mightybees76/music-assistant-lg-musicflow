from __future__ import annotations
import asyncio, enum, importlib, sys, types
from dataclasses import dataclass
from pathlib import Path
ROOT=Path(__file__).parents[1]; sys.path.insert(0,str(ROOT))
class PF(enum.Enum): PLAY_MEDIA=1; PAUSE=2; VOLUME_SET=3; VOLUME_MUTE=4
class PS(enum.Enum): PLAYING=1; PAUSED=2; IDLE=3
class PT(enum.Enum): PLAYER=1
class PR(enum.Enum): NATIVE=1
class IT(enum.Enum): MAC_ADDRESS=1; UUID=2
class CET(enum.Enum): STRING=1; INTEGER=2
@dataclass(frozen=True)
class CE:
    key: str
    type: object
    label: str | None = None
    description: str | None = None
    required: bool = False
    default_value: object = None
class DeviceInfo:
    def __init__(self,**kw): self.__dict__.update(kw); self.ids=[]
    def add_identifier(self,*args): self.ids.append(args)
class PP:
    @property
    def protocols(self): return ()
    def __init__(self,*args): self.mass,self.manifest,self.config,self.supported_features=args; self.logger=types.SimpleNamespace(info=lambda *a:None)
    async def unload(self,is_removed=False): pass
class Proto:
    def __init__(self,p,pid): self.provider=p; self.protocol_id=pid; self.mass=p.mass
    def update_state(self): pass
class PM: pass
class SetupFlowError(Exception): pass

def stubs():
    names=['music_assistant','music_assistant.models','music_assistant.models.player_provider','music_assistant.models.player','music_assistant.models.setup_flow','music_assistant_models','music_assistant_models.enums','music_assistant_models.config_entries','music_assistant_models.provider','music_assistant_models.player','music_assistant_models.errors']
    for n in names: sys.modules[n]=types.ModuleType(n)
    sys.modules['music_assistant'].MusicAssistant=object; sys.modules['music_assistant.models'].ProviderInstanceType=object
    sys.modules['music_assistant.models.player_provider'].PlayerProvider=PP
    sys.modules['music_assistant.models.player'].PlayerProtocol=Proto; sys.modules['music_assistant.models.player'].PlayerMedia=PM
    e=sys.modules['music_assistant_models.enums']; e.PlayerFeature=PF; e.PlaybackState=PS; e.PlayerType=PT; e.ProtocolRole=PR; e.IdentifierType=IT; e.ConfigEntryType=CET
    c=sys.modules['music_assistant_models.config_entries']; c.ConfigEntry=CE; c.ProviderConfig=object; c.ConfigValueType=str|int|bool|None
    sys.modules['music_assistant_models.provider'].ProviderManifest=object
    sys.modules['music_assistant_models.player'].DeviceInfo=DeviceInfo
    sys.modules['music_assistant_models.errors'].SetupFlowError=SetupFlowError
    sys.modules['music_assistant.models.setup_flow'].SetupSession=object

def fresh(name):
    for n in list(sys.modules):
        if n=='lg_musicflow' or n.startswith('lg_musicflow.'): sys.modules.pop(n,None)
    return importlib.import_module(name)

def test_provider_constructs_without_shadowing_protocols():
    stubs(); mod=fresh('lg_musicflow.provider')
    cfg=types.SimpleNamespace(setup_data={'hosts':'192.168.1.76','stream_port':8193},get_value=lambda k:None)
    mass=types.SimpleNamespace(http_session=None)
    p=mod.LGMusicFlowProvider(mass,object(),cfg,set())
    assert p.protocols==() and p._lg_protocols=={} and p._value('stream_port',1)==8193

def test_protocol_stable_mac_and_identifiers():
    stubs(); mod=fresh('lg_musicflow.player')
    provider=types.SimpleNamespace(mass=types.SimpleNamespace(),stream_manager=None)
    client=object(); info={'wirelessmac':'c4:36:6c:83:d7:9e','modelname':'NP8540'}
    p=mod.LGMusicFlowProtocol(provider,'192.168.1.76','lg_musicflow_c4366c83d79e',client,info,'C4:36:6C:83:D7:9E',None)
    assert PF.PLAY_MEDIA in p._attr_supported_features and p.requires_flow_mode
    assert p._attr_device_info.ids==[(IT.MAC_ADDRESS,'C4:36:6C:83:D7:9E')]

def test_setup_flow_entries_and_finish():
    stubs(); mod=fresh('lg_musicflow.setup_flow')
    class Session:
        context=types.SimpleNamespace(setup_data={},values={})
        finished=None
        async def form(self,entries,**kw):
            assert entries[0].type is CET.STRING and entries[1].type is CET.INTEGER
            return {'hosts':'192.168.1.76,192.168.1.75','stream_port':8193}
        async def finish(self,values): self.finished=values
    s=Session(); asyncio.run(mod.run_setup(s)); assert s.finished['stream_port']==8193
