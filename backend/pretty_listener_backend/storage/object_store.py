from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol
from urllib.parse import quote

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from pretty_listener_backend.errors import AppError
from pretty_listener_backend.settings import AppSettings

if TYPE_CHECKING:
    from types_boto3_s3 import S3Client


@dataclass(frozen=True)
class PresignedUpload:
    url: str
    method: str
    headers: dict[str, str]
    expires_in: int


@dataclass(frozen=True)
class ObjectMetadata:
    size_bytes: int
    content_type: str | None
    metadata: dict[str, str]


class ObjectStorage(Protocol):
    async def prepare_upload(
        self,
        key: str,
        *,
        content_type: str,
        expires_in: int,
        metadata: dict[str, str],
    ) -> PresignedUpload: ...

    async def head(self, key: str) -> ObjectMetadata: ...

    async def read(self, key: str) -> bytes: ...

    async def delete(self, key: str) -> None: ...

    async def healthcheck(self) -> None: ...


class InMemoryObjectStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.content_types: dict[str, str] = {}
        self.object_metadata: dict[str, dict[str, str]] = {}

    async def prepare_upload(
        self,
        key: str,
        *,
        content_type: str,
        expires_in: int,
        metadata: dict[str, str],
    ) -> PresignedUpload:
        self.content_types[key] = content_type
        self.object_metadata[key] = dict(metadata)
        return PresignedUpload(
            url=f"memory://pretty-listener/{quote(key)}",
            method="PUT",
            headers={"Content-Type": content_type},
            expires_in=expires_in,
        )

    async def put(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        metadata: dict[str, str] | None = None,
    ) -> None:
        self.objects[key] = bytes(data)
        self.content_types[key] = content_type
        if metadata is not None:
            self.object_metadata[key] = dict(metadata)

    async def head(self, key: str) -> ObjectMetadata:
        try:
            data = self.objects[key]
        except KeyError as exc:
            raise AppError(
                "AUDIO_OBJECT_NOT_FOUND",
                "The uploaded audio object was not found",
                status_code=409,
            ) from exc
        return ObjectMetadata(
            size_bytes=len(data),
            content_type=self.content_types.get(key),
            metadata=self.object_metadata.get(key, {}),
        )

    async def read(self, key: str) -> bytes:
        try:
            return self.objects[key]
        except KeyError as exc:
            raise AppError(
                "AUDIO_OBJECT_NOT_FOUND",
                "The uploaded audio object was not found",
                status_code=409,
            ) from exc

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)
        self.content_types.pop(key, None)
        self.object_metadata.pop(key, None)

    async def healthcheck(self) -> None:
        return None


class S3ObjectStorage:
    def __init__(self, settings: AppSettings) -> None:
        self.bucket = settings.s3_bucket
        config = Config(signature_version="s3v4", s3={"addressing_style": "path"})
        access_key = settings.s3_access_key.get_secret_value()
        secret_key = settings.s3_secret_key.get_secret_value()
        self._client: S3Client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=settings.s3_region,
            config=config,
        )
        public_endpoint = settings.s3_public_endpoint_url or settings.s3_endpoint_url
        self._presign_client: S3Client = boto3.client(
            "s3",
            endpoint_url=public_endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=settings.s3_region,
            config=config,
        )

    async def ensure_bucket(self) -> None:
        def ensure() -> None:
            try:
                self._client.head_bucket(Bucket=self.bucket)
            except ClientError:
                self._client.create_bucket(Bucket=self.bucket)

        await asyncio.to_thread(ensure)

    async def prepare_upload(
        self,
        key: str,
        *,
        content_type: str,
        expires_in: int,
        metadata: dict[str, str],
    ) -> PresignedUpload:
        params = {
            "Bucket": self.bucket,
            "Key": key,
            "ContentType": content_type,
            "Metadata": metadata,
        }
        url = await asyncio.to_thread(
            self._presign_client.generate_presigned_url,
            "put_object",
            Params=params,
            ExpiresIn=expires_in,
            HttpMethod="PUT",
        )
        headers = {"Content-Type": content_type}
        headers.update({f"x-amz-meta-{name}": value for name, value in metadata.items()})
        return PresignedUpload(url=url, method="PUT", headers=headers, expires_in=expires_in)

    async def head(self, key: str) -> ObjectMetadata:
        try:
            response = await asyncio.to_thread(
                self._client.head_object, Bucket=self.bucket, Key=key
            )
        except ClientError as exc:
            raise AppError(
                "AUDIO_OBJECT_NOT_FOUND",
                "The uploaded audio object was not found",
                status_code=409,
            ) from exc
        return ObjectMetadata(
            size_bytes=int(response["ContentLength"]),
            content_type=response.get("ContentType"),
            metadata=dict(response.get("Metadata", {})),
        )

    async def read(self, key: str) -> bytes:
        try:
            response = await asyncio.to_thread(self._client.get_object, Bucket=self.bucket, Key=key)
            return await asyncio.to_thread(response["Body"].read)
        except ClientError as exc:
            raise AppError(
                "AUDIO_OBJECT_NOT_FOUND",
                "The uploaded audio object was not found",
                status_code=409,
            ) from exc

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._client.delete_object, Bucket=self.bucket, Key=key)

    async def healthcheck(self) -> None:
        await asyncio.to_thread(self._client.head_bucket, Bucket=self.bucket)


def build_object_storage(settings: AppSettings) -> ObjectStorage:
    if settings.object_storage_backend == "memory":
        return InMemoryObjectStorage()
    return S3ObjectStorage(settings)
