"""
Task Scheduler - Intelligent task assignment and dependency management
"""

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Set

from pydantic import BaseModel

logger = logging.getLogger(__name__)


class TaskStatus(str, Enum):
    """Task status states"""

    PENDING = "pending"
    QUEUED = "queued"
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"


class TaskPriority(int, Enum):
    """Task priority levels"""

    CRITICAL = 10
    HIGH = 7
    MEDIUM = 5
    LOW = 3
    BACKGROUND = 1


class Task(BaseModel):
    """Task definition"""

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    title: str
    description: str
    priority: TaskPriority = TaskPriority.MEDIUM
    status: TaskStatus = TaskStatus.PENDING
    agent_type: Optional[str] = None  # Required agent type
    assigned_agent: Optional[str] = None
    dependencies: List[str] = []  # List of task IDs
    estimated_duration: Optional[int] = None  # seconds
    deadline: Optional[datetime] = None
    created_at: datetime = field(default_factory=datetime.utcnow)
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    metadata: Dict[str, Any] = {}
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    retry_count: int = 0
    max_retries: int = 3

    class Config:
        use_enum_values = True


@dataclass
class TaskDependencyGraph:
    """Task dependency graph for topological sorting"""

    tasks: Dict[str, Task] = field(default_factory=dict)
    adjacency_list: Dict[str, List[str]] = field(default_factory=dict)
    in_degree: Dict[str, int] = field(default_factory=dict)

    def add_task(self, task: Task) -> None:
        """Add a task to the graph"""
        self.tasks[task.id] = task
        self.adjacency_list[task.id] = task.dependencies.copy()
        self.in_degree[task.id] = len(task.dependencies)

        # Update in-degrees for dependencies
        for dep_id in task.dependencies:
            if dep_id not in self.in_degree:
                self.in_degree[dep_id] = 0

    def get_ready_tasks(self) -> List[Task]:
        """Get tasks that are ready to be executed (no pending dependencies)"""
        ready = []
        for task_id, degree in self.in_degree.items():
            if degree == 0 and task_id in self.tasks:
                task = self.tasks[task_id]
                if task.status == TaskStatus.PENDING:
                    ready.append(task)
        return ready

    def mark_completed(self, task_id: str) -> None:
        """Mark a task as completed and update dependent tasks"""
        # Remove task from graph
        self.tasks.pop(task_id, None)
        self.in_degree.pop(task_id, None)

        # Update in-degrees of dependent tasks
        for dep_task_id, deps in self.adjacency_list.items():
            if task_id in deps:
                self.in_degree[dep_task_id] -= 1


class TaskScheduler:
    """
    Intelligent task scheduler with dependency management

    Features:
    - Task dependency resolution
    - Priority-based scheduling
    - Parallel task execution
    - Deadline management
    - Task retry logic
    - Resource-aware scheduling
    """

    def __init__(
        self,
        max_concurrent_tasks: int = 10,
    ) -> None:
        self.max_concurrent_tasks = max_concurrent_tasks
        self.tasks: Dict[str, Task] = {}
        self.dependency_graph = TaskDependencyGraph()
        self.active_tasks: Dict[str, Task] = {}
        self.completed_tasks: Dict[str, Task] = {}
        self.failed_tasks: Dict[str, Task] = {}

        # Statistics
        self.stats = {
            "total_tasks": 0,
            "completed_tasks": 0,
            "failed_tasks": 0,
            "cancelled_tasks": 0,
            "average_completion_time": 0.0,
        }

    def create_task(
        self,
        title: str,
        description: str,
        agent_type: Optional[str] = None,
        priority: TaskPriority = TaskPriority.MEDIUM,
        dependencies: Optional[List[str]] = None,
        estimated_duration: Optional[int] = None,
        deadline: Optional[datetime] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Task:
        """Create a new task"""
        task = Task(
            title=title,
            description=description,
            priority=priority,
            agent_type=agent_type,
            dependencies=dependencies or [],
            estimated_duration=estimated_duration,
            deadline=deadline,
            metadata=metadata or {},
        )

        self.tasks[task.id] = task
        self.dependency_graph.add_task(task)
        self.stats["total_tasks"] += 1

        logger.info(f"Created task: {task.id} - {task.title}")
        return task

    def get_task(self, task_id: str) -> Optional[Task]:
        """Get a task by ID"""
        return self.tasks.get(task_id)

    def get_ready_tasks(self) -> List[Task]:
        """Get tasks that are ready to be scheduled"""
        ready_tasks = self.dependency_graph.get_ready_tasks()

        # Filter by agent availability and max concurrent tasks
        if len(self.active_tasks) >= self.max_concurrent_tasks:
            return []

        # Sort by priority and deadline
        ready_tasks.sort(
            key=lambda t: (
                -t.priority.value,
                t.deadline if t.deadline else datetime.max,
            )
        )

        return ready_tasks[: self.max_concurrent_tasks - len(self.active_tasks)]

    def assign_task(self, task_id: str, agent_id: str) -> bool:
        """Assign a task to an agent"""
        task = self.tasks.get(task_id)
        if not task:
            logger.error(f"Task {task_id} not found")
            return False

        if task.status != TaskStatus.PENDING:
            logger.warning(f"Task {task_id} is not in PENDING state")
            return False

        task.assigned_agent = agent_id
        task.status = TaskStatus.ASSIGNED
        task.started_at = datetime.utcnow()

        logger.info(f"Assigned task {task_id} to agent {agent_id}")
        return True

    def start_task(self, task_id: str) -> bool:
        """Mark a task as started"""
        task = self.tasks.get(task_id)
        if not task:
            return False

        task.status = TaskStatus.IN_PROGRESS
        self.active_tasks[task_id] = task

        logger.info(f"Task {task_id} started")
        return True

    def complete_task(
        self,
        task_id: str,
        result: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Mark a task as completed"""
        task = self.tasks.get(task_id)
        if not task:
            return False

        task.status = TaskStatus.COMPLETED
        task.completed_at = datetime.utcnow()
        task.result = result

        # Move to completed tasks
        self.active_tasks.pop(task_id, None)
        self.completed_tasks[task_id] = task

        # Update dependency graph
        self.dependency_graph.mark_completed(task_id)

        # Update statistics
        self.stats["completed_tasks"] += 1
        if task.started_at:
            duration = (task.completed_at - task.started_at).total_seconds()
            self._update_average_completion_time(duration)

        logger.info(f"Task {task_id} completed")
        return True

    def fail_task(
        self,
        task_id: str,
        error: str,
        retry: bool = True,
    ) -> bool:
        """Mark a task as failed"""
        task = self.tasks.get(task_id)
        if not task:
            return False

        task.error = error

        # Check if should retry
        if retry and task.retry_count < task.max_retries:
            task.retry_count += 1
            task.status = TaskStatus.PENDING
            task.assigned_agent = None
            logger.info(f"Task {task_id} failed, retrying ({task.retry_count}/{task.max_retries})")
            return True

        # Mark as failed
        task.status = TaskStatus.FAILED
        task.completed_at = datetime.utcnow()

        # Move to failed tasks
        self.active_tasks.pop(task_id, None)
        self.failed_tasks[task_id] = task

        # Update statistics
        self.stats["failed_tasks"] += 1

        logger.error(f"Task {task_id} failed: {error}")
        return True

    def cancel_task(self, task_id: str) -> bool:
        """Cancel a task"""
        task = self.tasks.get(task_id)
        if not task:
            return False

        task.status = TaskStatus.CANCELLED
        self.active_tasks.pop(task_id, None)
        self.stats["cancelled_tasks"] += 1

        logger.info(f"Task {task_id} cancelled")
        return True

    def get_task_chain(self, task_id: str) -> List[Task]:
        """Get the dependency chain for a task"""
        chain = []
        visited = set()

        def traverse(tid: str) -> None:
            if tid in visited:
                return
            visited.add(tid)

            task = self.tasks.get(tid)
            if task:
                for dep_id in task.dependencies:
                    traverse(dep_id)
                chain.append(task)

        traverse(task_id)
        return chain

    def get_tasks_by_status(self, status: TaskStatus) -> List[Task]:
        """Get all tasks with a specific status"""
        return [t for t in self.tasks.values() if t.status == status]

    def get_tasks_by_agent(self, agent_id: str) -> List[Task]:
        """Get all tasks assigned to an agent"""
        return [t for t in self.tasks.values() if t.assigned_agent == agent_id]

    def get_overdue_tasks(self) -> List[Task]:
        """Get tasks that are past their deadline"""
        now = datetime.utcnow()
        return [
            t
            for t in self.tasks.values()
            if t.deadline and t.deadline < now and t.status != TaskStatus.COMPLETED
        ]

    def _update_average_completion_time(self, duration: float) -> None:
        """Update average task completion time"""
        completed = self.stats["completed_tasks"]
        current_avg = self.stats["average_completion_time"]
        new_avg = ((current_avg * (completed - 1)) + duration) / completed
        self.stats["average_completion_time"] = new_avg

    def get_stats(self) -> Dict[str, Any]:
        """Get scheduler statistics"""
        return {
            **self.stats,
            "pending_tasks": len(self.get_tasks_by_status(TaskStatus.PENDING)),
            "active_tasks": len(self.active_tasks),
            "blocked_tasks": len(self.get_tasks_by_status(TaskStatus.BLOCKED)),
            "overdue_tasks": len(self.get_overdue_tasks()),
        }

    async def schedule_loop(self) -> None:
        """Main scheduling loop"""
        while True:
            # Get ready tasks
            ready_tasks = self.get_ready_tasks()

            # TODO: Assign tasks to available agents
            # This will be implemented when we integrate with AgentManager

            # Check for overdue tasks
            overdue = self.get_overdue_tasks()
            if overdue:
                logger.warning(f"{len(overdue)} tasks are overdue")

            await asyncio.sleep(1)


# Singleton instance
_task_scheduler: Optional[TaskScheduler] = None


def get_task_scheduler() -> TaskScheduler:
    """Get or create task scheduler singleton"""
    global _task_scheduler

    if _task_scheduler is None:
        _task_scheduler = TaskScheduler()

    return _task_scheduler
