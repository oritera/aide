"""IOA HTTP client — async client for the Go IOA server.

Matches the API surface of ``chainreactors/internet-of-agent``:
nodes, spaces, messages, with ``X-Node-ID`` header authentication
and ``content_schema`` support.
"""

from __future__ import annotations

from typing import Any, Sequence

import httpx

from intent_claw.ioa.models import InboxMessage, Message, Node, Ref, SpaceInfo


class IOAClient:
    def __init__(
        self,
        base_url: str,
        node_id: str | None = None,
        *,
        token: str | None = None,
        access_key: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float | httpx.Timeout | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        headers: dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        kwargs: dict[str, Any] = {
            "base_url": self.base_url,
            "transport": transport,
            "headers": headers,
        }
        if timeout is not None:
            kwargs["timeout"] = timeout
        self._http = httpx.AsyncClient(**kwargs)
        self.node_id = node_id
        self.token = token or None
        self.access_key = access_key or None

    async def close(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> IOAClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    def _require_node_id(self) -> str:
        if self.node_id is None and self.token is None:
            raise ValueError("No node: call register_node() first")
        return self.node_id or ""

    # -- auth --

    async def register(
        self, access_key: str, name: str, meta: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Register via /auth/register and configure the client with the returned token."""
        resp = await self._http.post(
            "/auth/register",
            json={"name": name, "access_key": access_key, "meta": meta or {}},
        )
        resp.raise_for_status()
        data = resp.json()
        self.set_identity(data.get("id") or "", data.get("token") or "")
        return data

    def set_identity(self, node_id: str, token: str) -> None:
        self.node_id = node_id or None
        self.token = token or None
        if self.token:
            self._http.headers["Authorization"] = f"Bearer {self.token}"
        else:
            self._http.headers.pop("Authorization", None)

    async def _get(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self._http.get(url, **kwargs)

    async def _post(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self._http.post(url, **kwargs)

    # -- node --

    async def list_nodes(self) -> list[Node]:
        resp = await self._get("/nodes")
        resp.raise_for_status()
        return [Node.model_validate(item) for item in _json_list(resp)]

    async def register_node(
        self, name: str, meta: dict[str, Any] | None = None
    ) -> Node:
        resp = await self._post("/nodes", json={"name": name, "meta": meta or {}})
        resp.raise_for_status()
        return Node.model_validate(resp.json())

    async def get_or_register_node(
        self, name: str, meta: dict[str, Any] | None = None
    ) -> Node:
        for node in await self.list_nodes():
            if node.name == name:
                return node
        return await self.register_node(name, meta=meta)

    async def get_node(self, node_id: str) -> Node:
        resp = await self._get(f"/nodes/{node_id}")
        resp.raise_for_status()
        return Node.model_validate(resp.json())

    # -- space --

    async def space(
        self,
        name: str,
        description: str,
        *,
        tags: Sequence[str] | None = None,
    ) -> SpaceInfo:
        nid = self._require_node_id()
        payload: dict[str, Any] = {"name": name, "description": description}
        if tags:
            payload["tags"] = list(tags)
        headers = {"X-Node-ID": nid}
        if self.access_key:
            headers["X-Access-Key"] = self.access_key
        resp = await self._post(
            "/spaces",
            json=payload,
            headers=headers,
        )
        resp.raise_for_status()
        return SpaceInfo.model_validate(resp.json())

    async def get_space(self, space_id: str) -> SpaceInfo:
        resp = await self._get(f"/spaces/{space_id}")
        resp.raise_for_status()
        return SpaceInfo.model_validate(resp.json())

    # -- message --

    async def send(
        self,
        space_id: str,
        content: dict[str, Any],
        refs: Ref | None = None,
        *,
        content_type: str = "",
        meta: dict[str, Any] | None = None,
        content_schema: dict[str, Any] | None = None,
    ) -> Message:
        nid = self._require_node_id()
        payload: dict[str, Any] = {"content": content}
        if content_type:
            payload["content_type"] = content_type
        if refs is not None:
            payload["refs"] = refs.model_dump(exclude_defaults=True)
        if meta is not None:
            payload["meta"] = meta
        if content_schema is not None:
            payload["content_schema"] = content_schema
        headers = {"X-Node-ID": nid}
        resp = await self._post(
            f"/spaces/{space_id}/messages",
            json=payload,
            headers=headers,
        )
        if resp.status_code == 422 and (
            "meta" in payload or "content_schema" in payload
        ):
            fallback_payload = {
                key: value
                for key, value in payload.items()
                if key not in {"meta", "content_schema"}
            }
            resp = await self._post(
                f"/spaces/{space_id}/messages",
                json=fallback_payload,
                headers=headers,
            )
        resp.raise_for_status()
        return Message.model_validate(resp.json())

    async def read(
        self,
        space_id: str,
        message_id: str | None = None,
        *,
        after: str | None = None,
        limit: int | None = None,
        all: bool = False,
    ) -> list[Message]:
        nid = self._require_node_id()
        params: dict[str, str | int | bool] = {}
        if message_id is not None:
            params["message_id"] = message_id
        if after is not None:
            params["after"] = after
        if limit is not None:
            params["limit"] = limit
        if all:
            params["all"] = True
        resp = await self._get(
            f"/spaces/{space_id}/messages",
            params=params,
            headers={"X-Node-ID": nid},
        )
        resp.raise_for_status()
        return [Message.model_validate(m) for m in _json_list(resp)]

    # -- inbox --

    async def inbox(
        self,
        *,
        after: str | None = None,
        limit: int | None = None,
    ) -> list[InboxMessage]:
        """Cross-space inbox: messages where refs.nodes contains this node."""
        nid = self._require_node_id()
        params: dict[str, str | int] = {}
        if after is not None:
            params["after"] = after
        if limit is not None:
            params["limit"] = limit
        resp = await self._get(
            f"/nodes/{nid}/inbox",
            params=params,
        )
        resp.raise_for_status()
        return [InboxMessage.model_validate(item) for item in _json_list(resp)]


def _json_list(resp: httpx.Response) -> list[Any]:
    payload = resp.json()
    if payload is None:
        return []
    if not isinstance(payload, list):
        raise TypeError(f"Expected IOA list response, got {type(payload).__name__}")
    return payload
