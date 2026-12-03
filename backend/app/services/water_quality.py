"""水质监测领域服务：链接站点登记和营养盐监测，为赤潮预警提供水质基础数据。

停站接续规则：
- 上传分两段：「申请上传」先拿上传受理号（待上传），「确认送达」凭受理号或停站交接回执送成；
- 站点停用后禁止从原站起新的上传申请，已有受理号只供本次续办；
- 原班凭旧受理号送成，代理站凭已受理交接回执续办，同一水样只允许一份有效水质记录；
- 掉线重发按受理号/水样编号幂等，已送成的再次送达直接拒绝，不会产生第二条有效记录；
- 未列入交接的草稿，代理站不能凭回执接收。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.services.cross_module import CrossModule
from app.services.station_handover import StationHandoverService
from app.store import store


class WaterQualityService(BaseModuleService):
    MODULE = "water_quality"
    ENTITY = "水质数据"
    OPERATION_TERM = "采集数据"
    ACTION_HOLD = None
    LIST_FIELDS = ["监测站点", "水样编号", "水温读数", "盐度读数", "溶解氧", "pH值", "浊度", "监测时间", "备注说明"]
    REQUIRED_FIELDS = ["监测站点", "水温读数", "盐度读数"]
    STATUS_ORDER = ["待采集", "已采集", "待上传", "已上传", "异常数据"]
    ACTION_RULES = {
        "采集数据": "已采集",
        "申请上传": "待上传",
        "确认送达": "已上传",
        "标记异常": "异常数据",
    }
    NEGATIVE_ACTIONS = []

    def list_entries(self, *, filters=None, keyword=None, status=None, page=1, size=20):
        items, total = super().list_entries(filters=filters, keyword=keyword, status=status, page=page, size=size)
        for item in items:
            station_name = item.get("监测站点", "")
            nutrients = CrossModule.nutrients_by_station(store, station_name)
            stations = [s for s in CrossModule.stations(store) if s.get("站点名称") == station_name]
            item["_link_nutrient"] = len(nutrients)
            item["_link_station"] = stations[0].get("status", "未知") if stations else "未登记"
            item["_station_active"] = any(s.get("status") == "运行中" for s in stations)
            item["_link_handover"] = item.get("交接回执", "")
        return items, total

    def cross_module_snapshot(self) -> dict:
        rows = store.rows(self.MODULE)
        all_stations = CrossModule.stations(store, active_only=True)
        quality_dist = {}
        for s in all_stations:
            name = s.get("站点名称", "")
            quality_dist[name] = len(CrossModule.water_quality_by_station(store, name))
        return {
            "total_quality": len(rows),
            "stations_with_data": sum(1 for v in quality_dist.values() if v > 0),
            "station_breakdown": quality_dist,
        }

    def run_action(self, entry_id: int, action: str, params: dict[str, Any] | None = None):
        # 确认送达可能改到交接模块状态，两模块同一事务提交，保证双写一致。
        with store.edit_multi(("water_quality", "station_register", "station_handover")):
            return self._run_action(entry_id, action, params or {})

    def _run_action(self, entry_id: int, action: str, params: dict[str, Any]):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action == "采集数据":
            if entry.get("status") != "待采集":
                return None, f"水样{entry.get('水样编号') or entry_id}当前状态为{entry.get('status')}，不能重复采集"
            entry["status"] = target
            entry["pending"] = True
            return entry, "水质数据已采集，等待上传"

        if action == "申请上传":
            return self._apply_upload(entry)

        if action == "确认送达":
            return self._confirm_delivery(entry, params)

        if action == "标记异常":
            entry["status"] = target
            entry["pending"] = True
            entry["abnormal"] = True
            self._on_status_change(entry_id, action, target)
            return entry, f"水样{entry.get('水样编号') or entry_id}已标记异常"

        return None, f"动作「{action}」暂未开放"

    # ── 第一段：申请上传，生成上传受理号 ──

    def _apply_upload(self, entry: dict[str, Any]):
        sample_no = entry.get("水样编号") or entry["id"]
        if entry.get("status") == "已上传":
            return None, f"水样{sample_no}已上传，不能重复申请"
        # 掉线重发申请：受理号只发一次，原样返回同一个号，不产生第二笔申请。
        if entry.get("status") == "待上传" and entry.get("上传受理号"):
            return entry, f"水样{sample_no}的上传申请已受理，受理号：{entry['上传受理号']}（请凭此号确认送达）"
        if entry.get("status") not in ("已采集",):
            return None, f"水样{sample_no}当前状态为{entry.get('status')}，仅已采集记录可申请上传"
        station = next(
            (s for s in store.rows("station_register")
             if s.get("站点名称") == entry.get("监测站点")),
            None,
        )
        if station and station.get("status") == "已停用":
            return None, (
                f"原站「{entry.get('监测站点')}」已停用，禁止从原站起新的上传；"
                "已有受理号可继续本次续办，或由代理站凭停站交接回执接续"
            )
        # 受理号只生成一次；掉线重发申请时原样返回，保证原班拿到同一个号。
        if not entry.get("上传受理号"):
            seq = sum(1 for q in store.rows(self.MODULE) if q.get("上传受理号")) + 1
            entry["上传受理号"] = f"UP-2026-{seq:04d}"
        entry["status"] = "待上传"
        entry["pending"] = True
        entry.setdefault("原采样地点", entry.get("监测站点", ""))
        entry.setdefault("原采样时间", entry.get("监测时间", ""))
        return entry, f"水样{sample_no}的上传申请已受理，受理号：{entry['上传受理号']}（停站后仍可凭此号续办本次上传）"

    # ── 第二段：确认送达，原班旧号 / 代理交接回执两条通道，只允许一份有效记录 ──

    def _confirm_delivery(self, entry: dict[str, Any], params: dict[str, Any]):
        sample_no = entry.get("水样编号") or entry["id"]

        if entry.get("status") == "已上传":
            # 掉线重发：交接和上传加起来只能有一份有效水质记录。
            return None, (
                f"水样{sample_no}已由{entry.get('最终送成方', '原班')}送成（受理号{entry.get('上传受理号', '—')}），"
                "重复送达不再写入第二条有效记录"
            )
        if entry.get("status") not in ("待上传", "已采集"):
            return None, f"水样{sample_no}当前状态为{entry.get('status')}，不在待上传接续范围"

        # 已列入交接但代理尚未签收：交接与上传两个请求都在等待写入，
        # 同一水样办理权暂时冻结，两边都受理后才恢复发送。
        pending_receipt = entry.get("交接回执")
        if pending_receipt:
            handover_entry = store.find_by("station_handover", "回执编号", pending_receipt)
            if handover_entry and handover_entry.get("status") == "待受理":
                return None, (
                    f"水样{sample_no}已列入交接回执{pending_receipt}，交接尚未由代理站签收，"
                    "原班与代理站的送达请求均挂起，待两边受理后再恢复发送"
                )

        accept_no = str(params.get("受理号") or "").strip()
        receipt_no = str(params.get("交接回执") or "").strip()
        sender = str(params.get("送达方") or "").strip()

        via_proxy = False
        if accept_no:
            # 原班通道：已有受理号只供本次上传续办。
            if not entry.get("上传受理号"):
                return None, f"水样{sample_no}尚未取得上传受理号，请先申请上传"
            if accept_no != entry["上传受理号"]:
                return None, (
                    f"受理号{accept_no}与水样{sample_no}的登记受理号{entry['上传受理号']}不一致，"
                    "受理号只供本次上传续办，不能用于其他水样"
                )
        elif receipt_no:
            # 代理通道：必须是已受理且覆盖该水样的交接回执。
            handover = StationHandoverService.find_accepted(receipt_no)
            if handover is None:
                return None, f"交接回执{receipt_no}不存在或尚未由代理站签收，不能据此续办"
            linked_ids = {
                int(token)
                for token in str(handover.get("交接水质ID", "")).split(",")
                if token.strip()
            }
            if int(entry["id"]) not in linked_ids:
                return None, (
                    f"水样{sample_no}未列入交接回执{receipt_no}，未交接的草稿不予接收"
                )
            via_proxy = True
        else:
            return None, "确认送达需要凭证：原班提供上传受理号，代理站提供停站交接回执"

        entry["status"] = "已上传"
        entry["pending"] = False
        entry["送成时间"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if via_proxy:
            entry["上传通道"] = "代理站接续"
            entry["最终送成方"] = sender or f"代理站{handover.get('代理站名称', '')}"
            entry["接续交接回执"] = receipt_no
        else:
            entry["上传通道"] = "原站续办"
            entry["最终送成方"] = sender or f"原班（{entry.get('监测站点', '')}）"
        # 采样地点/时间始终保留原站那次记录，接续不改写。
        entry["原采样地点"] = entry.get("原采样地点") or entry.get("监测站点", "")
        entry["原采样时间"] = entry.get("原采样时间") or entry.get("监测时间", "")
        self._on_status_change(entry["id"], "确认送达", "已上传")
        return entry, (
            f"水样{sample_no}已送成：{entry['最终送成方']}通过{entry['上传通道']}完成上传，"
            f"原采样地点{entry['原采样地点']}、采样时间{entry['原采样时间']}仍可查询"
        )

    def _on_status_change(self, entry_id: int, action: str, target: str) -> None:
        if target == "异常数据":
            entry = store.find(self.MODULE, entry_id)
            if entry:
                station = entry.get("监测站点", "")
                nutrients = CrossModule.nutrients_by_station(store, station)
                for n in nutrients:
                    if n.get("status") not in ("超标预警",):
                        n["status"] = "超标预警"
                        n["abnormal"] = True
