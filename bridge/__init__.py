"""Offline local Bridge: no listener, browser, client, model or ambient config."""

from ._service import Backend, Reply, Request, Session, create_bridge

__all__ = ("Backend", "Reply", "Request", "Session", "create_bridge")
