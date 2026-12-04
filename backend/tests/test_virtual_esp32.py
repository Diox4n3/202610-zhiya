"""In-process virtual device end-to-end faults, no network or paid providers."""
from contextlib import closing

import httpx
import pytest

from app.db.connection import connect
from test_device_a2_a3_integration import database,client
from test_device_ask_draft import authorized
from test_device_b_http_simulation import simulation,change_gate
from test_device_asr_draft import wav
from virtual_esp32 import VirtualDevice,VirtualDeviceError,PREFIX


def test_full_wire_flow_explicit_ask_only(simulation):
    create,headers,ticks=simulation
    with create() as http:
        device=VirtualDevice(http,headers["Authorization"],lambda:ticks[0])
        assert device.refresh()["revision"]==1
        transcript=device.transcribe(wav())
        assert transcript["reliable"] is False
        with closing(connect()) as db:
            assert db.execute("SELECT count(*) FROM yaya_agent_calls").fetchone()[0]==0
        reply=device.ask(transcript["text"])
        assert reply["revision"]==2 and reply["status"]=="FALLBACK"
        assert device.snapshot is None
        assert device.refresh()["revision"]==2
        device.synthesize()
        assert len(device.read_audio())==16044
        ticks[0]+=8000
        device.expire()
        assert device.audio is None and device.snapshot is None
        with pytest.raises(VirtualDeviceError):
            device.read_audio()


def test_lost_ask_response_recovers_original_key_without_second_post(simulation,monkeypatch):
    create,headers,ticks=simulation
    with create() as http:
        device=VirtualDevice(http,headers["Authorization"],lambda:ticks[0])
        device.refresh()
        real=http.request
        trace=[]
        def drop(method,path,**kwargs):
            response=real(method,path,**kwargs)
            trace.append((method,path,kwargs))
            if method=="POST" and path==PREFIX+"/questions":
                assert response.status_code==201
                raise httpx.ReadTimeout("synthetic lost response")
            return response
        monkeypatch.setattr(http,"request",drop)
        with pytest.raises(VirtualDeviceError,match="unknown"):
            device.ask("故事里有谁？")
        original=device.pending.key
        with pytest.raises(VirtualDeviceError):
            device.ask("故事里有谁？")
        result=device.recover()
        assert result["revision"]==2
        posts=[x for x in trace if x[0]=="POST"]
        assert len(posts)==1 and posts[0][2]["json"]["clientEventId"]==original
        assert trace[-1][2]["headers"]["Idempotency-Key"]==original
        with closing(connect()) as db:
            assert db.execute("SELECT count(*) FROM yaya_agent_calls").fetchone()[0]==1


def test_hidden_capability_transition_invalidates_pending_and_audio(simulation,monkeypatch):
    create,headers,ticks=simulation
    with create() as http:
        device=VirtualDevice(http,headers["Authorization"],lambda:ticks[0])
        first=device.refresh()
        real=http.request
        def drop(method,path,**kwargs):
            response=real(method,path,**kwargs)
            if method=="POST" and path==PREFIX+"/voice/syntheses":
                assert response.status_code==201
                raise httpx.ReadTimeout("synthetic lost response")
            return response
        monkeypatch.setattr(http,"request",drop)
        with pytest.raises(VirtualDeviceError):
            device.synthesize()
        change_gate("tts",False)
        change_gate("tts",True)
        with pytest.raises(VirtualDeviceError,match="changed"):
            device.recover()
        assert device.blocked and device.audio is None
        assert device.snapshot["capabilityRevision"]>first["capabilityRevision"]
        with pytest.raises(VirtualDeviceError):
            device.synthesize()


def test_revoked_identity_clears_all_visible_data(simulation):
    create,headers,ticks=simulation
    with create() as http:
        device=VirtualDevice(http,headers["Authorization"],lambda:ticks[0])
        device.refresh()
        device.synthesize()
        with closing(connect()) as db,db:
            db.execute("UPDATE auth_sessions SET revoked_at=1 WHERE id=1")
        with pytest.raises(VirtualDeviceError):
            device.read_audio()
        assert device.snapshot is None and device.audio is None and device.blocked
        with pytest.raises(VirtualDeviceError):
            device.refresh()


def test_network_client_is_not_supported():
    with httpx.Client() as network:
        with pytest.raises(ValueError,match="isolated"):
            VirtualDevice(network,"Bearer "+"a"*43,lambda:0)



def test_late_old_assignment_after_hard_deadline_is_not_restored(simulation,monkeypatch):
    create,headers,ticks=simulation
    with create() as http:
        device=VirtualDevice(http,headers["Authorization"],lambda:ticks[0])
        device.refresh()
        old=http.get(PREFIX+"/assignment",headers=headers)
        change_gate("tts",False)
        latest=device.refresh()
        assert latest["capabilityRevision"]>old.json()["data"]["capabilityRevision"]
        ticks[0]+=8000
        device.expire()
        assert device.snapshot is None
        monkeypatch.setattr(http,"request",lambda *args,**kwargs:old)
        with pytest.raises(VirtualDeviceError,match="authority"):
            device.refresh()
        assert device.snapshot is None and device.blocked



def test_slow_assignment_never_revives_private_content(simulation,monkeypatch):
    create,headers,ticks=simulation
    with create() as http:
        device=VirtualDevice(http,headers["Authorization"],lambda:ticks[0])
        device.refresh()
        real=http.request
        def late(method,path,**kwargs):
            response=real(method,path,**kwargs)
            ticks[0]+=8000
            return response
        monkeypatch.setattr(http,"request",late)
        with pytest.raises(VirtualDeviceError,match="hard deadline"):
            device.refresh()
        assert device.snapshot is None
        assert "page" not in device._highest_snapshot
        assert "currentPage" in device._highest_snapshot
