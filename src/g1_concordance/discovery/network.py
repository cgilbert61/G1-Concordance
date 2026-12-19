"""Declared-range network port fingerprinting (discovery only — reads nothing).

Strictly enforces Work Order §7 & §10: NEVER scans or probes any host outside
explicitly declared CIDR ranges.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from dataclasses import dataclass

STANDARD_DB_PORTS: dict[int, str] = {
    5432: "postgres",
    3306: "mysql",
    1433: "mssql",
    1521: "oracle",
}


@dataclass(frozen=True)
class FingerprintedEndpoint:
    host: str
    port: int
    suspected_dialect: str
    reachable: bool


def _tcp_probe(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def validate_host_in_declared_ranges(host: str, declared_cidrs: list[str]) -> None:
    """Refuse any target IP not contained within the declared CIDR ranges."""
    if not declared_cidrs:
        raise ValueError("Declared CIDR ranges are required; undeclared network scanning is forbidden.")
    networks = [ipaddress.ip_network(c, strict=False) for c in declared_cidrs]
    addr = ipaddress.ip_address(host)
    if not any(addr in net for net in networks):
        raise ValueError(
            f"Target host '{host}' is outside declared network ranges {declared_cidrs}; refused."
        )


def fingerprint_declared_ranges(
    declared_cidrs: list[str],
    *,
    target_hosts: list[str] | None = None,
    ports: dict[int, str] | None = None,
    timeout: float = 0.5,
    max_hosts_per_cidr: int = 256,
    probe_fn: Callable[[str, int, float], bool] = _tcp_probe,
) -> list[FingerprintedEndpoint]:
    """Fingerprint standard database ports strictly inside declared CIDR ranges."""
    if not declared_cidrs:
        raise ValueError("Declared CIDR ranges are required.")

    port_map = ports or STANDARD_DB_PORTS
    hosts_to_check: list[str] = []

    if target_hosts is not None:
        for h in target_hosts:
            validate_host_in_declared_ranges(h, declared_cidrs)
            hosts_to_check.append(h)
    else:
        for cidr in declared_cidrs:
            net = ipaddress.ip_network(cidr, strict=False)
            for idx, ip in enumerate(net.hosts()):
                if idx >= max_hosts_per_cidr:
                    break
                hosts_to_check.append(str(ip))

    results: list[FingerprintedEndpoint] = []
    for host in sorted(set(hosts_to_check)):
        for port, dialect in sorted(port_map.items()):
            if probe_fn(host, port, timeout):
                results.append(
                    FingerprintedEndpoint(
                        host=host,
                        port=port,
                        suspected_dialect=dialect,
                        reachable=True,
                    )
                )
    return results
