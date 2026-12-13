"""OpenTelemetry tracing setup for the gateway."""

import logging

from opentelemetry.sdk.resources import DEPLOYMENT_ENVIRONMENT, SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

from app.config import Settings

logger = logging.getLogger(__name__)


def parse_otlp_headers(raw_headers: str | None) -> dict[str, str]:
    """Parse comma-separated OTLP headers without logging secret values."""
    parsed: dict[str, str] = {}
    if not raw_headers:
        return parsed
    for item in raw_headers.split(","):
        key, separator, value = item.partition("=")
        if separator and key.strip():
            parsed[key.strip()] = value.strip()
    return parsed


def create_tracer_provider(settings: Settings) -> TracerProvider:
    """Create an app-scoped SDK provider, optionally exporting OTLP over HTTP."""
    resource = Resource.create(
        {
            SERVICE_NAME: settings.otel_service_name,
            DEPLOYMENT_ENVIRONMENT: settings.app_env,
        }
    )
    provider = TracerProvider(
        resource=resource,
        sampler=ParentBased(root=TraceIdRatioBased(settings.otel_trace_sample_ratio)),
    )

    if settings.otel_exporter_otlp_endpoint:
        headers = (
            settings.otel_exporter_otlp_headers.get_secret_value()
            if settings.otel_exporter_otlp_headers
            else None
        )
        exporter = OTLPSpanExporter(
            endpoint=settings.otel_exporter_otlp_endpoint,
            headers=parse_otlp_headers(headers),
        )
        provider.add_span_processor(BatchSpanProcessor(exporter))
        logger.info("OpenTelemetry OTLP trace export enabled.")
    else:
        logger.info("OpenTelemetry tracing initialized without an OTLP exporter.")

    return provider
