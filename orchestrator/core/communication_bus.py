"""
Communication Bus - Inter-agent messaging system
Supports Redis-based pub/sub, request/response, and broadcast messaging
"""

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

import redis.asyncio as aioredis
from pydantic import BaseModel

logger = logging.getLogger(__name__)


class MessageType(str, Enum):
    """Types of messages supported by the communication bus"""

    REQUEST = "request"
    RESPONSE = "response"
    EVENT = "event"
    NOTIFICATION = "notification"
    BROADCAST = "broadcast"


class MessagePriority(int, Enum):
    """Message priority levels"""

    CRITICAL = 10
    HIGH = 7
    MEDIUM = 5
    LOW = 3
    BACKGROUND = 1


class Message(BaseModel):
    """Standard message structure for inter-agent communication"""

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    sender: str
    receiver: str  # agent_id or "broadcast"
    type: MessageType
    priority: MessagePriority = MessagePriority.MEDIUM
    payload: Dict[str, Any]
    requires_response: bool = False
    correlation_id: Optional[str] = None
    ttl: int = 3600  # seconds

    class Config:
        use_enum_values = True


@dataclass
class MessageHandler:
    """Message handler registration"""

    pattern: str
    callback: Callable
    agent_id: str


class CommunicationBus:
    """
    Redis-based communication bus for inter-agent messaging

    Features:
    - Pub/Sub messaging
    - Request/Response pattern
    - Priority queues
    - Broadcast messaging
    - Message TTL
    - Dead letter queue
    """

    def __init__(
        self,
        redis_url: str = "redis://localhost:6379",
        channel_prefix: str = "uds",
    ) -> None:
        self.redis_url = redis_url
        self.channel_prefix = channel_prefix
        self.redis: Optional[aioredis.Redis] = None
        self.pubsub: Optional[aioredis.client.PubSub] = None
        self.handlers: Dict[str, List[MessageHandler]] = {}
        self.pending_responses: Dict[str, asyncio.Future] = {}
        self.running = False
        self._listener_task: Optional[asyncio.Task] = None

    async def connect(self) -> None:
        """Connect to Redis"""
        logger.info(f"Connecting to Redis at {self.redis_url}")
        self.redis = await aioredis.from_url(self.redis_url, decode_responses=True)
        self.pubsub = self.redis.pubsub()
        logger.info("Connected to Redis successfully")

    async def disconnect(self) -> None:
        """Disconnect from Redis"""
        logger.info("Disconnecting from Redis")
        self.running = False

        if self._listener_task:
            self._listener_task.cancel()
            try:
                await self._listener_task
            except asyncio.CancelledError:
                pass

        if self.pubsub:
            await self.pubsub.close()

        if self.redis:
            await self.redis.close()

        logger.info("Disconnected from Redis")

    def _get_channel_name(self, agent_id: str) -> str:
        """Get Redis channel name for an agent"""
        return f"{self.channel_prefix}:agent:{agent_id}"

    def _get_broadcast_channel(self) -> str:
        """Get Redis broadcast channel name"""
        return f"{self.channel_prefix}:broadcast"

    def _get_event_channel(self, event_type: str) -> str:
        """Get Redis event channel name"""
        return f"{self.channel_prefix}:event:{event_type}"

    async def register_agent(self, agent_id: str) -> None:
        """Register an agent to receive messages"""
        if not self.pubsub:
            raise RuntimeError("Not connected to Redis")

        channel = self._get_channel_name(agent_id)
        broadcast_channel = self._get_broadcast_channel()

        await self.pubsub.subscribe(channel, broadcast_channel)
        logger.info(f"Registered agent {agent_id} to channels: {channel}, {broadcast_channel}")

    async def unregister_agent(self, agent_id: str) -> None:
        """Unregister an agent from receiving messages"""
        if not self.pubsub:
            return

        channel = self._get_channel_name(agent_id)
        await self.pubsub.unsubscribe(channel)
        logger.info(f"Unregistered agent {agent_id} from channel: {channel}")

    async def subscribe_to_event(self, agent_id: str, event_type: str) -> None:
        """Subscribe an agent to specific event type"""
        if not self.pubsub:
            raise RuntimeError("Not connected to Redis")

        channel = self._get_event_channel(event_type)
        await self.pubsub.subscribe(channel)
        logger.info(f"Agent {agent_id} subscribed to event: {event_type}")

    def register_handler(
        self,
        agent_id: str,
        message_pattern: str,
        callback: Callable,
    ) -> None:
        """Register a message handler for an agent"""
        handler = MessageHandler(
            pattern=message_pattern,
            callback=callback,
            agent_id=agent_id,
        )

        if message_pattern not in self.handlers:
            self.handlers[message_pattern] = []

        self.handlers[message_pattern].append(handler)
        logger.info(f"Registered handler for pattern '{message_pattern}' from agent {agent_id}")

    async def send_message(
        self,
        sender: str,
        receiver: str,
        payload: Dict[str, Any],
        message_type: MessageType = MessageType.REQUEST,
        priority: MessagePriority = MessagePriority.MEDIUM,
        requires_response: bool = False,
        correlation_id: Optional[str] = None,
    ) -> Optional[Message]:
        """
        Send a message to another agent

        Args:
            sender: Sender agent ID
            receiver: Receiver agent ID or "broadcast"
            payload: Message payload
            message_type: Type of message
            priority: Message priority
            requires_response: Whether response is expected
            correlation_id: Correlation ID for request/response

        Returns:
            Response message if requires_response=True, None otherwise
        """
        if not self.redis:
            raise RuntimeError("Not connected to Redis")

        message = Message(
            sender=sender,
            receiver=receiver,
            type=message_type,
            priority=priority,
            payload=payload,
            requires_response=requires_response,
            correlation_id=correlation_id,
        )

        # Determine channel
        if receiver == "broadcast":
            channel = self._get_broadcast_channel()
        else:
            channel = self._get_channel_name(receiver)

        # Publish message
        message_json = message.json()
        await self.redis.publish(channel, message_json)

        logger.debug(f"Sent message {message.id} from {sender} to {receiver}")

        # Wait for response if required
        if requires_response:
            future = asyncio.Future()
            self.pending_responses[message.id] = future
            try:
                response = await asyncio.wait_for(future, timeout=60.0)
                return response
            except asyncio.TimeoutError:
                logger.warning(f"Timeout waiting for response to message {message.id}")
                return None
            finally:
                self.pending_responses.pop(message.id, None)

        return None

    async def broadcast_event(
        self,
        sender: str,
        event_type: str,
        payload: Dict[str, Any],
        priority: MessagePriority = MessagePriority.MEDIUM,
    ) -> None:
        """Broadcast an event to all subscribed agents"""
        if not self.redis:
            raise RuntimeError("Not connected to Redis")

        message = Message(
            sender=sender,
            receiver="broadcast",
            type=MessageType.EVENT,
            priority=priority,
            payload={"event_type": event_type, **payload},
        )

        # Publish to both broadcast channel and specific event channel
        broadcast_channel = self._get_broadcast_channel()
        event_channel = self._get_event_channel(event_type)

        message_json = message.json()
        await self.redis.publish(broadcast_channel, message_json)
        await self.redis.publish(event_channel, message_json)

        logger.info(f"Broadcast event '{event_type}' from {sender}")

    async def send_response(
        self,
        sender: str,
        original_message: Message,
        response_payload: Dict[str, Any],
    ) -> None:
        """Send a response to a request"""
        await self.send_message(
            sender=sender,
            receiver=original_message.sender,
            payload=response_payload,
            message_type=MessageType.RESPONSE,
            correlation_id=original_message.id,
        )

    async def _handle_message(self, raw_message: Dict[str, Any]) -> None:
        """Handle incoming message"""
        try:
            message = Message(**json.loads(raw_message["data"]))

            # Handle response to pending request
            if message.type == MessageType.RESPONSE and message.correlation_id:
                future = self.pending_responses.get(message.correlation_id)
                if future and not future.done():
                    future.set_result(message)
                    return

            # Find and execute handlers
            action = message.payload.get("action", "")
            matching_handlers = self.handlers.get(action, [])

            for handler in matching_handlers:
                try:
                    if asyncio.iscoroutinefunction(handler.callback):
                        await handler.callback(message)
                    else:
                        handler.callback(message)
                except Exception as e:
                    logger.error(f"Error in message handler: {e}", exc_info=True)

        except Exception as e:
            logger.error(f"Error handling message: {e}", exc_info=True)

    async def start_listening(self) -> None:
        """Start listening for messages"""
        if not self.pubsub:
            raise RuntimeError("Not connected to Redis")

        self.running = True
        logger.info("Started listening for messages")

        try:
            async for message in self.pubsub.listen():
                if not self.running:
                    break

                if message["type"] == "message":
                    await self._handle_message(message)
        except asyncio.CancelledError:
            logger.info("Message listener cancelled")
        except Exception as e:
            logger.error(f"Error in message listener: {e}", exc_info=True)
        finally:
            self.running = False

    def start_listener_task(self) -> None:
        """Start the listener as a background task"""
        if self._listener_task is None or self._listener_task.done():
            self._listener_task = asyncio.create_task(self.start_listening())
            logger.info("Started listener background task")

    async def get_message_stats(self) -> Dict[str, Any]:
        """Get message bus statistics"""
        if not self.redis:
            return {}

        stats = {
            "pending_responses": len(self.pending_responses),
            "registered_handlers": sum(len(h) for h in self.handlers.values()),
            "handler_patterns": list(self.handlers.keys()),
            "connected": self.redis is not None,
            "running": self.running,
        }

        return stats


# Singleton instance
_comm_bus: Optional[CommunicationBus] = None


async def get_communication_bus(
    redis_url: str = "redis://localhost:6379",
) -> CommunicationBus:
    """Get or create communication bus singleton"""
    global _comm_bus

    if _comm_bus is None:
        _comm_bus = CommunicationBus(redis_url=redis_url)
        await _comm_bus.connect()

    return _comm_bus
