"""FASTBOT — fast, autonomous browser automation for tiny paid microtasks.

Step 1: persistent-browser engine + timing + benchmark (no UI yet).
"""
from fastbot.config import Settings
from fastbot.tasks.engine import TaskEngine, TaskResult, run_task_sync
from fastbot.timing import MetricsCollector, TaskTiming

__version__ = "0.1.0"
__all__ = ["Settings", "TaskEngine", "TaskResult", "run_task_sync", "MetricsCollector", "TaskTiming"]
