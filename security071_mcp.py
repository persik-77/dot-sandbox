"""Full-source alias for the single, digest-bound MCP implementation and limits."""
import sys
import integrations
from integrations import Refused, Task, open_task

__all__ = ('Refused', 'Task', 'open_task')
sys.modules[__name__] = integrations
