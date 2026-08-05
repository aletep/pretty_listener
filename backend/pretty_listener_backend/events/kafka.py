from __future__ import annotations

import ssl
from typing import Any

from pretty_listener_backend.settings import AppSettings


def kafka_client_kwargs(settings: AppSettings) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"security_protocol": settings.kafka_security_protocol}
    if settings.kafka_security_protocol in {"SSL", "SASL_SSL"}:
        context = ssl.create_default_context(cafile=settings.kafka_ssl_cafile)
        if settings.kafka_ssl_certfile:
            context.load_cert_chain(
                settings.kafka_ssl_certfile,
                keyfile=settings.kafka_ssl_keyfile,
            )
        kwargs["ssl_context"] = context
    if settings.kafka_security_protocol in {"SASL_PLAINTEXT", "SASL_SSL"}:
        kwargs.update(
            sasl_mechanism=settings.kafka_sasl_mechanism,
            sasl_plain_username=settings.kafka_sasl_username,
            sasl_plain_password=(
                settings.kafka_sasl_password.get_secret_value()
                if settings.kafka_sasl_password
                else None
            ),
        )
    return kwargs
