import asyncio
import json
from uuid import UUID

import httpx

MEDICINES_SCHEMA = {
    "name": "medicines",
    "fields": [
        {"name": "tenant_id", "type": "string", "facet": True},
        {"name": "brand_name", "type": "string"},
        {"name": "generic_name", "type": "string", "optional": True},
        {"name": "company_name", "type": "string", "optional": True},
        {"name": "barcode", "type": "string", "optional": True},
        {"name": "item_code", "type": "string", "optional": True},
        {"name": "total_stock", "type": "int64"},
        {"name": "nearest_expiry", "type": "int64", "optional": True},
        {"name": "min_sale_rate", "type": "float", "optional": True},
        {"name": "cf_.*", "type": "auto", "optional": True},
    ],
}


class TypesenseClient:
    def __init__(self, http: httpx.AsyncClient):
        self._http = http

    async def initialize(self) -> None:
        for attempt in range(20):
            try:
                response = await self._http.get("/collections/medicines")
                if response.status_code == 404:
                    created = await self._http.post("/collections", json=MEDICINES_SCHEMA)
                    if created.status_code != 409:
                        created.raise_for_status()
                    response = await self._http.get("/collections/medicines")
                response.raise_for_status()
                if not any(field["name"] == "company_name" for field in response.json()["fields"]):
                    company = next(field for field in MEDICINES_SCHEMA["fields"] if field["name"] == "company_name")
                    updated = await self._http.patch(
                        "/collections/medicines", json={"fields": [company]}, timeout=120,
                    )
                    response = await self._http.get("/collections/medicines")
                    response.raise_for_status()
                    if not any(field["name"] == "company_name" for field in response.json()["fields"]):
                        updated.raise_for_status()
                self._validate_schema(response.json())
                return
            except httpx.HTTPStatusError as error:
                if error.response.status_code < 500 or attempt == 19:
                    raise
            except httpx.TransportError:
                if attempt == 19:
                    raise
            await asyncio.sleep(1)

    @staticmethod
    def _validate_schema(schema: dict) -> None:
        fields = {field["name"]: field for field in schema["fields"]}
        for expected in MEDICINES_SCHEMA["fields"]:
            actual = fields.get(expected["name"], {})
            if any(actual.get(key) != value for key, value in expected.items()):
                raise RuntimeError(f"Incompatible medicines field: {expected['name']}")

    async def healthy(self) -> bool:
        response = await self._http.get("/health")
        response.raise_for_status()
        if response.json().get("ok") is not True:
            return False
        collection = await self._http.get("/collections/medicines")
        collection.raise_for_status()
        return True

    async def upsert_item(self, document: dict) -> None:
        response = await self._http.post(
            "/collections/medicines/documents", params={"action": "upsert"}, json=document,
        )
        response.raise_for_status()

    async def upsert_items(self, documents: list[dict]) -> None:
        if not documents:
            return
        response = await self._http.post(
            "/collections/medicines/documents/import", params={"action": "upsert"},
            content="\n".join(json.dumps(document) for document in documents),
            headers={"Content-Type": "text/plain"}, timeout=30,
        )
        response.raise_for_status()
        results = response.text.splitlines()
        if len(results) != len(documents) or not all(json.loads(line).get("success") for line in results):
            raise RuntimeError("Typesense rejected one or more item documents")

    async def remove_items(self, tenant_id: UUID, ids: list[UUID]) -> None:
        if not ids:
            return
        ids_filter = ",".join(str(UUID(str(id_))) for id_ in ids)
        filter_by = f"tenant_id:={UUID(str(tenant_id))} && id:[{ids_filter}]"
        response = await self._http.delete("/collections/medicines/documents", params={"filter_by": filter_by})
        response.raise_for_status()

    async def search_medicines(
        self, tenant_id: UUID, query: str, *, limit: int = 20, custom_keys: tuple[str, ...] = (),
    ) -> dict:
        fields = ["brand_name", "generic_name", "company_name", "barcode", "item_code"]
        params = {
            "q": query,
            "query_by": ",".join(fields + [f"cf_{key}" for key in custom_keys]),
            "filter_by": f"tenant_id:={UUID(str(tenant_id))}",
            "num_typos": 2,
            "per_page": limit,
        }
        path = "/collections/medicines/documents/search"
        response = await self._http.get(path, params=params)
        # A dynamic field is absent from the search schema until a document supplies a value.
        if custom_keys and response.status_code == 404 and "Could not find a field named `cf_" in response.text:
            schema = await self._http.get("/collections/medicines")
            schema.raise_for_status()
            indexed = {field["name"] for field in schema.json()["fields"] if field["type"] == "string"}
            params["query_by"] = ",".join(fields + [f"cf_{key}" for key in custom_keys if f"cf_{key}" in indexed])
            response = await self._http.get(path, params=params)
        response.raise_for_status()
        return response.json()
