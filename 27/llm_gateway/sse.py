"""Small Server-Sent Events helpers used by sync and async clients."""

from collections.abc import AsyncIterator, Iterator

import httpx


def iter_sse_data(response: httpx.Response) -> Iterator[str]:
    """Yield complete SSE data payloads, joining multiple data lines per event."""
    data_lines: list[str] = []
    for line in response.iter_lines():
        if line == "":
            if data_lines:
                yield "\n".join(data_lines)
                data_lines.clear()
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            value = line[5:]
            data_lines.append(value[1:] if value.startswith(" ") else value)

    if data_lines:
        yield "\n".join(data_lines)


async def aiter_sse_data(response: httpx.Response) -> AsyncIterator[str]:
    """Async counterpart of iter_sse_data."""
    data_lines: list[str] = []
    async for line in response.aiter_lines():
        if line == "":
            if data_lines:
                yield "\n".join(data_lines)
                data_lines.clear()
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            value = line[5:]
            data_lines.append(value[1:] if value.startswith(" ") else value)

    if data_lines:
        yield "\n".join(data_lines)
