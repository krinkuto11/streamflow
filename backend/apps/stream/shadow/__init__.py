"""Shadow Monitor components share a single ShadowBlankMonitorService instance.

The facade owns lifecycle, mutable state, locks and media adapters. Discovery
uses viewer identities to select targets. Probes own admission, cancellation,
persistent clients and fault confirmations. Recovery checks alternate sources,
switches, verifies the result and enforces cooldowns. Components do not start
workers on import or create additional service instances.
"""
