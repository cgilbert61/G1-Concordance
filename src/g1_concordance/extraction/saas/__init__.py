"""SaaS describe connectors package."""

from g1_concordance.extraction.saas.connectors import (
    NetSuiteConnector,
    SalesforceConnector,
    SAPConnector,
    ServiceNowConnector,
    WorkdayConnector,
)

__all__ = [
    "NetSuiteConnector",
    "SAPConnector",
    "SalesforceConnector",
    "ServiceNowConnector",
    "WorkdayConnector",
]
