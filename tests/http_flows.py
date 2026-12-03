"""停站接续办理 HTTP 全流程回归（标准库 urllib，python3 -I 运行）。

前置：后端已在 BASE 指向的地址启动，使用全新数据库。
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("BASE", "http://127.0.0.1:8012/api")
ORIGINAL = "北部湾站E5"
PROXY = "东海代理监测站P9"

results: list[tuple[str, bool, str]] = []


def check(title: str, ok: bool, detail: str = "") -> None:
    results.append((title, ok, detail))
    print(f"{'✅' if ok else '❌'} {title} {('— ' + detail) if detail else ''}")


def call(method: str, path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return {"_http_error": exc.code, "_body": exc.read().decode("utf-8")}


# 1. 服务与模块
health = call("GET", "/health")
check("健康检查且含19个模块", health.get("modules") == 19, str(health.get("modules")))

# 2. wq_37 初始：待上传、旧受理号、原采样信息可查
wq37 = call("GET", "/water_quality/8")
check("wq_37 停站前受理号保留", wq37.get("上传受理号") == "UP-2026-0001")
check("wq_37 初始待上传", wq37.get("status") == "待上传", wq37.get("status", ""))
check("wq_37 原采样地点/时间可查",
      wq37.get("原采样地点") == ORIGINAL and wq37.get("原采样时间") == "2026-11-28 08:30")

# 3. 停站后禁止从原站起新上传
created = call("POST", "/water_quality", {"values": {
    "监测站点": ORIGINAL, "水样编号": "wq_40", "水温读数": "25.5℃",
    "盐度读数": "33.1psu", "监测时间": "2026-11-30 07:20",
}})
new_id = created["entry"]["id"]
collected = call("POST", f"/water_quality/{new_id}/actions", {"action": "采集数据"})
check("停站后采集动作允许", collected["ok"] and collected["entry"]["status"] == "已采集")
banned = call("POST", f"/water_quality/{new_id}/actions", {"action": "申请上传"})
check("停站后新上传申请被禁止", not banned["ok"] and "禁止从原站起新的上传" in banned["message"], banned["message"])

# 4. 受理号幂等
retry_apply = call("POST", "/water_quality/8/actions", {"action": "申请上传"})
check("重发申请返回同一受理号",
      retry_apply["ok"] and retry_apply["entry"]["上传受理号"] == "UP-2026-0001")

# 5. 交接清单核验
draft_reject = call("POST", "/station_handover", {"values": {
    "原站名称": ORIGINAL, "代理站名称": PROXY, "交接水质": "wq_38", "值班长": "值班长秦海",
}})
check("未交接草稿拒收且消息透传", not draft_reject["ok"] and "交接清单核验未通过" in draft_reject["message"])
missing = call("POST", "/station_handover", {"values": {"原站名称": ORIGINAL}})
check("缺必填字段仍走固定提示", not missing["ok"] and missing["message"].startswith("缺少必填字段"))

# 6. 正式交接：登记表单不含系统字段，回执与受理时间由系统生成
handover = call("POST", "/station_handover", {"values": {
    "原站名称": ORIGINAL, "代理站名称": PROXY, "交接水质": "wq_37",
    "值班长": "值班长秦海", "交接说明": "末段水质接续",
}})
check("交接受理成功", handover["ok"], handover.get("message", ""))
h_entry = handover["entry"]
receipt = h_entry["回执编号"]
check("系统生成回执编号", receipt.startswith("HD-2026-"), receipt)
check("系统生成受理时间", bool(h_entry.get("受理时间")), str(h_entry.get("受理时间")))
check("交接内部水质ID自动回填", h_entry.get("交接水质ID") == "8", h_entry.get("交接水质ID", ""))

# 7. 办理权冲突：重复交接
conflict = call("POST", "/station_handover", {"values": {
    "原站名称": ORIGINAL, "代理站名称": PROXY, "交接水质": "wq_37", "值班长": "值班长秦海",
}})
check("同一水样重复交接被拦", not conflict["ok"] and "办理权冲突" in conflict["message"])

# 8. 受理前两条送达通道挂起
freeze1 = call("POST", "/water_quality/8/actions", {
    "action": "确认送达", "params": {"受理号": "UP-2026-0001", "送达方": "原班操作员"},
})
freeze2 = call("POST", "/water_quality/8/actions", {
    "action": "确认送达", "params": {"交接回执": receipt, "送达方": "代理站值班员"},
})
check("受理前原班送达挂起", not freeze1["ok"] and "挂起" in freeze1["message"])
check("受理前代理送达挂起", not freeze2["ok"] and "挂起" in freeze2["message"])

# 9. 代理签收
sign = call("POST", f"/station_handover/{h_entry['id']}/actions", {"action": "代理签收"})
check("代理签收成功", sign["ok"] and sign["entry"]["status"] == "已受理")
double_sign = call("POST", f"/station_handover/{h_entry['id']}/actions", {"action": "代理签收"})
check("不能重复签收", not double_sign["ok"])

# 10. 凭证校验
wrong_no = call("POST", "/water_quality/8/actions", {
    "action": "确认送达", "params": {"受理号": "UP-0000-0000"},
})
check("错误受理号被拒", not wrong_no["ok"] and "不一致" in wrong_no["message"])
# 草稿采集后凭回执仍拒收
call("POST", "/water_quality/9/actions", {"action": "采集数据"})
draft_via_receipt = call("POST", "/water_quality/9/actions", {
    "action": "确认送达", "params": {"交接回执": receipt},
})
check("未交接草稿凭回执不接收", not draft_via_receipt["ok"] and "未列入交接" in draft_via_receipt["message"])

# 11. 两边受理后恢复发送：原班旧号送成
delivered = call("POST", "/water_quality/8/actions", {
    "action": "确认送达", "params": {"受理号": "UP-2026-0001", "送达方": "原班操作员"},
})
check("原班旧号送成", delivered["ok"] and delivered["entry"]["status"] == "已上传")
check("记录最终送成方=原班", delivered["entry"].get("最终送成方") == "原班操作员")
check("送成后原采样地点/时间不变",
      delivered["entry"]["原采样地点"] == ORIGINAL
      and delivered["entry"]["原采样时间"] == "2026-11-28 08:30")

# 12. 掉线重发幂等：只允许一份有效记录
retry1 = call("POST", "/water_quality/8/actions", {
    "action": "确认送达", "params": {"受理号": "UP-2026-0001"},
})
retry2 = call("POST", "/water_quality/8/actions", {
    "action": "确认送达", "params": {"交接回执": receipt},
})
check("原班重发幂等拒绝", not retry1["ok"] and "第二条有效记录" in retry1["message"])
check("代理重发幂等拒绝", not retry2["ok"] and "第二条有效记录" in retry2["message"])
listing = call("GET", "/water_quality?size=200")
valid = [r for r in listing["items"] if r.get("水样编号") == "wq_37" and r["status"] == "已上传"]
check("wq_37 仅一份有效已上传记录", len(valid) == 1, f"有效数={len(valid)}")

# 13. 接续办理工作台
view = call("GET", f"/handover/continuation?receipt={receipt}")
check("接续视图找到回执", view.get("found") and view.get("回执编号") == receipt)
check("接续视图给出有效上传数=1", view.get("有效上传数") == 1, str(view.get("有效上传数")))
check("接续视图待补传数=0", view.get("待补传数") == 0)
item = view["items"][0]
check("接续视图可查原采样地点/时间",
      item["原采样地点"] == ORIGINAL and item["原采样时间"] == "2026-11-28 08:30")
check("接续视图显示最终送成方", item["最终送成方"] == "原班操作员")
draft_codes = {d["水样编号"] for d in view["drafts"]}
check("接续视图列出未交接草稿及处置", {"wq_38", "wq_40"} <= draft_codes)

# 14. 关闭交接
close = call("POST", f"/station_handover/{h_entry['id']}/actions", {"action": "关闭交接"})
check("全部送成后交接可关闭", close["ok"] and close["entry"]["status"] == "已关闭")

# 15. 既有功能回归：通用列表/导出/其他模块动作
stations = call("GET", "/station_register?size=200")
check("站点登记列表回归", stations["total"] >= 9)
export_resp = urllib.request.urlopen(BASE + "/water_quality/export", timeout=10)
csv_text = export_resp.read().decode("utf-8")
check("水质导出含水样编号列", "水样编号" in csv_text and "wq_37" in csv_text)
nutrient = call("GET", "/nutrient_monitor?size=5")
check("其他模块列表回归", nutrient["total"] >= 1)
analysis = call("GET", "/analysis/dashboard")
check("跨模块看板回归", analysis.get("modules") == 19)

failed = [t for t, ok, _ in results if not ok]
print(f"\nHTTP 回归：共 {len(results)} 项，失败 {len(failed)} 项")
if failed:
    print("失败项：", "；".join(failed))
    sys.exit(1)
print("全部通过")
