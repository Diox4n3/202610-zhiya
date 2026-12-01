"""H10-A3 narrow assignment projection, not an exposed HTTP endpoint.

Authenticate in the same transaction immediately before calling. The mandatory
image_ref callback is provided by A5 and must verify the immutable pinned asset,
returning a scoped opaque key or None for a genuinely absent/unprojectable image.
Never pass a Web imageRef or URL. No provider or Web principal.
"""
import re
from app.services.device_auth import DeviceAuthError, DevicePrincipal, require_transaction
from app.services.device_pairing import projectable_text,utc,valid_id,MAX_ID


def build_assignment(db, principal:DevicePrincipal, *, image_ref):
    require_transaction(db)
    if not isinstance(principal,DevicePrincipal):
        raise DeviceAuthError(401,'AUTH_REQUIRED')
    row=db.execute("""SELECT s.id,v.storybook_id,v.id,v.version_no,s.mode,s.status,
        s.current_page_no,s.revision,p.body_text,p.default_next_page_number,
        (SELECT COALESCE(MAX(e.id),0) FROM interaction_events e WHERE e.session_id=s.id
           AND e.version_id=s.version_id AND e.result_status='SUCCESS'
           AND e.event_type IN ('STARTED','PAGE_CHANGED','BRANCH_CHOSEN'))
        FROM reading_sessions s JOIN story_versions v ON v.id=s.version_id
        JOIN story_pages p ON p.version_id=s.version_id AND p.page_no=s.current_page_no
        WHERE s.id=? AND s.profile_id=? AND s.version_id=? AND s.mode='PARENT_CHILD'
        AND s.grant_id IS NULL AND s.status='IN_PROGRESS'""",
        (principal.session_id,principal.profile_id,principal.version_id)).fetchone()
    if row is None:
        raise DeviceAuthError(404,'RESOURCE_NOT_FOUND')
    if (not all(valid_id(row[i]) for i in (0,1,2,3,6,10)) or type(row[7]) is not int or not 0<=row[7]<=MAX_ID
        or not projectable_text(row[8]) or (row[9] is not None and not valid_id(row[9]))):
        raise DeviceAuthError(422,'DEVICE_CONTENT_UNSUPPORTED')
    next_page=row[9] if row[9]!=row[6] else None
    ref=image_ref(db,principal,row[6],row[10])
    if ref is not None and (not isinstance(ref,str) or re.fullmatch(r'[A-Za-z0-9_-]{1,256}',ref) is None):
        raise DeviceAuthError(503,'DEPENDENCY_UNAVAILABLE')
    receipt=db.execute("""SELECT client_event_id,interaction_event_id,revision FROM device_event_receipts
        WHERE pairing_id=? AND outcome='SUCCEEDED' ORDER BY revision DESC LIMIT 1""",(principal.pairing_id,)).fetchone()
    last=None
    if receipt is not None:
        if (not isinstance(receipt[0],str) or re.fullmatch(r'[A-Za-z0-9_-]{1,64}',receipt[0]) is None
            or not valid_id(receipt[1]) or type(receipt[2]) is not int or not 0<=receipt[2]<=row[7]):
            raise DeviceAuthError(503,'DEPENDENCY_UNAVAILABLE')
        last={'clientEventId':receipt[0],'interactionEventId':receipt[1],'revision':receipt[2]}
    return {'deviceId':principal.device_id,'readingSessionId':row[0],'storybookId':row[1],
        'storyVersionId':row[2],'versionNumber':row[3],'mode':row[4],'status':row[5],
        'expiresAt':utc(principal.expires_at),'currentPage':row[6],'revision':row[7],
        'page':{'text':row[8],'imageRef':ref,'defaultNextPageNumber':next_page},
        'capabilities':{'ask':'UNAVAILABLE','asr':'UNAVAILABLE','tts':'UNAVAILABLE'},
        'capabilityRevision':0,'lastDeviceEvent':last}
