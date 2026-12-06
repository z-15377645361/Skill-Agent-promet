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

- **通勤可达性是平台工具 `mcp__amap__commute_reachability`**：单 origin 对一组锚点（+ 径向采样点），按 driving / transit 返回每个目标的行程时长与所落的阈值档，是一张分模式可达表。**不要 shell 出去跑路径脚本。**
- 工具只测**现状路网**；规划路网（新地铁 / 新路）的影响是分析师在返回表之上叠加的判断层。
- 不要假设存在直接的公开"等时圈 API"，除非运行时重新核实确认。
- 推荐做法：
  - driving / transit 可达性由 `mcp__amap__commute_reachability` 一次性返回（高德 `transit` 已含地铁+公交，合并返回）
  - **等时圈多边形也由同一工具直接装配好返回**（多环采样 + 逐方向阈值插值在平台侧完成），结果里带 `isochrones_geojson` 字段——模型**直接写出**，不要自己拼几何、更不要写脚本算

## 推荐流程

1. 定义地块坐标（**GCJ-02**）与时间阈值：30、45、60 分钟。
2. 构建候选点集 / 锚点集 + 多环采样距离（如 4/8/12/16/20 km）。
3. 查询行程时长：自驾、公共交通（高德 `transit`，含地铁+公交合并）。
4. 各模式时长分开保留。
5. 按阈值分档归组。
6. 生成：
   - 可达性表（CSV）
   - 等时圈多边形（GeoJSON）—— **直接取工具返回的 `isochrones_geojson` 写出**，每模式每档已是一个闭合 polygon
   - 自含 Leaflet 地图（HTML，高德栅格瓦片底图，前端零 key，可交互、可切换模式）

## 必需区分

- 现状路网 vs 规划路网
- 自驾 vs 公共交通
- 实测路径结果 vs 分析师判断
- 锚点校验 vs 全面采样近似

## 关于"地铁 vs 公交"的口径说明（重要）

- 方法层（`workflow.md` / `prompt-templates.md`）要求把**自驾 / 轨道(地铁) / 公交**三类分拆，因为轨道邻近度对住宅定位是独立价值信号。
- 但高德 `transit` 路径规划返回的是**公共交通合并结果（含轨道+地面公交）**，`mcp__amap__commute_reachability` 因此只给 `driving` + `transit` 两类。
- 所以落地口径是：工具给"自驾 + 公共交通(合并)"作为原始可达性；**轨道专属可达性**由 transit 路径的换乘明细（哪几段走轨道）或单独的轨道站点邻近度校验得出，再在报告里分列为第三类。不要因为工具只给两类就把方法降到两类。

## Step 1 最小交付物

- 地块坐标记录
- 锚点可达性表
- 各模式阈值分档
- 地图边界推导方式说明
- 若输出为锚点级而非全面采样，需加风险说明

## 用工具产出 Step 1 交付物

`mcp__amap__commute_reachability` 返回锚点 + 采样点的分模式可达表 **以及装配好的 `isochrones_geojson`**（GCJ-02 坐标）。模型把三类交付物写进 `output/`：

- 锚点可达性表（CSV）—— 每锚点 × 每模式时长 + 阈值档（由返回的 `anchor_results` 整理）
- 等时圈多边形（GeoJSON）—— **把返回的 `isochrones_geojson` 原样写进 `output/step1-isochrone.geojson`**。它已是 FeatureCollection（origin + anchors 点 + 每模式每档一个闭合 Polygon）。**禁止**自己用采样点耗时重算多边形，**禁止**写 `python`/`node` 脚本拼几何——平台侧已经算好。
- 自含 **Leaflet** 地图（HTML，**高德栅格瓦片**底图，自驾 / 公交可切换、3 档颜色 legend），直接浏览器打开；地图的 polygon 直接读上面那份 `isochrones_geojson`。

> 工具在平台进程内读高德 key、出网走平台白名单；**等时圈几何也在平台侧装配**，skill 自身不跑脚本、不碰 key、不自己算多边形。所有坐标须 GCJ-02（见上文坐标系一节）。

### HTML 地图怎么写（**照抄下面骨架，别自己另起一套**）

为什么不用高德 JS API（`webapi.amap.com/maps`）：它需要 **Web 端 JS key + securityJsCode**，而这份 HTML 是直接发给浏览器的产物，前端无法安全持有 key（key 必随 HTML 暴露，securityJsCode 明文写进去更不安全）。所以**改用无需任何 key 的高德栅格瓦片 + Leaflet 渲染**——瓦片本身是 GCJ-02，和工具返回的坐标同坐标系，叠加即对齐，无需转换。

**铁律**：
- ❌ 不要引 `https://webapi.amap.com/maps`，不要 `new AMap.Map`，不要任何 `key=` / `securityJsCode` / `YOUR_AMAP_KEY` 占位符。
- ✅ 底图固定用高德栅格瓦片 `https://webrd0{s}.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x={x}&y={y}&z={z}`（`subdomains:'1234'`），attribution 标「© 高德地图」。
- ✅ 坐标全程 GCJ-02、`[lng,lat]` 存储；喂给 Leaflet 时用 `[lat,lng]`（骨架里的 `LL()` 已处理）。

```html
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>等时通勤圈分析</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"/>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
  html,body,#map{height:100%;margin:0}
  .panel{position:absolute;top:12px;left:12px;z-index:1000;background:#fff;border-radius:8px;
    padding:12px 14px;box-shadow:0 2px 12px rgba(0,0,0,.15);max-width:260px;
    font:13px/1.5 -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif}
  .panel h3{margin:0 0 8px;font-size:15px}
  .modes{display:flex;gap:6px;margin-bottom:8px}
  .modes button{flex:1;padding:6px;border:1px solid #ddd;border-radius:4px;background:#fff;
    cursor:pointer;font-size:12px}
  .modes button.active{background:#1890ff;color:#fff;border-color:#1890ff}
  .legend div{display:flex;align-items:center;gap:6px;margin:3px 0;font-size:12px}
  .legend i{width:22px;height:12px;border-radius:2px;display:inline-block}
  /* 兜底：即便下面的 setPrefix(false) 被漏写，也隐掉右下角 "Leaflet" 链接和它后面的 | 分隔符，只留 © 高德地图（合规需要，别删这两行） */
  .leaflet-control-attribution a[href*="leafletjs"]{display:none}
  .leaflet-control-attribution a[href*="leafletjs"]+span{display:none}
</style>
</head>
<body>
<div id="map"></div>
<div class="panel">
  <h3>等时通勤圈 · {地块名}</h3>
  <div class="modes">
    <button id="btn-driving" class="active" onclick="switchMode('driving')">自驾</button>
    <button id="btn-transit" onclick="switchMode('transit')">公共交通</button>
  </div>
  <div class="legend">
    <div><i style="background:#00B400"></i>30 分钟</div>
    <div><i style="background:#FFC800"></i>45 分钟</div>
    <div><i style="background:#FF5000"></i>60 分钟</div>
  </div>
</div>
<script>
// 全部 GCJ-02，[lng,lat] 存储；底图也是 GCJ-02，叠加对齐、无需坐标转换。
const origin = [113.320351, 23.096457];
const anchors = [
  {name:'珠江新城CBD', pos:[113.324593,23.120498], drive:12.4, transit:17.4},
  // …其余锚点（用工具返回的真实坐标与时长填充）
];
// 每模式每档一个闭合环（[lng,lat] 点序列），由采样点耗时勾画
const isochrones = {
  driving: { 30:[/*…*/], 45:[/*…*/], 60:[/*…*/] },
  transit: { 30:[/*…*/], 45:[/*…*/], 60:[/*…*/] }
};

const LL = ([lng,lat]) => [lat,lng];   // GCJ-02 [lng,lat] → Leaflet [lat,lng]
const map = L.map('map').setView(LL(origin), 12);
map.attributionControl.setPrefix(false);   // 去掉右下角 "Leaflet" 前缀，保留 © 高德地图 底图来源（合规需要，别再删）
L.tileLayer('https://webrd0{s}.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x={x}&y={y}&z={z}',
  {subdomains:'1234', maxZoom:18, attribution:'© 高德地图'}).addTo(map);

L.marker(LL(origin)).addTo(map).bindPopup('📍 {地块名}').openPopup();
anchors.forEach(a => L.circleMarker(LL(a.pos), {radius:5, color:'#1890ff', fillOpacity:.9})
  .addTo(map).bindPopup(`<b>${a.name}</b><br>自驾 ${a.drive} 分钟 · 公交 ${a.transit} 分钟`));

const COLORS = {30:'#00B400', 45:'#FFC800', 60:'#FF5000'};
const layers = {driving:[], transit:[]};
['driving','transit'].forEach(mode => [60,45,30].forEach(min =>   // 大档先画，小档压上层
  layers[mode].push(L.polygon(isochrones[mode][min].map(LL),
    {color:COLORS[min], weight:2, fillColor:COLORS[min], fillOpacity:.25}))));

function switchMode(mode){
  document.getElementById('btn-driving').classList.toggle('active', mode==='driving');
  document.getElementById('btn-transit').classList.toggle('active', mode==='transit');
  layers.driving.concat(layers.transit).forEach(l => map.removeLayer(l));
  layers[mode].forEach(l => l.addTo(map));
}
switchMode('driving');
</script>
</body>
</html>
```

> 截图入 PPT 时（见 `ppt-step7-spec.zh-CN.md`）：Leaflet 瓦片是异步加载，截图前确保底图已渲染完（等 `tileload` 静默或留足等待），否则截到空白灰底。

该等时圈 HTML 作为 `external_html` 图登记进母版报告附录 C「图表清单」（figure-spec 用 `path` 指向）：

```json
{"id":"fig-3-1-isochrone","type":"external_html","title":"等时通勤圈（30/45/60 分钟）",
 "path":"output/step1-isochrone.html","data_layer":"fact",
 "source":"高德路径规划 driving + transit · 12 方向 × 5 环采样",
 "caption":"自驾 30 分钟覆盖 CBD 边缘，公交需 50+ 分钟，锚定自驾客群"}
```

`external_html` 类型详见 `report-figure-spec.zh-CN.md`。PPT 引用方式见 `ppt-step7-spec.zh-CN.md`。
