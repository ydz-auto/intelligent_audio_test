# -*- coding: utf-8 -*-
"""TaskDataService ACL 仓储接口

e2e_test_service 通过此接口访问 task_service 的任务统计数据、
TestResult / TaskCase 的读写、维度评估结果等。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

from e2e_test_service.domain.dto import (
    DimensionResultDTO,
    TaskCaseDTO,
    TaskDeviceDTO,
    TestResultDTO,
)


class TaskDataAclRepository(ABC):
    """任务数据服务 ACL 仓储接口"""

    @abstractmethod
    def has_running_e2e_tasks(self) -> bool:
        """检查是否有运行中的 E2E 任务"""

    @abstractmethod
    def get_task_devices(self, task_id: str) -> List[TaskDeviceDTO]:
        """查询任务关联的设备记录

        查询失败（gRPC 异常 / 服务端返回失败）上抛 AclQueryError，
        与「任务没有关联设备」的空列表区分（INT-2255）。
        """

    @abstractmethod
    def get_test_result_by_id(self, result_id: int) -> Optional[TestResultDTO]:
        """按 ID 查询 TestResult"""

    @abstractmethod
    def update_test_result_algorithm_result(self, result_id: int,
                                             algorithm_result: str) -> bool:
        """更新 TestResult.algorithm_result"""

    @abstractmethod
    def update_test_result_status(self, result_id: int,
                                  execution_status: str) -> bool:
        """更新 TestResult.execution_status"""

    @abstractmethod
    def update_test_result_outcome(self, result_id: int,
                                   algorithm_result: Optional[str] = None,
                                   execution_status: Optional[str] = None,
                                   response_time: Optional[int] = None,
                                   error_message: Optional[str] = None,
                                   result_data_path: Optional[str] = None,
                                   result_type: Optional[str] = None) -> bool:
        """一次性更新 TestResult 终态字段（algorithm_result/execution_status/response_time/error_message/result_data_path/result_type）"""

    @abstractmethod
    def get_task_case_by_ids(self, task_id: str,
                             case_ids: List[str]) -> List[TaskCaseDTO]:
        """按 task_id 和 case_ids 查询 TaskCase"""

    @abstractmethod
    def update_task_case_status(self, task_id: str, case_id: str,
                                status: str = '', execution_status: str = '',
                                evaluation_status: str = '',
                                error_message: str = '',
                                started_at=None, completed_at=None,
                                tc_rel_id: Optional[int] = None) -> bool:
        """更新 TaskCase 状态（started_at/completed_at 为 datetime 或 ISO8601 字符串，None 不更新）

        status 为空时由 task_service 按 execution/evaluation 状态推导复合状态
        （derive_task_case_status），与 task_service 服务端契约对齐。
        INT-604：tc_rel_id 可选——多路由下按路由行精确命中。
        """

    @abstractmethod
    def get_dimension_results_by_result_ids(self,
                                            result_ids: List[int]) -> List[DimensionResultDTO]:
        """按 result_ids 查询维度评估结果"""
