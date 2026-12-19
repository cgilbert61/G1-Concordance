"""Reachability helpers: SSH bastion tunnels and corporate proxy configuration."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from g1_concordance.models import SystemConfig


@contextmanager
def open_reachability_endpoint(
    system: SystemConfig, ssh_key_path: str | None = None
) -> Iterator[tuple[str, int]]:
    """Yield (host, port) directly or through a configured SSH bastion tunnel."""
    if system.ssh_tunnel is None:
        yield system.host, system.port
        return

    try:
        from sshtunnel import SSHTunnelForwarder  # type: ignore[import-untyped]
    except ImportError as exc:
        raise RuntimeError(
            "SSH bastion tunneling requires optional dependency `g1-concordance[ssh]` (sshtunnel)."
        ) from exc

    tunnel = SSHTunnelForwarder(
        (system.ssh_tunnel.bastion_host, system.ssh_tunnel.bastion_port),
        ssh_username=system.ssh_tunnel.bastion_user,
        ssh_pkey=ssh_key_path,
        remote_bind_address=(system.host, system.port),
    )
    tunnel.start()
    try:
        yield "127.0.0.1", int(tunnel.local_bind_port)
    finally:
        tunnel.stop()
