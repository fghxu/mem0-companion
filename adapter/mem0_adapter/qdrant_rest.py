"""Qdrant REST adapter, moved from migrate.py without changing its wire contract."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Iterable, Sequence


def _request(method: str, url: str, body: dict | None = None, timeout: float = 30.0) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return json.loads(resp.read().decode("utf-8", "replace"))


class QdrantRest:
    def __init__(self, base_url: str, collection: str) -> None:
        self.base = base_url.rstrip("/")
        self.collection = collection

    @classmethod
    def for_cfg(cls, cfg) -> "QdrantRest":
        from mem0_adapter import recall

        topology = recall.load_topology(cfg)
        host = topology.get("host") or "127.0.0.1"
        port = topology.get("port") or 6333
        base = topology.get("base_url") or f"http://{host}:{port}"
        return cls(base, topology.get("collection") or "mem0")

    def points_count(self) -> int:
        out = _request("GET", f"{self.base}/collections/{self.collection}")
        return int((out.get("result") or {}).get("points_count") or 0)

    def scroll(self, limit: int = 256) -> Iterable[dict]:
        offset = None
        while True:
            body: dict[str, Any] = {
                "limit": limit, "with_payload": True, "with_vector": False,
            }
            if offset is not None:
                body["offset"] = offset
            out = _request(
                "POST", f"{self.base}/collections/{self.collection}/points/scroll", body
            )
            result = out.get("result") or {}
            for rec in result.get("points") or []:
                yield {"id": str(rec.get("id")), "payload": rec.get("payload") or {}}
            offset = result.get("next_page_offset")
            if offset is None:
                return

    def scroll_ids(self, point_ids: Sequence[str]) -> list[dict]:
        if not point_ids:
            return []
        out = _request(
            "POST", f"{self.base}/collections/{self.collection}/points",
            {"ids": list(point_ids), "with_payload": True},
        )
        return [
            {"id": str(rec.get("id")), "payload": rec.get("payload") or {}}
            for rec in out.get("result") or []
        ]

    def retrieve(self, ids: Sequence[str], with_vector: bool = False) -> list[dict]:
        if not ids:
            return []
        out = _request(
            "POST", f"{self.base}/collections/{self.collection}/points",
            {"ids": list(ids), "with_payload": True, "with_vector": bool(with_vector)},
        )
        return list(out.get("result") or [])

    def set_payload(
        self, payload: dict, point_ids: Sequence[str], wait: bool = True
    ) -> None:
        if not point_ids:
            return
        suffix = "?wait=true" if wait else "?wait=false"
        _request(
            "POST",
            f"{self.base}/collections/{self.collection}/points/payload{suffix}",
            {"payload": payload, "points": list(point_ids)},
        )

    def delete_payload(self, keys: Sequence[str], point_ids: Sequence[str]) -> None:
        if not point_ids:
            return
        _request(
            "POST",
            f"{self.base}/collections/{self.collection}/points/payload/delete",
            {"keys": list(keys), "points": list(point_ids)},
        )

    def scroll_filtered_page(
        self, flt: dict | None, *, with_vector: bool = False, limit: int = 250,
        offset: Any = None,
    ) -> dict:
        body: dict[str, Any] = {
            "filter": flt or {}, "limit": limit, "with_payload": True,
            "with_vector": bool(with_vector),
        }
        if offset is not None:
            body["offset"] = offset
        out = _request(
            "POST", f"{self.base}/collections/{self.collection}/points/scroll", body,
        )
        return out.get("result") or {}

    def scroll_filtered(
        self, flt: dict | None, *, with_vector: bool = False, limit: int = 250,
        offset: Any = None,
    ) -> list[dict]:
        result = self.scroll_filtered_page(
            flt, with_vector=with_vector, limit=limit, offset=offset,
        )
        return list(result.get("points") or [])

    def create_payload_index(self, field: str, schema: str) -> None:
        _request(
            "PUT", f"{self.base}/collections/{self.collection}/index",
            {"field_name": field, "field_schema": schema},
        )

    def ensure_payload_indexes(self, cfg) -> None:
        ensure_payload_indexes(cfg, client=self)

    def collection_params(self) -> dict:
        out = _request("GET", f"{self.base}/collections/{self.collection}")
        return ((out.get("result") or {}).get("params") or {}).get("vectors") or {}

    def create(self, vectors: dict) -> None:
        _request(
            "PUT", f"{self.base}/collections/{self.collection}",
            {"vectors": vectors or {"size": 4, "distance": "Cosine"}},
        )

    def drop(self) -> None:
        _request("DELETE", f"{self.base}/collections/{self.collection}")

    def scroll_all_with_vectors(self, limit: int = 64) -> list[dict]:
        records: list[dict] = []
        offset = None
        while True:
            body: dict[str, Any] = {
                "limit": limit, "with_payload": True, "with_vector": True,
            }
            if offset is not None:
                body["offset"] = offset
            out = _request(
                "POST", f"{self.base}/collections/{self.collection}/points/scroll", body
            )
            result = out.get("result") or {}
            records.extend(result.get("points") or [])
            offset = result.get("next_page_offset")
            if offset is None:
                return records

    def upsert(self, points: Sequence[dict]) -> None:
        if not points:
            return
        _request(
            "PUT", f"{self.base}/collections/{self.collection}/points?wait=true",
            {"points": list(points)},
        )

    def delete(self, ids: Sequence[str]) -> None:
        if not ids:
            return
        _request(
            "POST", f"{self.base}/collections/{self.collection}/points/delete?wait=true",
            {"points": list(ids)},
        )

    def list_snapshots(self) -> list[dict]:
        out = _request("GET", f"{self.base}/collections/{self.collection}/snapshots")
        return list(out.get("result") or [])

    def delete_snapshot(self, name: str) -> None:
        _request(
            "DELETE", f"{self.base}/collections/{self.collection}/snapshots/{name}",
        )

    def snapshot(self) -> str | None:
        try:
            out = _request(
                "POST", f"{self.base}/collections/{self.collection}/snapshots", {},
                timeout=120.0,
            )
            name = (out.get("result") or {}).get("name")
            return str(name) if name else None
        except (urllib.error.URLError, OSError):
            return None


def scroll_filtered_records(
    client, flt: dict | None, *, with_vector: bool = False, limit: int = 250,
) -> list[dict]:
    """Read every filtered page across Qdrant client API variants."""
    records: list[dict] = []
    offset: Any = None
    seen_offsets: set[str] = set()
    while True:
        offset_supported = True
        if hasattr(client, "scroll_filtered_page"):
            page = client.scroll_filtered_page(
                flt, with_vector=with_vector, limit=limit, offset=offset,
            )
        else:
            try:
                page = client.scroll_filtered(
                    flt, with_vector=with_vector, limit=limit, offset=offset,
                )
            except TypeError:
                offset_supported = False
                page = client.scroll_filtered(flt, with_vector=with_vector, limit=limit)
        if isinstance(page, dict):
            result = page.get("result") or {}
            page_records = page.get("points") or result.get("points") or []
            next_offset = page.get("next_page_offset") or result.get("next_page_offset")
        else:
            page_records = page or []
            next_offset = None
        records.extend(page_records)
        if not page_records:
            break
        if isinstance(page, dict):
            if next_offset is None:
                break
            offset = next_offset
        else:
            if not offset_supported or len(page_records) < limit:
                break
            offset = page_records[-1].get("id")
            if offset is None:
                break
        marker = str(offset)
        if marker in seen_offsets:
            break
        seen_offsets.add(marker)
    return records


def ensure_payload_indexes(cfg, client: QdrantRest | None = None) -> None:
    client = client or QdrantRest.for_cfg(cfg)
    for field, schema in (
        ("archived", "bool"), ("origin", "keyword"), ("dream_state", "keyword"),
        ("categories", "keyword"), ("project_id", "keyword"), ("tags", "keyword"),
    ):
        client.create_payload_index(field, schema)


__all__ = ["QdrantRest", "_request", "ensure_payload_indexes", "scroll_filtered_records"]
