"""Edge-profile runtime services: outbound cloud tunnel + MQTT ingest.

These run only under ``BRAIN_PROFILE=edge`` (or ``full`` for a single-box
deployment) and only when their env config is present — the brain stays
fully bootable without them.
"""
