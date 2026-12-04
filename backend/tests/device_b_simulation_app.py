"""Test-only HTTP harness. Never imported by app.main or production startup.

The harness uses the caller's disposable SQLite fixture, explicit synthetic
policies and clock. No supplier gateway, provider callback, environment
credential lookup, background worker or production network listener.
"""
import sqlite3
from contextlib import contextmanager
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import Response

from app.api.v1.devices import read_body, failure, success, NO_STORE
from app.services import device_paid_draft as paid
from app.services import device_ask_execution_draft as ask
from app.services import device_ask_result_draft as results
from app.services import device_asr_draft as asr
from app.services import device_tts_draft as tts
from app.services.device_auth import DeviceAuthError, authenticate_device
from app.services.device_voice_draft import read_asr_request


def build_simulation_app(*, db_path, config, settings, ask_policy, voice_policy, clock):
    app=FastAPI()
    transcripts=asr.TranscriptCache()
    audio=tts.AudioCache()

    @contextmanager
    def transaction(write=False):
        db=sqlite3.connect(db_path.as_uri()+"?mode=rw",uri=True)
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                # Refuse databases which have not been explicitly prepared by
                # the disposable fixture. No migrations or automatic grants.
                if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='draft_ask_results' AND type='table'").fetchone():
                    raise DeviceAuthError(503,"DEPENDENCY_UNAVAILABLE")
                yield db
        finally:
            db.close()

    @app.middleware("http")
    async def context(request,call_next):
        request.state.request_id=uuid4().hex
        try:
            response=await call_next(request)
        except DeviceAuthError as exc:
            response=failure(request,exc)
        except sqlite3.Error:
            response=failure(request,DeviceAuthError(503 if request.method=="GET" else 504,
                             "DEPENDENCY_UNAVAILABLE" if request.method=="GET" else "REQUEST_OUTCOME_UNKNOWN"))
        response.headers.update(NO_STORE)
        response.headers["X-Request-ID"]=request.state.request_id
        if request.url.path.startswith("/api/v1/devices/me/media/"):
            response.headers["X-Content-Type-Options"]="nosniff"
        return response

    def headers(request):
        if request.query_params.multi_items():
            raise DeviceAuthError(422,"VALIDATION_ERROR")
        return dict(authorization=request.headers.getlist("authorization"),
                    cookies=request.headers.getlist("cookie"),now_ms=clock())

    def key(request):
        values=request.headers.getlist("idempotency-key")
        if len(values)!=1:
            raise DeviceAuthError(422,"VALIDATION_ERROR")
        return paid.request_key(values[0])

    def voice_scope(fields,h):
        return dict(h,session=fields["readingSessionId"],page=fields["pageNumber"],
                    revision=fields["revision"],policy=voice_policy)

    prefix="/api/v1/devices/me"

    @app.post(prefix+"/questions")
    async def question(request:Request):
        h=headers(request)
        body=await read_body(request,True)
        with transaction(True) as db:
            marker=ask.admit_simulation(db,config,settings,body=body,policy=ask_policy,**h)
        # Separate committed dispatch and result transactions. No actual call.
        with transaction(True) as db:
            saved=results.commit_simulated_result(db,marker,config,settings,
                                                   body=body,policy=ask_policy,**headers(request))
        if saved is None:
            raise DeviceAuthError(504,"REQUEST_OUTCOME_UNKNOWN")
        with transaction() as db:
            receipt=results.read_simulated_receipt(db,config,settings,key=body["clientEventId"],
                                                     policy=ask_policy,**headers(request))
        if receipt["state"]!="SUCCEEDED" or receipt["result"] is None:
            raise DeviceAuthError(409,"SESSION_CONFLICT")
        return success(request,receipt["result"],201)

    @app.post(prefix+"/voice/transcriptions")
    async def transcription(request:Request):
        h=headers(request)
        # Authenticate before reading the bounded recording.
        with transaction() as db:
            authenticate_device(db,config,required_scope="assignment:read",**h)
        original,fields=await read_asr_request(request)
        scope=voice_scope(fields,headers(request))
        with transaction(True) as db:
            marker=asr.begin_asr(db,config,key=original,audio=fields["file"],**scope)
        with transaction(True) as db:
            entry=asr.finish_asr(db,marker,config,**voice_scope(fields,headers(request)))
        if entry is None:
            raise DeviceAuthError(504,"REQUEST_OUTCOME_UNKNOWN")
        transcripts.publish_after_commit(entry)
        with transaction() as db:
            receipt=asr.recover_asr(db,config,transcripts,key=original,**voice_scope(fields,headers(request)))
        if receipt["result"] is None:
            raise DeviceAuthError(409,"SESSION_CONFLICT")
        return success(request,receipt["result"],200)

    @app.post(prefix+"/voice/syntheses")
    async def synthesis(request:Request):
        h=headers(request)
        original=key(request)
        body=await read_body(request,True)
        with transaction(True) as db:
            marker=tts.begin_tts(db,config,key=original,body=body,policy=voice_policy,**h)
        with transaction(True) as db:
            entry=tts.finish_tts(db,marker,config,policy=voice_policy,**headers(request))
        if entry is None:
            raise DeviceAuthError(504,"REQUEST_OUTCOME_UNKNOWN")
        audio.publish_after_commit(entry)
        with transaction() as db:
            receipt=tts.recover_tts(db,config,audio,key=original,body=body,
                                    policy=voice_policy,**headers(request))
        if receipt["result"] is None:
            raise DeviceAuthError(409,"SESSION_CONFLICT")
        return success(request,receipt["result"],201)

    @app.get(prefix+"/paid-operations/{operation}")
    async def receipt(request:Request,operation:str):
        h=headers(request)
        original=key(request)
        await read_body(request,False)
        with transaction() as db:
            principal=authenticate_device(db,config,required_scope="assignment:read",**h)
            if operation=="ask":
                data=results.read_simulated_receipt(db,config,settings,key=original,policy=ask_policy,**h)
            elif operation in ("asr","tts"):
                row=db.execute("SELECT current_page_no,revision FROM reading_sessions WHERE id=?",
                               (principal.session_id,)).fetchone()
                if not row:
                    raise DeviceAuthError(404,"RESOURCE_NOT_FOUND")
                fields=dict(readingSessionId=principal.session_id,pageNumber=row[0],revision=row[1])
                if operation=="asr":
                    data=asr.recover_asr(db,config,transcripts,key=original,**voice_scope(fields,h))
                else:
                    data=tts.recover_tts(db,config,audio,key=original,body=fields,policy=voice_policy,**h)
            else:
                raise DeviceAuthError(404,"RESOURCE_NOT_FOUND")
        return success(request,data,200)

    @app.get(prefix+"/media/{resource_key}")
    async def media(request:Request,resource_key:str):
        h=headers(request)
        await read_body(request,False)
        with transaction() as db:
            wav=tts.read_audio(db,config,audio,resource_key=resource_key,policy=voice_policy,**h)
        # This test harness has no production delivery authority. A future
        # real response adapter must recheck at ASGI response-start.
        return Response(wav,media_type="audio/wav",headers=NO_STORE)

    return app
