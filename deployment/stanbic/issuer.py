"""Loopback-only browser issuer. Each random invitation maps to one test identity."""
import hashlib
import hmac
import json
import os
import secrets
from datetime import timedelta
from pathlib import Path

from aiohttp import web
from livekit import api

DISPATCH = "sales-girl-agent-en-stanbic-private-v1"


def issue(invitation, settings):
    tester = hashlib.sha256(invitation.encode()).hexdigest()[:32]
    room = "stanbic-" + secrets.token_hex(16)
    claims = dict(business_id=settings["STANBIC_TEST_BUSINESS_ID"],
                  agent_id=settings["STANBIC_VOICE_AGENT_IDS"],
                  tester_key=tester + "@example.invalid", room=room)
    token = (api.AccessToken(settings["LIVEKIT_API_KEY"], settings["LIVEKIT_API_SECRET"])
             .with_identity(tester).with_ttl(timedelta(seconds=90))
             .with_grants(api.VideoGrants(room=room, room_join=True, can_publish_data=False,
                                         can_publish_sources=["microphone"], can_update_own_metadata=False))
             .with_room_config(api.RoomConfiguration(
                 max_participants=2, empty_timeout=30,
                 agents=[api.RoomAgentDispatch(agent_name=DISPATCH, metadata=json.dumps(claims))])))
    return {"url": settings["BROWSER_LIVEKIT_URL"], "token": token.to_jwt()}


def app(settings):
    invitations = settings["INVITATION_SHA256"].split(",")
    service = web.Application(client_max_size=512)

    async def session(request):
        if request.headers.get("Origin") != settings["BROWSER_ORIGIN"] or request.query:
            raise web.HTTPForbidden()
        invitation = (await request.read()).decode("ascii", errors="ignore")
        digest = hashlib.sha256(invitation.encode()).hexdigest()
        if len(invitation) < 32 or not any(hmac.compare_digest(digest, v) for v in invitations):
            raise web.HTTPUnauthorized()
        return web.json_response(issue(invitation, settings), headers={"Cache-Control": "no-store"})

    async def page(request):
        return web.FileResponse(Path(__file__).with_name("index.html"))

    async def sdk(request):
        return web.FileResponse(settings["LIVEKIT_CLIENT_JS"])

    service.router.add_get("/", page)
    service.router.add_get("/sdk.js", sdk)
    service.router.add_post("/session", session)
    return service


if __name__ == "__main__":
    web.run_app(app(os.environ), host=os.getenv("ISSUER_BIND", "127.0.0.1"), port=18431, access_log=None)
