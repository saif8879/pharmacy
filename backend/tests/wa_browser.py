"""Optional local browser journey over the same isolated FastAPI test application."""
import asyncio
import os
import socket
from pathlib import Path

import uvicorn
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from test_phase2 import PASSWORD
from test_platform_admin import operator, remove_operator


async def browser_check(client, sessions, slug, script="central-whatsapp.cjs"):
    root = Path(__file__).resolve().parents[2]
    dist = root / "frontend" / "dist"
    app = client._transport.app
    app.mount("/assets", StaticFiles(directory=dist / "assets"))
    for path in ("/login", "/super-admin/login"):
        app.add_api_route(path, lambda: FileResponse(dist / "index.html"))
    email, _ = await operator(client, sessions) if script == "central-whatsapp.cjs" else ("", None)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="error", ws="none"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(20):
                while not server.started:
                    await asyncio.sleep(.05)
            proc = await asyncio.create_subprocess_exec(
                "node", str(root / "docs" / "qa" / script),
                env={**os.environ, "QA_SLUG": slug, "QA_PASSWORD": PASSWORD,
                     "QA_OPERATOR": email, "QA_URL": f"http://127.0.0.1:{port}"},
            )
            assert await proc.wait() == 0
        finally:
            server.should_exit = True
            await task
            if email:
                await remove_operator(sessions, email)
