# 海洋环境监测数据分析系统

海洋学家、监测工程师和数据分析师共同管理海洋监测站点，记录水质与生物多样性数据，分析生态环境变化趋势后按监测周期编制评估报告。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 站点登记 | `station_register` | 监测站点 | 站点编号、站点名称、所属海域 |
| 停站交接 | `station_handover` | 停站交接回执 | 原站名称、代理站名称、交接水质、回执编号 |
| 水质监测 | `water_quality` | 水质数据 | 监测站点、水样编号、水温读数、盐度读数 |
| 浮游生物调查 | `plankton_survey` | 浮游生物记录 | 调查站点、网具型号、采样深度 |
| 底栖生物调查 | `benthos_survey` | 底栖生物记录 | 调查站点、底质类型、采样工具 |
| 沉积物分析 | `sediment_analysis` | 沉积物样品 | 采样站点、采样深度、粒度组成 |
| 营养盐监测 | `nutrient_monitor` | 营养盐数据 | 监测站点、硝酸盐浓度、磷酸盐浓度 |
| 赤潮预警 | `red_tide_alert` | 赤潮记录 | 发生海域、优势藻种、藻密度 |
| 海气观测 | `meteorological_obs` | 气象数据 | 观测站点、风速读数、风向数据 |
| 海流测量 | `current_measure` | 海流数据 | 测量站点、流速数据、流向数据 |
| 生物多样性评估 | `biodiversity_index` | 评估记录 | 评估区域、Shannon指数、Simpson指数 |
| 污染源排查 | `pollution_source` | 排查记录 | 排查区域、污染类型、疑似来源 |
| 栖息地制图 | `habitat_map` | 栖息地图层 | 图层名称、覆盖海域、底质类型 |
| 设备部署 | `equipment_deploy` | 设备记录 | 设备编号、设备类型、部署站点 |
| 数据校准 | `data_calibration` | 校准记录 | 仪器编号、校准项目、标准值 |
| 调查航次 | `research_voyage` | 航次档案 | 航次编号、调查海域、起止日期 |
| 模型模拟 | `model_simulation` | 模拟记录 | 模拟主题、模型类型、输入参数 |
| 评价报告 | `assessment_report` | 报告档案 | 报告标题、监测周期、评价海域 |
| 协作单位 | `cooperation_unit` | 协作档案 | 单位名称、协作内容、协作周期 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 停站交接与水质接续办理

站点停用后，已采集未上传的水质通过「停站交接」交给代理站接续，规则全部落在
`app/services/station_handover.py` 与 `app/services/water_quality.py`：

- **两阶段上传**：水质动作分「申请上传」（生成上传受理号，状态变 `待上传`）和
  「确认送达」（带凭证送成，状态变 `已上传`）。动作凭证通过
  `POST /api/{module}/{id}/actions` 的 `params` 传递，例如
  `{"action":"确认送达","params":{"受理号":"UP-2026-0001"}}`。
- **停站禁令**：原站 `已停用` 后禁止再发起新的上传申请；已取得的受理号只供本次续办，
  掉线重发按受理号/水样编号幂等，不产生第二条有效记录。
- **交接回执**：`POST /api/station_handover` 一次性提交末段水质清单和代理站，
  系统生成 `HD-2026-xxxx` 回执并回写到水质记录；清单只接收 `已采集/待上传` 记录，
  未列入交接的草稿（`待采集` 等）一律拒收，同一水样重复交接触发办理权冲突拦截。
- **双写一致性**：交接与水质的跨模块写入走 `store.edit_multi(...)` 同一事务。
  交接 `待受理` 期间原班与代理两条送达通道同时挂起，代理签收后才恢复发送；
  原班用旧受理号、代理站用交接回执，先送成的一方写入唯一有效水质记录。
- **接续工作台**：`GET /api/handover/continuation?receipt=HD-2026-xxxx`
  返回回执清单内每笔水质的原采样地点/时间、上传受理号、最终送成方，以及
  `有效上传数`、`待补传数` 和未交接草稿的处置结果；原班与接班看到同一份结论。
- 交接清单内水质全部送成后才允许「关闭交接」。
