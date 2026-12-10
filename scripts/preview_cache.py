"""A small cache in front of ``mint dev``, so the local preview changes page at once.

``mint dev`` builds a page again each time the browser asks for it (0.2 to 0.7 s),
one at a time. The browser also asks early for every page linked in the sidebar, so a
click waits behind them, for up to 3 seconds. This keeps each page's data after the
first time, answers the newest request first, and loads every page in the background.

Only page data (requests with an ``RSC`` header) is kept. Everything else goes
straight through. The published site doesn't need this.
"""

from __future__ import annotations

import asyncio
import re
import socket
import threading
import time
from urllib.parse import quote, unquote, urlsplit

#: After an edit, how long a page is not kept: ``mint dev`` takes a while to notice.
SETTLE_SECONDS = 60
#: How many pages ``mint dev`` is asked for at once.
AT_ONCE = 2
#: What the browser sends when it moves from one page to another.
TREE = (
    '["",{"children":["(local)",{"children":[["slug","*","oc"],{"children":'
    '["__PAGE__",{},null,null]},null,null]},null,null]},null,null,true]'
)
SLUG = re.compile(r'"slug","[^"]*"')


def free_port(start: int) -> int:
    for port in range(start, start + 100):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise OSError(f"no free port from {start}")


class Cache:
    """Serves ``port`` and passes requests on to ``mint dev`` on ``upstream``."""

    def __init__(self, port: int, upstream: int, pages: list[str]) -> None:
        self.port, self.upstream, self.pages = port, upstream, pages
        self.kept: dict[tuple[str, ...], bytes] = {}
        self.edited: dict[str, float] = {}
        self.loading: dict[tuple[str, ...], asyncio.Task[bytes]] = {}
        self.waiting: list[asyncio.Future[None]] = []
        self.running = 0

    # -- called from the file watcher's thread

    def forget(self, page: str | None = None) -> None:
        """Drop one page (``api-reference/users/get-user``), or all of them."""
        for p in [page] if page else self.pages:
            self.edited[p] = time.monotonic()
        for key in [k for k in list(self.kept) if page is None or k[0] == f"/{page}"]:
            self.kept.pop(key, None)

    # -- the server

    def start(self) -> None:
        threading.Thread(target=lambda: asyncio.run(self._serve()), daemon=True).start()

    async def _serve(self) -> None:
        server = await asyncio.start_server(self._client, "localhost", self.port, limit=1 << 18)
        async with server:
            await asyncio.gather(server.serve_forever(), self._warm())

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            line, *rows = head.decode("latin-1").rstrip("\r\n").split("\r\n")
            method, target, _ = line.split(" ", 2)
            headers = {k.strip().lower(): v.strip() for k, _, v in (r.partition(":") for r in rows)}
            if method == "GET" and "rsc" in headers:
                writer.write(await self._page(target, headers))
                await writer.drain()
            else:
                await self._pass_through(line, rows, headers, reader, writer)
        except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass  # the browser went away, or mint dev isn't ready
        finally:
            writer.close()

    async def _page(self, target: str, headers: dict[str, str]) -> bytes:
        path = urlsplit(target).path
        tree = unquote(headers.get("next-router-state-tree", ""))
        own = f'"slug","{path.strip("/")}"' in tree  # a refresh of the open page
        names = ("next-router-prefetch", "next-router-segment-prefetch")
        key = (path, SLUG.sub('"slug","*"', tree), *(headers.get(n, "") for n in names))
        if own:
            return await self._fetch(target, headers)
        if key in self.kept:
            return self.kept[key]
        if key not in self.loading:
            self.loading[key] = asyncio.create_task(self._load(key, target, headers))
        return await asyncio.shield(self.loading[key])

    async def _load(self, key: tuple[str, ...], target: str, headers: dict[str, str]) -> bytes:
        try:
            started = time.monotonic()
            answer = await self._fetch(target, headers)
            edited = self.edited.get(key[0].strip("/"), -SETTLE_SECONDS)
            if answer.startswith(b"HTTP/1.1 200") and started - edited >= SETTLE_SECONDS:
                self.kept[key] = answer
            return answer
        finally:
            self.loading.pop(key, None)

    async def _fetch(self, target: str, headers: dict[str, str]) -> bytes:
        if self.running >= AT_ONCE:
            turn: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self.waiting.append(turn)
            await turn
        self.running += 1
        try:
            send = {**headers, "connection": "close", "accept-encoding": "gzip"}
            reader, writer = await asyncio.open_connection("localhost", self.upstream)
            rows = "".join(f"{k}: {v}\r\n" for k, v in send.items())
            writer.write(f"GET {target} HTTP/1.1\r\n{rows}\r\n".encode("latin-1"))
            try:
                return await reader.read(-1)
            finally:
                writer.close()
        finally:
            self.running -= 1
            while self.waiting and self.running < AT_ONCE:
                turn = self.waiting.pop()  # the newest first: it's what was just clicked
                if not turn.done():
                    turn.set_result(None)
                    break

    async def _pass_through(self, line, rows, headers, reader, writer) -> None:
        if "upgrade" not in headers:
            rows = [r for r in rows if not r.lower().startswith("connection:")] + ["Connection: close"]
        up_reader, up_writer = await asyncio.open_connection("localhost", self.upstream)
        up_writer.write(("\r\n".join([line, *rows]) + "\r\n\r\n").encode("latin-1"))

        async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            while data := await src.read(65536):
                dst.write(data)
                await dst.drain()

        upload = asyncio.create_task(pipe(reader, up_writer))
        try:
            await pipe(up_reader, writer)
        finally:
            upload.cancel()
            up_writer.close()

    async def _warm(self) -> None:
        """Load every page once, and again after an edit, whenever nothing else is loading."""
        headers = {"host": f"localhost:{self.port}", "rsc": "1", "next-router-state-tree": quote(TREE)}
        while True:
            for page in self.pages:
                key = (f"/{page}", TREE, "", "")
                settled = time.monotonic() - self.edited.get(page, -SETTLE_SECONDS) >= SETTLE_SECONDS
                if key in self.kept or not settled:
                    continue
                while self.running or self.waiting:
                    await asyncio.sleep(0.05)
                try:
                    await self._page(f"/{page}", headers)
                except OSError:  # mint dev is still starting
                    await asyncio.sleep(2)
            await asyncio.sleep(2)
