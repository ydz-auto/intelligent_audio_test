# -*- coding: utf-8 -*-
"""transfer_agent 命令处理器辅助（从 transfer_handlers.py 拆出，行为不变）。"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from shared.models.common_enums import TransferStatus
from transfer_agent.domain.errors import PackageExpiredError
from transfer_agent.domain.events.transfer_events import TransferEvent

logger = logging.getLogger(__name__)


def default_event_sink(event: TransferEvent) -> None:
    logger.info('transfer_event=%s transfer_id=%s detail=%s',
                type(event).__name__, event.transfer_id, event)


def require_not_expired(package, now: Optional[datetime] = None) -> None:
    if package.is_expired(now):
        raise PackageExpiredError(
            f'transfer {package.transfer_id} 已超过 TTL={package.ttl_seconds}s，'
            f'expires_at={package.expires_at.isoformat()}'
        )


def require_transferring(package) -> None:
    package._require(TransferStatus.CREATED, TransferStatus.TRANSFERRING)
