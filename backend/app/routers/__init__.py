"""业务路由汇总：固定前缀路由先注册，通用模块资源路由兜底，避免动态路径截获。"""
from __future__ import annotations

from app.routers import resource, analysis, stats, handover

ROUTERS = [handover, analysis, stats, resource]
