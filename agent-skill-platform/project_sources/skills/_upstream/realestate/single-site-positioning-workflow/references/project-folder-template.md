# 新项目标准目录模板

适用于未来任何新的**单地块前期定位研究项目**。

## 推荐目录结构

```text
new-parcel-project/
├── 00-admin/
│   ├── project-brief.md
│   ├── question-list.md
│   └── delivery-requirements.md
├── 01-inputs/
│   ├── step0-project-brief/
│   │   ├── step0-input.md
│   │   └── step0-input.json
│   ├── step1-commute/
│   │   ├── parcel-coordinates.json
│   │   ├── parcel-boundary/
│   │   ├── api-access/
│   │   └── notes.md
│   ├── step2-city-sector-standard/
│   │   └── notes.md
│   ├── step3-desktop-capacity/
│   │   └── notes.md
│   ├── step4-customers/
│   │   └── price-product-bounds.md
│   └── step5-competitors/
│       ├── land-constraints.md
│       └── competitor-seeds.md
├── 02-sources/
│   ├── official/
│   ├── market-platforms/
│   ├── maps-routing/
│   ├── competitors/
│   └── internal-materials/
├── 03-working/
│   ├── step1/
│   ├── step2/
│   ├── step3/
│   ├── step4/
│   ├── step5/
│   └── step6/
├── 04-outputs/
│   ├── step1/
│   ├── step2/
│   ├── step3/
│   ├── step4/
│   ├── step5/
│   ├── step6/
│   └── final-report/
└── 99-archive/
```

## 各目录用途

### `00-admin/`

- 放项目说明和管理信息
- 推荐文件：
  - `project-brief.md`：项目一句话定义、阶段、目标
  - `question-list.md`：本次研究必须回答的问题
  - `delivery-requirements.md`：报告、PPT、图表要求

### `01-inputs/`

- 放每一步的**原始输入包**
- 原则：只放“用于驱动该步骤的输入”，不放推演过程

### `02-sources/`

- 放来源材料原件或摘录
- 建议按来源类型分目录，方便回溯
- 原则：这里是“证据仓”，不是工作稿

### `03-working/`

- 放中间工作文件
- 例如：
  - 草算表
  - 中间 CSV
  - 脚本输出的临时结果
  - 板块划分草稿

### `04-outputs/`

- 放每一步正式输出
- 每个步骤建议至少有：
  - `summary.md`
  - `tables/`
  - `charts/`
  - `exports/`

### `99-archive/`

- 放废弃版本、旧口径、历史导出件
- 原则：不污染当前主线工作

## 每一步建议最小文件

### `01-inputs/step0-project-brief/`

- `step0-input.md`
- `step0-input.json`

直接基于：
- `references/step0-input-template.zh-CN.md`
- `references/step0-input-template.json`

### `01-inputs/step1-commute/`

- `parcel-coordinates.json`
- `notes.md`
- `api-access/`
  - 存 API 开通说明、key 使用说明（不要把密钥明文提交到公开仓库）
- `parcel-boundary/`
  - 红线图、宗地图、底图

### `01-inputs/step5-competitors/`

- `land-constraints.md`
- `competitor-seeds.md`

## 推荐命名规则

- 文件名用英文、数字、连字符
- 时间戳优先用 `YYYY-MM-DD`
- 中间文件尽量带步骤前缀，例如：
  - `step1-anchor-list.csv`
  - `step3-capacity-model-v1.xlsx`
  - `step5-competitor-matrix.md`

## 推荐协作规则

- 输入文件和输出文件分开
- 来源原件和推演结果分开
- 同一指标若有多个口径，文件名里加版本或日期
- 每步输出完成后，把正式结果放到 `04-outputs/stepX/`

## 最小启动包

如果要快速开新项目，至少先建这些：

```text
new-parcel-project/
├── 00-admin/
├── 01-inputs/step0-project-brief/
├── 01-inputs/step1-commute/
├── 01-inputs/step5-competitors/
├── 02-sources/official/
├── 02-sources/internal-materials/
├── 03-working/step1/
└── 04-outputs/final-report/
```
