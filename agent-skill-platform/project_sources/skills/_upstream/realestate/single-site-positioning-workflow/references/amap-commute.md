# 高德通勤说明（canonical · 中文）

## 用途

Step 1 需要做基于地图的等时通勤圈时，读本文件。

## 坐标系（关键 · 全链都受影响）

- **所有输入坐标必须是 GCJ-02 坐标系**（高德底图坐标系），不是 WGS-84（GPS 原始坐标）。
- WGS-84 直接喂给高德路径规划 API：耗时和距离结果偏（~500 m 量级偏移）。
- WGS-84 直接喂给高德 JS 地图组件：marker / polygon 整体偏移 ~500 m，肉眼可见。
- 获取 GCJ-02 坐标推荐方式：
  1. 高德坐标拾取器 `https://lbs.amap.com/tools/picker`（最直接）
  2. 高德 POI 检索返回的坐标本身就是 GCJ-02
  3. 若手头是 WGS-84，需用标准 GCJ-02 转换公式（中国境内偏移）后再用
- 检测方法：把坐标放进高德地图 picker，标点位置和真实位置差 ~500 m 就是 WGS-84，差 < 50 m 就是 GCJ-02。

## 当前能力边界

- 把高德当作路径规划与 POI 检索服务。
- 不要假设存在直接的公开"等时圈 API"，除非运行时重新核实确认。
- 推荐做法：
  - 用路径规划做自驾与公共交通（高德 `transit` 已含地铁+公交，合并返回）
  - 用 POI 检索做锚点与候选目的地
  - 用 12 方向 × 多环采样的行程时间点构建多边形（`build_isochrones.py` 已实现）

## 推荐流程

1. 定义地块坐标（**GCJ-02**）与时间阈值：30、45、60 分钟。
2. 构建候选点集 / 锚点集 + 多环采样距离（如 4/8/12/16/20 km）。
3. 查询行程时长：自驾、公共交通（高德 `transit`，含地铁+公交合并）。
4. 各模式时长分开保留。
5. 按阈值分档归组。
6. 生成：
   - 可达性表（CSV）
   - 等时圈多边形（GeoJSON，每个时间档一个 polygon）
   - 自含 AMap JS 地图（HTML，可交互、可切换模式）

## 必需区分

- 现状路网 vs 规划路网
- 自驾 vs 公共交通
- 实测路径结果 vs 分析师判断
- 锚点校验 vs 全面采样近似

## 关于"地铁 vs 公交"的口径说明（重要）

- 方法层（`workflow.md` / `prompt-templates.md`）要求把**自驾 / 轨道(地铁) / 公交**三类分拆，因为轨道邻近度对住宅定位是独立价值信号。
- 但高德 `transit` 路径规划返回的是**公共交通合并结果（含轨道+地面公交）**，`build_isochrones.py` 因此只跑 `driving` + `transit` 两类。
- 所以落地口径是：脚本给"自驾 + 公共交通(合并)"作为原始可达性；**轨道专属可达性**由 transit 路径的换乘明细（哪几段走轨道）或单独的轨道站点邻近度校验得出，再在报告里分列为第三类。不要因为工具只给两类就把方法降到两类。

## Step 1 最小交付物

- 地块坐标记录
- 锚点可达性表
- 各模式阈值分档
- 地图边界推导方式说明
- 若输出为锚点级而非全面采样，需加风险说明

## 脚本

`scripts/build_isochrones.py` 一站式产出三类交付物，全部 GCJ-02 坐标：

> ⚠️ **两种 key 是高德两种不同应用类型，不能混用**：
> - `AMAP_WEBSERVICE_KEY` = 控制台建「**Web 服务**」应用拿的 key，给后端路径规划/POI 检索用（`restapi.amap.com`）。
> - `AMAP_JS_KEY` = 控制台另建「**Web 端(JS API)**」应用拿的 key，给 HTML 地图渲染用（`webapi.amap.com/maps`），且 2021 年后**必须**配套「**安全密钥**」`AMAP_JS_SECURITY_CODE`。
> - **用 Web 服务 key 去渲染 JS 地图 → 报 `USERKEY_PLAT_NOMATCH` / 白图**（脚本会在两者相同时告警）。所以 Step 0 找用户要 key 时，要明确要"两个 key + 一个安全密钥"，不是一个。

```bash
export AMAP_WEBSERVICE_KEY=...   # 「Web 服务」应用 key（路径规划/POI，调 restapi）
export AMAP_JS_KEY=...           # 「Web 端(JS API)」应用 key（HTML 地图渲染，调 webapi）—— 与上面不是同一个
export AMAP_JS_SECURITY_CODE=... # JS 安全密钥（2021 后通常必填，否则地图不渲染）

python3 scripts/build_isochrones.py \
  --config inputs/step1-config.json \
  --output outputs/step1-result.json \
  --execute \
  --sample-distances-km 4,8,12,16,20 \
  --output-geojson outputs/step1-isochrone.geojson \
  --output-html outputs/step1-isochrone.html
```

产出：

- `step1-result.json` —— 锚点可达性 + 全部采样点耗时
- `step1-isochrone.geojson` —— 30/45/60 分钟多边形（每模式每档一个 polygon，闭合环）
- `step1-isochrone.html` —— 自含 AMap JS 地图，自驾 / 公交可切换、3 档颜色 legend、含 ToolBar 与 Scale。直接浏览器打开

`figures.json` 注册方式（让索引页 iframe 嵌入）：

```json
{"id":"fig-3-1-isochrone","type":"external_html","title":"等时通勤圈（30/45/60 分钟）",
 "path":"outputs/step1-isochrone.html","data_layer":"fact",
 "source":"高德路径规划 driving + transit · 12 方向 × 5 环采样",
 "caption":"自驾 30 分钟覆盖 CBD 边缘，公交需 50+ 分钟，锚定自驾客群"}
```

`external_html` 类型详见 `report-figure-spec.zh-CN.md`。PPT 引用方式见 `ppt-step7-spec.zh-CN.md`。
