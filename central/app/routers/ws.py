import asyncio

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from .. import db as dbmod
from ..realtime import Client, hub
from ..security import tenant_scope, user_from_token

router = APIRouter()


@router.websocket("/api/ws")
async def ws_endpoint(ws: WebSocket, token: str = ""):
    async with dbmod.SessionLocal() as db:
        user = await user_from_token(db, token)
    if not user:
        await ws.close(code=4401)
        return
    await ws.accept()
    client = Client(ws=ws, tenant_scope=tenant_scope(user))
    hub.add(client)
    pump = asyncio.create_task(hub.pump(client))
    try:
        await ws.send_json({"type": "hello", "data": {"user": user.email, "role": user.role}})
        while True:
            msg = await ws.receive_text()  # keep-alive pings from the browser
            if msg == "ping":
                await ws.send_text('{"type":"pong"}')
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        pump.cancel()
        hub.remove(client)
