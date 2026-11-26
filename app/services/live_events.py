from fastapi import WebSocket

class LiveEventManager:
    def __init__(self):
        self.connections: dict[str, set[WebSocket]] = {}

    async def connect(self, competition_id: str, websocket: WebSocket):
        await websocket.accept()
        self.connections.setdefault(competition_id, set()).add(websocket)

    def disconnect(self, competition_id: str, websocket: WebSocket):
        self.connections.get(competition_id, set()).discard(websocket)

    async def broadcast(self, competition_id: str, payload: dict):
        stale = []
        for socket in list(self.connections.get(competition_id, set())):
            try:
                await socket.send_json(payload)
            except Exception:
                stale.append(socket)
        for socket in stale:
            self.disconnect(competition_id, socket)

live_events = LiveEventManager()
