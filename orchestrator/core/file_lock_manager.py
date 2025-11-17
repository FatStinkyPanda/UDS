"""
File Lock Manager - Distributed file locking system
Prevents concurrent modification conflicts between agents
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Set

import redis.asyncio as aioredis
from filelock import FileLock, Timeout

logger = logging.getLogger(__name__)


class LockType(str, Enum):
    """Types of file locks"""

    READ = "read"  # Multiple readers allowed
    WRITE = "write"  # Exclusive write access
    TRANSACTION = "transaction"  # Multi-file atomic operation


class LockPriority(int, Enum):
    """Lock request priority levels"""

    CRITICAL = 10  # Deployment, security fixes
    HIGH = 7  # Bug fixes, test failures
    MEDIUM = 5  # Features, refactoring
    LOW = 3  # Documentation, comments
    BACKGROUND = 1  # Cleanup, formatting


@dataclass
class LockRequest:
    """Lock request structure"""

    request_id: str
    agent_id: str
    file_path: str
    lock_type: LockType
    priority: LockPriority
    timestamp: float = field(default_factory=time.time)
    timeout: int = 300  # seconds


@dataclass
class FileLockInfo:
    """Information about an active file lock"""

    lock_id: str
    agent_id: str
    file_path: str
    lock_type: LockType
    acquired_at: datetime
    expires_at: datetime
    transaction_id: Optional[str] = None


class FileLockManager:
    """
    Distributed file lock manager using Redis

    Features:
    - Read/Write locks with multiple readers support
    - Priority-based lock queuing
    - Transaction locks for multi-file operations
    - Deadlock detection and resolution
    - Lock timeouts and auto-release
    - Lock statistics and monitoring
    """

    def __init__(
        self,
        redis_url: str = "redis://localhost:6379",
        default_timeout: int = 300,
        max_queue_size: int = 100,
    ) -> None:
        self.redis_url = redis_url
        self.default_timeout = default_timeout
        self.max_queue_size = max_queue_size
        self.redis: Optional[aioredis.Redis] = None

        # Local cache
        self.active_locks: Dict[str, FileLockInfo] = {}
        self.lock_queue: Dict[str, List[LockRequest]] = {}
        self.agent_locks: Dict[str, Set[str]] = {}  # agent_id -> set of file_paths

        # Statistics
        self.stats = {
            "locks_acquired": 0,
            "locks_released": 0,
            "locks_timeout": 0,
            "deadlocks_detected": 0,
            "queue_full_rejections": 0,
        }

    async def connect(self) -> None:
        """Connect to Redis"""
        logger.info(f"Connecting to Redis at {self.redis_url}")
        self.redis = await aioredis.from_url(self.redis_url, decode_responses=True)
        logger.info("File lock manager connected to Redis")

    async def disconnect(self) -> None:
        """Disconnect from Redis"""
        if self.redis:
            await self.redis.close()
        logger.info("File lock manager disconnected from Redis")

    def _get_lock_key(self, file_path: str) -> str:
        """Get Redis key for file lock"""
        return f"uds:lock:{file_path}"

    def _get_queue_key(self, file_path: str) -> str:
        """Get Redis key for lock queue"""
        return f"uds:lock:queue:{file_path}"

    async def acquire_lock(
        self,
        agent_id: str,
        file_path: str,
        lock_type: LockType = LockType.WRITE,
        priority: LockPriority = LockPriority.MEDIUM,
        timeout: Optional[int] = None,
        transaction_id: Optional[str] = None,
    ) -> bool:
        """
        Acquire a file lock

        Args:
            agent_id: ID of the agent requesting the lock
            file_path: Path to the file
            lock_type: Type of lock (READ, WRITE, TRANSACTION)
            priority: Lock priority
            timeout: Lock timeout in seconds
            transaction_id: Transaction ID for multi-file operations

        Returns:
            True if lock acquired, False otherwise
        """
        if not self.redis:
            raise RuntimeError("Not connected to Redis")

        timeout = timeout or self.default_timeout
        lock_key = self._get_lock_key(file_path)
        queue_key = self._get_queue_key(file_path)

        # Check if agent already has a lock on this file
        if agent_id in self.agent_locks and file_path in self.agent_locks[agent_id]:
            logger.warning(f"Agent {agent_id} already has a lock on {file_path}")
            return True

        # Check for read lock compatibility
        if lock_type == LockType.READ:
            existing_lock = await self.redis.get(lock_key)
            if existing_lock:
                lock_info = FileLockInfo(**eval(existing_lock))
                if lock_info.lock_type == LockType.READ:
                    # Multiple readers allowed
                    await self._add_reader(agent_id, file_path, timeout)
                    return True

        # Try to acquire lock immediately
        lock_acquired = await self._try_acquire_lock(
            agent_id, file_path, lock_type, timeout, transaction_id
        )

        if lock_acquired:
            self.stats["locks_acquired"] += 1
            return True

        # Add to queue
        queue_size = await self.redis.llen(queue_key)
        if queue_size >= self.max_queue_size:
            logger.warning(f"Lock queue full for {file_path}")
            self.stats["queue_full_rejections"] += 1
            return False

        # Queue the request
        request = LockRequest(
            request_id=f"{agent_id}:{file_path}:{time.time()}",
            agent_id=agent_id,
            file_path=file_path,
            lock_type=lock_type,
            priority=priority,
            timeout=timeout,
        )

        await self._queue_lock_request(request)

        # Wait for lock to be acquired
        start_time = time.time()
        while time.time() - start_time < timeout:
            lock_acquired = await self._try_acquire_lock(
                agent_id, file_path, lock_type, timeout, transaction_id
            )

            if lock_acquired:
                self.stats["locks_acquired"] += 1
                return True

            await asyncio.sleep(0.5)

        # Timeout
        logger.warning(f"Timeout acquiring lock for {file_path} by agent {agent_id}")
        self.stats["locks_timeout"] += 1
        await self._remove_from_queue(agent_id, file_path)
        return False

    async def _try_acquire_lock(
        self,
        agent_id: str,
        file_path: str,
        lock_type: LockType,
        timeout: int,
        transaction_id: Optional[str] = None,
    ) -> bool:
        """Try to acquire a lock immediately"""
        lock_key = self._get_lock_key(file_path)

        # Use Redis SET with NX (only if not exists) and EX (expiry)
        lock_info = FileLockInfo(
            lock_id=f"{agent_id}:{file_path}:{time.time()}",
            agent_id=agent_id,
            file_path=file_path,
            lock_type=lock_type,
            acquired_at=datetime.utcnow(),
            expires_at=datetime.utcnow() + timedelta(seconds=timeout),
            transaction_id=transaction_id,
        )

        lock_acquired = await self.redis.set(
            lock_key,
            str(lock_info.__dict__),
            nx=True,
            ex=timeout,
        )

        if lock_acquired:
            self.active_locks[file_path] = lock_info

            # Track agent locks
            if agent_id not in self.agent_locks:
                self.agent_locks[agent_id] = set()
            self.agent_locks[agent_id].add(file_path)

            logger.info(f"Agent {agent_id} acquired {lock_type.value} lock on {file_path}")
            return True

        return False

    async def _add_reader(
        self,
        agent_id: str,
        file_path: str,
        timeout: int,
    ) -> None:
        """Add a reader to an existing read lock"""
        readers_key = f"uds:lock:readers:{file_path}"
        await self.redis.sadd(readers_key, agent_id)
        await self.redis.expire(readers_key, timeout)

        if agent_id not in self.agent_locks:
            self.agent_locks[agent_id] = set()
        self.agent_locks[agent_id].add(file_path)

        logger.info(f"Agent {agent_id} added as reader to {file_path}")

    async def release_lock(
        self,
        agent_id: str,
        file_path: str,
    ) -> bool:
        """
        Release a file lock

        Args:
            agent_id: ID of the agent releasing the lock
            file_path: Path to the file

        Returns:
            True if lock released, False otherwise
        """
        if not self.redis:
            raise RuntimeError("Not connected to Redis")

        lock_key = self._get_lock_key(file_path)

        # Check if agent owns the lock
        lock_data = await self.redis.get(lock_key)
        if not lock_data:
            logger.warning(f"No lock found for {file_path}")
            return False

        lock_info = FileLockInfo(**eval(lock_data))

        # Handle read locks
        if lock_info.lock_type == LockType.READ:
            readers_key = f"uds:lock:readers:{file_path}"
            await self.redis.srem(readers_key, agent_id)
            reader_count = await self.redis.scard(readers_key)

            if reader_count == 0:
                # No more readers, release the lock
                await self.redis.delete(lock_key)
                await self.redis.delete(readers_key)
                self.active_locks.pop(file_path, None)

        else:
            # Write or transaction lock
            if lock_info.agent_id != agent_id:
                logger.warning(f"Agent {agent_id} doesn't own lock on {file_path}")
                return False

            await self.redis.delete(lock_key)
            self.active_locks.pop(file_path, None)

        # Remove from agent locks
        if agent_id in self.agent_locks:
            self.agent_locks[agent_id].discard(file_path)

        self.stats["locks_released"] += 1
        logger.info(f"Agent {agent_id} released lock on {file_path}")

        # Process queue
        await self._process_queue(file_path)

        return True

    async def _queue_lock_request(self, request: LockRequest) -> None:
        """Add a lock request to the priority queue"""
        queue_key = self._get_queue_key(request.file_path)

        # Store request with priority score
        score = request.priority.value + (1.0 / request.timestamp)
        await self.redis.zadd(
            queue_key,
            {str(request.__dict__): score},
        )

        logger.debug(f"Queued lock request for {request.file_path} by {request.agent_id}")

    async def _remove_from_queue(self, agent_id: str, file_path: str) -> None:
        """Remove a lock request from the queue"""
        queue_key = self._get_queue_key(file_path)

        # Get all requests
        requests = await self.redis.zrange(queue_key, 0, -1)

        # Find and remove matching request
        for req_str in requests:
            req = LockRequest(**eval(req_str))
            if req.agent_id == agent_id and req.file_path == file_path:
                await self.redis.zrem(queue_key, req_str)
                logger.debug(f"Removed lock request from queue for {file_path}")
                break

    async def _process_queue(self, file_path: str) -> None:
        """Process pending lock requests for a file"""
        queue_key = self._get_queue_key(file_path)

        # Get highest priority request
        requests = await self.redis.zrange(queue_key, 0, 0, desc=True)

        if not requests:
            return

        # Try to grant lock to highest priority request
        # This will be handled by the waiting agent in acquire_lock()
        logger.debug(f"Processing lock queue for {file_path}")

    async def release_all_locks(self, agent_id: str) -> None:
        """Release all locks held by an agent"""
        if agent_id not in self.agent_locks:
            return

        file_paths = list(self.agent_locks[agent_id])
        for file_path in file_paths:
            await self.release_lock(agent_id, file_path)

        logger.info(f"Released all locks for agent {agent_id}")

    async def get_lock_info(self, file_path: str) -> Optional[FileLockInfo]:
        """Get information about a file lock"""
        if not self.redis:
            return None

        lock_key = self._get_lock_key(file_path)
        lock_data = await self.redis.get(lock_key)

        if not lock_data:
            return None

        return FileLockInfo(**eval(lock_data))

    async def is_locked(self, file_path: str) -> bool:
        """Check if a file is locked"""
        lock_info = await self.get_lock_info(file_path)
        return lock_info is not None

    async def detect_deadlock(self) -> List[str]:
        """
        Detect potential deadlocks

        Returns:
            List of agent IDs involved in potential deadlocks
        """
        # Simple deadlock detection: agents waiting too long
        deadlocked_agents = []

        for file_path, lock_info in self.active_locks.items():
            if datetime.utcnow() > lock_info.expires_at:
                deadlocked_agents.append(lock_info.agent_id)
                logger.warning(f"Potential deadlock detected for agent {lock_info.agent_id}")
                self.stats["deadlocks_detected"] += 1

        return deadlocked_agents

    async def get_stats(self) -> Dict[str, any]:
        """Get file lock statistics"""
        return {
            **self.stats,
            "active_locks": len(self.active_locks),
            "agents_with_locks": len(self.agent_locks),
            "total_queued_requests": sum(
                await self.redis.zcard(self._get_queue_key(fp))
                for fp in self.active_locks.keys()
            )
            if self.redis
            else 0,
        }


# Singleton instance
_lock_manager: Optional[FileLockManager] = None


async def get_lock_manager(
    redis_url: str = "redis://localhost:6379",
) -> FileLockManager:
    """Get or create file lock manager singleton"""
    global _lock_manager

    if _lock_manager is None:
        _lock_manager = FileLockManager(redis_url=redis_url)
        await _lock_manager.connect()

    return _lock_manager
