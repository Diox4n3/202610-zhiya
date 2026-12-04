"""B6a HTTP integration tests with synthetic data and no network provider."""
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db.connection import connect
from app.config import Settings
from app.main import create_app
from app.speech_config import SpeechSettings
from app.services.yaya_agent_config import YayaSettings
from app.services.device_voice_draft import VOICE_DDL, VoicePolicy
from app.services.device_ask_result_draft import RESULT_DDL
from device_b_simulation_app import build_simulation_app
from test_device_a2_a3_integration import database, client
from test_device_ask_draft import authorized, CONFIG, SETTINGS, POLICY, BODY
from test_device_ask_execution_draft import execution_db
from test_device_asr_draft import multipart, grant

PREFIX="/api/v1/devices/me"
VOICE=VoicePolicy(frozenset({"asr","tts"}),"voice-policy-test")


@pytest.fixture
def simulation(execution_db):
    headers,now=execution_db
    with closing(connect()) as db,db:
        db.executescript(RESULT_DDL+VOICE_DDL)
        path=Path(db.execute("PRAGMA database_list").fetchone()[2])
    grant(execution_db,"asr")
    grant(execution_db,"tts")
    ticks=[now]
    def create():
        return TestClient(build_simulation_app(db_path=path,config=CONFIG,settings=SETTINGS,
                          ask_policy=POLICY,voice_policy=VOICE,clock=lambda:ticks[0]))
    return create,{"Authorization":headers[0]},ticks


def data(response,status):
    assert response.status_code==status, response.text[:200]
    assert response.headers["Cache-Control"]=="private, no-store"
    body=response.json()
    assert set(body)=={"data","requestId"}
    assert body["requestId"]==response.headers["X-Request-ID"]
    return body["data"]


def err(response,status,code):
    assert response.status_code==status, response.text[:200]
    assert response.json()["error"]["code"]==code
    assert response.headers["Cache-Control"]=="private, no-store"


def test_default_apps_have_no_b_routes():
    for isolated in (False,True):
        app=create_app(Settings(),SpeechSettings(),yaya_settings=YayaSettings(),isolated_device_routes=isolated)
        paths=app.openapi()["paths"]
        assert all(PREFIX+suffix not in paths for suffix in
                   ("/questions","/voice/transcriptions","/voice/syntheses","/paid-operations/{operation}"))


def test_complete_mock_flow_and_restart(simulation):
    create,headers,ticks=simulation
    mime,raw=multipart()
    with create() as http:
        asr_headers=headers|{"Content-Type":mime,"Idempotency-Key":"record1"}
        transcript=data(http.post(PREFIX+"/voice/transcriptions",headers=asr_headers,content=raw),200)
        assert transcript["reliable"] is False
        with closing(connect()) as db:
            assert db.execute("SELECT count(*) FROM interaction_events WHERE event_type='ASK'").fetchone()[0]==0
        # Explicit separate request, not automatic dispatch from ASR.
        question=BODY|{"inputText":transcript["text"]}
        reply=data(http.post(PREFIX+"/questions",headers=headers,json=question),201)
        assert reply["status"]=="FALLBACK" and reply["revision"]==2
        ask_receipt=data(http.get(PREFIX+"/paid-operations/ask",
                    headers=headers|{"Idempotency-Key":BODY["clientEventId"]}),200)
        assert ask_receipt=={"state":"SUCCEEDED","result":reply}
        tts_headers=headers|{"Idempotency-Key":"speech1"}
        err(http.post(PREFIX+"/voice/syntheses",headers=tts_headers,
                      json={"interactionEventId":reply["interactionEventId"]}),404,"RESOURCE_NOT_FOUND")
        audio=data(http.post(PREFIX+"/voice/syntheses",headers=tts_headers,
                    json={"readingSessionId":1,"pageNumber":1,"revision":2}),201)
        wav=http.get(audio["audioUrl"],headers=headers)
        assert wav.status_code==200 and wav.content[:4]==b"RIFF" and len(wav.content)==16044
        assert wav.headers["content-type"]=="audio/wav"
        assert wav.headers["X-Content-Type-Options"]=="nosniff"
        assert data(http.get(PREFIX+"/paid-operations/tts",headers=tts_headers),200)["result"]==audio
        err(http.post(PREFIX+"/voice/syntheses",headers=tts_headers,
                      json={"readingSessionId":1,"pageNumber":1,"revision":2}),409,"PAID_RESULT_UNAVAILABLE")
        with closing(connect()) as db:
            assert db.execute("SELECT count(*) FROM draft_device_paid_receipts").fetchone()[0]==3
            assert db.execute("SELECT count(*) FROM yaya_agent_calls").fetchone()[0]==1
            assert db.execute("SELECT count(*) FROM interaction_events WHERE event_type='ASK'").fetchone()[0]==1
    # New app instance means no RAM transcript or audio, but durable receipt remains.
    with create() as restarted:
        assert data(restarted.get(PREFIX+"/paid-operations/tts",headers=tts_headers),200)=={"state":"SUCCEEDED","result":None}
        err(restarted.get(audio["audioUrl"],headers=headers),404,"RESOURCE_NOT_FOUND")
        assert data(restarted.get(PREFIX+"/paid-operations/ask",
                    headers=headers|{"Idempotency-Key":BODY["clientEventId"]}),200)["result"]==reply


def test_duplicate_header_invalid_upload_and_revoke(simulation):
    create,headers,ticks=simulation
    mime,raw=multipart()
    with create() as http:
        duplicate=list((headers|{"Content-Type":mime,"Idempotency-Key":"one"}).items())+[("Idempotency-Key","two")]
        err(http.post(PREFIX+"/voice/transcriptions",headers=duplicate,content=raw),422,"VALIDATION_ERROR")
        err(http.post(PREFIX+"/voice/transcriptions",headers=headers|{"Content-Type":mime,"Idempotency-Key":"large"},
                      content=b"x"*(400*1024+1)),413,"REQUEST_TOO_LARGE")
        audio=data(http.post(PREFIX+"/voice/syntheses",headers=headers|{"Idempotency-Key":"tts"},
                    json={"readingSessionId":1,"pageNumber":1,"revision":1}),201)
        with closing(connect()) as db,db:
            db.execute("DELETE FROM draft_device_voice_consents WHERE operation='tts'")
        err(http.get(audio["audioUrl"],headers=headers),404,"RESOURCE_NOT_FOUND")
        err(http.get(PREFIX+"/paid-operations/tts",headers=headers|{"Idempotency-Key":"tts"}),403,"FORBIDDEN")
        with closing(connect()) as db,db:
            db.execute("UPDATE auth_sessions SET revoked_at=1 WHERE id=1")
        err(http.get(audio["audioUrl"],headers=headers),401,"AUTH_REQUIRED")
        with closing(connect()) as db:
            assert db.execute("SELECT count(*) FROM draft_device_paid_receipts").fetchone()[0]==1
