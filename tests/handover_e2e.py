"""停站交接接续办理 端到端验证：直接驱动领域服务，覆盖全部业务规则。

运行：WORKBENCH_DB 指向临时库；SCENARIO=original|proxy 切换「原班先送成 / 代理先送成」。
"""
from __future__ import annotations

import os
import sys
import tempfile

_tmp = tempfile.mkdtemp(prefix="wq_handover_")
os.environ["WORKBENCH_DB"] = os.path.join(_tmp, "test.sqlite3")
sys.path.insert(0, "/workspace/backend")

from app.services import SERVICES  # noqa: E402
from app.store import store  # noqa: E402

SCENARIO = os.environ.get("SCENARIO", "original")
wq = SERVICES["water_quality"]
hd = SERVICES["station_handover"]

results: list[tuple[str, bool, str]] = []


def check(title: str, ok: bool, detail: str = "") -> None:
    results.append((title, ok, detail))
    print(f"{'✅' if ok else '❌'} {title} {('— ' + detail) if detail else ''}")


def find_quality(sample_no: str):
    return store.find_by("water_quality", "水样编号", sample_no)


def find_station(name: str):
    return store.find_by("station_register", "站点名称", name)


ORIGINAL = "北部湾站E5"
PROXY = "东海代理监测站P9"

# ── 0. 初始状态 ─────────────────────────────────────────────
station = find_station(ORIGINAL)
wq37 = find_quality("wq_37")
wq38 = find_quality("wq_38")
check("原站初始为已停用", station["status"] == "已停用", station["status"])
check("wq_37 停站前已取得受理号 UP-2026-0001", wq37.get("上传受理号") == "UP-2026-0001")
check("wq_37 初始为待上传", wq37["status"] == "待上传", wq37["status"])
check("wq_38 是未交接的待采集草稿", wq38["status"] == "待采集")
check("代理站运行中", find_station(PROXY)["status"] == "运行中")

# ── 1. 停站后禁止从原站起新的上传 ───────────────────────────
new_entry, _ = wq.create_entry({
    "监测站点": ORIGINAL, "水样编号": "wq_40", "水温读数": "25.5℃", "盐度读数": "33.1psu",
    "溶解氧": "6.3mg/L", "pH值": "8.05", "浊度": "4.1NTU", "监测时间": "2026-11-30 07:20",
    "备注说明": "停站后新登记的水样",
})
collected, msg = wq.run_action(new_entry["id"], "采集数据")
check("停站后采集动作本身仍可执行", collected is not None and collected["status"] == "已采集", msg)
blocked, msg = wq.run_action(new_entry["id"], "申请上传")
check("停站后从原站起新上传申请被禁止", blocked is None, msg)

retry, msg = wq.run_action(wq37["id"], "申请上传")
check("掉线重发申请按受理号幂等，仍返回原号",
      retry is not None and retry["上传受理号"] == "UP-2026-0001", msg)

# ── 2. 交接清单核验：草稿/不存在/非本站/同站 一律拒收 ───────
entry, message = hd.create_entry({
    "原站名称": ORIGINAL, "代理站名称": PROXY,
    "交接水质": "wq_38", "值班长": "值班长秦海",
})
check("未列入交接的待采集草稿不予接收", entry is None, str(message))

entry, message = hd.create_entry({
    "原站名称": ORIGINAL, "代理站名称": PROXY,
    "交接水质": "wq_99", "值班长": "值班长秦海",
})
check("查无此水质记录的清单被拒", entry is None, str(message))

entry, message = hd.create_entry({
    "原站名称": ORIGINAL, "代理站名称": PROXY,
    "交接水质": "wq_01", "值班长": "值班长秦海",
})
check("非原站水质不能混入交接", entry is None, str(message))

entry, message = hd.create_entry({
    "原站名称": ORIGINAL, "代理站名称": ORIGINAL,
    "交接水质": "wq_37", "值班长": "值班长秦海",
})
check("代理站与原站相同被拒", entry is None, str(message))

# ── 3. 正式交接：同时提交末段 wq_37 与代理签收请求 ─────────
entry, message = hd.create_entry({
    "原站名称": ORIGINAL, "代理站名称": PROXY,
    "交接水质": "wq_37", "值班长": "值班长秦海",
    "交接说明": "停站交接，末段水质wq_37接续办理",
})
check("交接申请受理并生成回执", entry is not None, str(message))
receipt = entry["回执编号"] if entry else ""
check("回执编号格式 HD-2026-xxxx", receipt.startswith("HD-2026-"), receipt)
wq37 = find_quality("wq_37")
check("水质记录已回写交接回执、办理权锁定", wq37.get("交接回执") == receipt)
check("原采样地点/时间已快照保留",
      wq37.get("原采样地点") == ORIGINAL and wq37.get("原采样时间") == "2026-11-28 08:30")

dup, message = hd.create_entry({
    "原站名称": ORIGINAL, "代理站名称": PROXY,
    "交接水质": "wq_37", "值班长": "值班长秦海",
})
check("同一水样重复交接触发办理权冲突拦截", dup is None, str(message))

# ── 4. 两边都在等待写入：受理前两条送达通道全部挂起 ────────
e1, m1 = wq.run_action(wq37["id"], "确认送达", {"受理号": "UP-2026-0001", "送达方": "原班操作员"})
check("交接待受理时原班旧号送达挂起", e1 is None, m1)
e2, m2 = wq.run_action(wq37["id"], "确认送达", {"交接回执": receipt, "送达方": "代理站值班员"})
check("交接待受理时代理凭回执送达挂起", e2 is None, m2)

e3, m3 = hd.run_action(entry["id"], "代理签收")
check("代理站签收成功，回执进入已受理", e3 is not None and e3["status"] == "已受理", m3)
e4, m4 = hd.run_action(entry["id"], "代理签收")
check("交接不能重复签收", e4 is None, m4)

# ── 5. 两边受理后恢复发送：凭证校验 + 仅一份有效记录 ────────
e5, m5 = wq.run_action(wq37["id"], "确认送达", {"受理号": "UP-9999-0000"})
check("错误受理号被拒（受理号只供本次续办）", e5 is None, m5)

# 未交接草稿：先采集到「已采集」，再凭回执送达 → 命中清单未覆盖拦截
wq.run_action(wq38["id"], "采集数据")
e6, m6 = wq.run_action(wq38["id"], "确认送达", {"交接回执": receipt})
check("未列入交接的草稿凭回执也不接收", e6 is None and "未列入交接" in m6, m6)

if SCENARIO == "original":
    ok, msg = wq.run_action(wq37["id"], "确认送达", {"受理号": "UP-2026-0001", "送达方": "原班操作员"})
    check("原班用旧号送成 wq_37", ok is not None and ok["status"] == "已上传", msg)
    check("最终送成方记录为原班", ok is not None and ok.get("最终送成方", "").startswith("原班"),
          ok.get("最终送成方", "") if ok else "")
else:
    ok, msg = wq.run_action(wq37["id"], "确认送达", {"交接回执": receipt, "送达方": "代理站值班员"})
    check("代理站凭交接回执续办送成 wq_37", ok is not None and ok["status"] == "已上传", msg)
    check("最终送成方记录为代理", ok is not None and "代理" in ok.get("最终送成方", ""),
          ok.get("最终送成方", "") if ok else "")
check("接续送成后仍可查原采样地点与时间",
      ok is not None and ok.get("原采样地点") == ORIGINAL
      and ok.get("原采样时间") == "2026-11-28 08:30")

wq37 = find_quality("wq_37")
again, msg = wq.run_action(wq37["id"], "确认送达", {"受理号": "UP-2026-0001", "送达方": "原班操作员"})
check("掉线后原班重发被幂等拒绝，不产生第二条有效记录", again is None, msg)
again2, msg2 = wq.run_action(wq37["id"], "确认送达", {"交接回执": receipt, "送达方": "代理站值班员"})
check("代理通道重复送达同样被拒", again2 is None, msg2)

valid_uploads = [q for q in store.rows("water_quality")
                 if q.get("水样编号") == "wq_37" and q.get("status") == "已上传"]
check("交接+上传合计仅一份有效 wq_37 水质记录", len(valid_uploads) == 1, f"有效数={len(valid_uploads)}")

# ── 6. 接续办理工作台（样本详情页凭回执处理补传请求） ──────
view = hd.continuation_view(receipt)
check("接续视图能查到回执", view["found"] and view["回执编号"] == receipt)
item = view["items"][0]
check("接续视图展示原采样地点/时间",
      item["原采样地点"] == ORIGINAL and item["原采样时间"] == "2026-11-28 08:30")
check("接续视图展示最终由谁送成（原班/接班都能看到）", bool(item["最终送成方"]), item["最终送成方"])
check("接续视图展示上传受理号", item["上传受理号"] == "UP-2026-0001")
check("未交接草稿在视图中给出处置结果",
      any(d["水样编号"] == "wq_38" and "不予接收" in d["处置结果"] for d in view["drafts"]))
missing = hd.continuation_view("HD-2026-9999")
check("不存在回执有明确提示", missing["found"] is False)

# ── 7. 关闭交接的前置条件 ───────────────────────────────────
closed, msg = hd.run_action(entry["id"], "关闭交接")
check("清单全部送成后交接可关闭", closed is not None and closed["status"] == "已关闭", msg)

extra_q, _ = wq.create_entry({
    "监测站点": ORIGINAL, "水样编号": "wq_41", "水温读数": "25.0℃", "盐度读数": "33.0psu",
    "溶解氧": "6.0mg/L", "pH值": "8.0", "浊度": "4.0NTU", "监测时间": "2026-11-29 09:00",
    "备注说明": "补采",
})
wq.run_action(extra_q["id"], "采集数据")
h2, _ = hd.create_entry({
    "原站名称": ORIGINAL, "代理站名称": PROXY,
    "交接水质": "wq_41", "值班长": "值班长秦海",
})
hd.run_action(h2["id"], "代理签收")
blocked_close, msg = hd.run_action(h2["id"], "关闭交接")
check("仍有未送成水质时交接不能关闭", blocked_close is None, msg)

# ── 汇总 ────────────────────────────────────────────────────
failed = [t for t, ok, _ in results if not ok]
print(f"\n场景={SCENARIO}：共 {len(results)} 项，失败 {len(failed)} 项")
if failed:
    print("失败项：", "；".join(failed))
    sys.exit(1)
print("全部通过")
