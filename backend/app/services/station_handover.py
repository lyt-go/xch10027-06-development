"""停站交接领域服务：站点停用后，由代理站接续办理已采集未上传的水质资料。

业务规则：
- 交接回执（回执编号）在交接受理时生成，是后续水质续办的唯一凭证；
- 交接清单只接收「已受理」范围内的未完成水质记录，未列入交接的草稿不予接收；
- 原站交接与代理站签收在同一跨模块事务内完成，任一校验失败整体回滚；
- 交接关闭前必须等清单内水质全部送成，避免交接先结束、资料无人接续。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


# 交接清单允许接续的水质状态：已采集或已申请（待上传），已上传/待采集草稿不在范围内。
HANDOVER_ALLOWED_QUALITY_STATUS = ("已采集", "待上传")


class StationHandoverService(BaseModuleService):
    MODULE = "station_handover"
    ENTITY = "停站交接"
    OPERATION_TERM = "受理交接"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "原站名称", "代理站名称", "交接水质", "值班长", "交接说明",
        "回执编号", "受理时间", "交接水质ID",
    ]
    REQUIRED_FIELDS = ["原站名称", "代理站名称", "交接水质", "值班长"]
    STATUS_ORDER = ["待受理", "已受理", "已关闭"]
    ACTION_RULES = {"代理签收": "已受理", "关闭交接": "已关闭"}
    NEGATIVE_ACTIONS = []

    # ── 登记：交接受理（同时提交末段水质清单和代理站签收请求） ──

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        with store.edit_multi(("station_handover", "station_register", "water_quality")):
            return self._create_entry(values)

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        original_name = str(values["原站名称"]).strip()
        proxy_name = str(values["代理站名称"]).strip()

        original = next(
            (s for s in store.rows("station_register") if s.get("站点名称") == original_name),
            None,
        )
        if original is None:
            return None, [f"原站「{original_name}」未在站点登记中找到"]
        if original.get("status") != "已停用":
            return None, [f"原站「{original_name}」尚未停用，不能发起停站交接"]

        proxy = next(
            (s for s in store.rows("station_register") if s.get("站点名称") == proxy_name),
            None,
        )
        if proxy is None:
            return None, [f"代理站「{proxy_name}」未在站点登记中找到"]
        if proxy_name == original_name:
            return None, ["代理站与原站不能是同一站点"]
        if proxy.get("status") != "运行中":
            return None, [f"代理站「{proxy_name}」不是运行中站点，无法签收交接"]

        references = [
            token.strip() for token in str(values["交接水质"]).replace("，", ",").split(",")
            if token.strip()
        ]
        if not references:
            return None, ["交接水质清单为空，至少需要一笔已采集未上传的水质记录"]

        handover_rows = store.rows(self.MODULE)
        quality_rows = store.rows("water_quality")
        handover_id = max((int(row.get("id", 0)) for row in handover_rows), default=0) + 1
        receipt_no = f"HD-2026-{handover_id:04d}"

        resolved: list[dict[str, Any]] = []
        rejected: list[str] = []
        seen: set[int] = set()
        for token in references:
            quality = next(
                (q for q in quality_rows
                 if str(q.get("id")) == token or q.get("水样编号") == token),
                None,
            )
            if quality is None:
                rejected.append(f"{token}（查无此水质记录）")
                continue
            qid = int(quality["id"])
            if qid in seen:
                continue
            seen.add(qid)
            if quality.get("监测站点") != original_name:
                rejected.append(f"{token}（不属于原站{original_name}）")
                continue
            if quality.get("status") not in HANDOVER_ALLOWED_QUALITY_STATUS:
                rejected.append(f"{token}（状态为{quality.get('status')}，不在可交接范围）")
                continue
            if quality.get("交接回执"):
                rejected.append(f"{token}（已列入交接回执{quality['交接回执']}，办理权冲突）")
                continue
            resolved.append(quality)

        if rejected:
            return None, [f"交接清单核验未通过：{'；'.join(rejected)}"]
        if not resolved:
            return None, ["交接清单内没有可接续的水质记录"]

        entry = {"id": handover_id}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["回执编号"] = receipt_no
        entry["交接水质"] = "、".join(str(q.get("水样编号") or q["id"]) for q in resolved)
        entry["交接水质ID"] = ",".join(str(q["id"]) for q in resolved)
        entry["受理时间"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        entry["状态"] = "待受理"
        entry["status"] = "待受理"
        entry["pending"] = True
        entry["abnormal"] = False
        handover_rows.append(entry)

        # 把回执写回水质记录，锁定该水样的办理权；同时快照原站采样信息，
        # 后续无论由谁送成，采样地点和采样时间仍可追溯到原站那次记录。
        for quality in resolved:
            quality["交接回执"] = receipt_no
            quality["交接状态"] = "待代理签收"
            quality["原采样地点"] = quality.get("监测站点", "")
            quality["原采样时间"] = quality.get("监测时间", "")

        return entry, []

    # ── 动作：代理签收 / 关闭交接 ──

    def run_action(self, entry_id: int, action: str, params: dict[str, Any] | None = None):
        with store.edit_multi(("station_handover", "water_quality")):
            return self._run_action(entry_id, action, params or {})

    def _run_action(self, entry_id: int, action: str, params: dict[str, Any]):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action == "代理签收":
            if entry.get("status") != "待受理":
                return None, f"交接回执{entry.get('回执编号')}当前状态为{entry.get('status')}，不能重复签收"
            entry["status"] = target
            entry["pending"] = False
            for quality in self._linked_quality(entry):
                quality["交接状态"] = "代理已签收可续办"
            self._on_status_change(entry_id, action, target)
            return entry, f"交接回执{entry['回执编号']}已由代理站签收，待上传水质可凭回执续办"

        if action == "关闭交接":
            unfinished = [
                q for q in self._linked_quality(entry) if q.get("status") != "已上传"
            ]
            if unfinished:
                labels = "、".join(str(q.get("水样编号") or q["id"]) for q in unfinished)
                return None, f"尚有 {len(unfinished)} 笔水质未送成（{labels}），交接不能关闭"
            entry["status"] = target
            entry["pending"] = False
            self._on_status_change(entry_id, action, target)
            return entry, f"交接回执{entry['回执编号']}清单内水质已全部送成，交接关闭"

        return None, f"动作「{action}」暂未开放"

    # ── 查询辅助 ──

    def _linked_quality(self, entry: dict[str, Any]) -> list[dict[str, Any]]:
        ids = {
            int(token) for token in str(entry.get("交接水质ID", "")).split(",") if token.strip()
        }
        return [q for q in store.rows("water_quality") if int(q.get("id", 0)) in ids]

    @staticmethod
    def find_accepted(receipt_no: str) -> dict[str, Any] | None:
        """返回已受理（代理已签收）的交接回执；待受理/已关闭不能用于续办。"""
        entry = store.find_by("station_handover", "回执编号", receipt_no)
        if entry and entry.get("status") == "已受理":
            return entry
        return None

    def continuation_view(self, receipt_no: str) -> dict[str, Any]:
        """接续办理工作台：值班长凭停站交接回执核对原站资料和补传请求。"""
        entry = store.find_by(self.MODULE, "回执编号", receipt_no)
        if entry is None:
            return {"found": False, "message": f"交接回执 {receipt_no} 不存在"}
        items = []
        for quality in self._linked_quality(entry):
            items.append({
                "id": quality["id"],
                "水样编号": quality.get("水样编号", ""),
                "原采样地点": quality.get("原采样地点") or quality.get("监测站点", ""),
                "原采样时间": quality.get("原采样时间") or quality.get("监测时间", ""),
                "当前状态": quality.get("status", ""),
                "上传受理号": quality.get("上传受理号", ""),
                "交接状态": quality.get("交接状态", ""),
                "最终送成方": quality.get("最终送成方", ""),
                "送成时间": quality.get("送成时间", ""),
            })
        # 同站未列入交接的草稿：明确给出处置结果，不允许借回执接收。
        original_name = entry.get("原站名称", "")
        drafts = [
            q for q in store.rows("water_quality")
            if q.get("监测站点") == original_name
            and not q.get("交接回执")
            and q.get("status") in ("待采集", "已采集", "待上传")
        ]
        return {
            "found": True,
            "回执编号": receipt_no,
            "交接状态": entry.get("status", ""),
            "原站名称": original_name,
            "代理站名称": entry.get("代理站名称", ""),
            "清单总数": len(items),
            "有效上传数": sum(1 for q in items if q.get("当前状态") == "已上传"),
            "待补传数": sum(1 for q in items if q.get("当前状态") != "已上传"),
            "items": items,
            "drafts": [
                {
                    "id": q["id"],
                    "水样编号": q.get("水样编号", ""),
                    "当前状态": q.get("status", ""),
                    "处置结果": "未列入交接，不予接收，仍挂原站草稿",
                }
                for q in drafts
            ],
        }

    def list_entries(self, *, filters=None, keyword=None, status=None, page=1, size=20):
        items, total = super().list_entries(
            filters=filters, keyword=keyword, status=status, page=page, size=size)
        for item in items:
            linked = self._linked_quality(item)
            item["_link_quality"] = len(linked)
            item["_uploaded_quality"] = sum(1 for q in linked if q.get("status") == "已上传")
        return items, total
