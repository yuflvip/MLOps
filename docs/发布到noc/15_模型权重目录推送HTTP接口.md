# 模型权重目录推送 HTTP 接口

> 联调契约评审稿 · 2026-12-04

公司权重管理服务作为调用方，在首次同步或权重发布后向项目 CORENOC 发起 HTTPS 请求。项目 CORENOC 按模型、平台、MD5 保存目录元数据，使用训练日期和训练时间确定公司基准。设备侧采集及页面查询见 [模型权重版本专项设计](14_专项监测与模型权重版本设计.md)。

## 1. 请求

`POST /api/integrations/model-weight-catalog/releases`

| 请求头 | 规定 | 示例 |
|---|---|---|
| `Authorization` | 令牌仅用于模型目录写入，由接收端识别调用方。建议每套项目 CORENOC 使用独立令牌 | `Bearer <integration-token>` |
| `Content-Type` | JSON 请求体，UTF-8 编码 | `application/json` |

请求体最大建议为 256 KiB，每批 1～200 项。历史补录可拆成多批。所有时间字段和 MD5 按下表归一化，服务端拒绝未声明字段。每条 `items` 记录对应一个平台的一份权重文件。

| 字段 | 类型 | 必填 | 示例 | 约束和含义 |
|---|---|---|---|---|
| `request_id` | string | 是 | `"release_20261120_carpart_01"` | 公司生成的一次推送批次的唯一标识，1～64 个字符，允许英文字母、数字、`_`、`-`。同一批重试使用原值，每个新批次生成新值 |
| `items` | array | 是 | [包含两条权重的完整数组](#请求示例) | 1～200 条，同一请求中 `(model_key, platform, md5)` 唯一 |
| `items[].model_key` | string | 是 | `"carpart_detector"` | 1～80 字符，格式 `^[a-z0-9][a-z0-9_-]{0,79}$`，长期稳定 |
| `items[].model_name` | string | 是 | `"车辆部件检测"` | 模型中文名称，去首尾空白后 1～100 字符 |
| `items[].model_type` | string | 是 | `"detector"` | `detector` 检测器、`classifier` 分类器、`segmenter` 分割模型、`other` 其他 |
| `items[].platform` | string | 是 | `"ARM-TQ3588"` | 使用 CORENOC 设备管理的硬件形态，区分大小写，见下方平台枚举 |
| `items[].entry_name` | string | 是 | `"carpart_detector.bin"` | 设备固定入口文件名，1～128 字符，首版后缀 `.bin`。用 ASCII 字母或数字开头，后续可用 ASCII 字母、数字、点、下划线和连字符。按设备上实际大小写上报 |
| `items[].md5` | string | 是 | `"f2c9a209641fd1e093872b704a3391ad"` | 最终权重文件的 32 位十六进制 MD5。接收端统一转成小写 |
| `items[].ftp_path` | string 或 null | 否 | `"/models/ARM-TQ3588/20261120/carpart_detector.bin"` | 公司 FTP 根目录下的发布文件路径，以 `/` 开头，含文件名，最长 1024 字符。只填写路径部分 |
| `items[].trained_date` | string | 是 | `"2026-11-20"` | 北京时间自然日，格式 `YYYY-MM-DD` |
| `items[].trained_time` | string | 是 | `"09:30:00"` | 实际训练时的北京时间，24 小时制 `HH:mm:ss` |

同一 `model_key` 的中文名和类型在各平台保持一致。同一个平台内，入口名只属于一个模型。同一模型和平台的登记入口名、同一权重的训练日期及训练时间以首次登记值为准。首版增量接口提供新权重登记和历史补传。目录纠错、入口改名和发布撤回需要单独约定变更流程。

### 平台枚举及时间字段

- ARM 平台为 `ARM-HS3403`、`ARM-NT530`、`ARM-NT692`、`ARM-TQ3588`、`ARM-YS3588`。
- x86 平台为 `X86-CentOS`、`X86-Ubuntu`、`X86-RedHat`。
- 一份二进制适配多个平台时，在同一批次中逐平台登记，可以使用相同 MD5。每个平台独立比对。
- CORENOC 将 `trained_date` 和 `trained_time` 按北京时间（UTC+8）组合。例如 `"2026-11-20"` 和 `"09:30:00"` 表示北京时间 2026-11-20 09:30:00。若源系统保存的是 UTC，请先换算成北京时间，再拆成日期和时分秒。
- 权重记录用 `(model_key, platform, md5)` 区分。版本差值使用训练日期。同一平台同一模型在最新训练日有多份权重时，CORENOC 选择训练时间唯一最晚的一份作为公司基准。历史记录的训练时间缺失或最晚时间并列时，基准显示待确认。CORENOC 自动生成的 `received_at` 使用 UTC，用于查询同步时间。

### 请求示例

```http
POST /api/integrations/model-weight-catalog/releases HTTP/1.1
Host: corenoc-project.example.com
Authorization: Bearer <integration-token>
Content-Type: application/json
```

```json
{
  "request_id": "release_20261120_carpart_01",
  "items": [
    {
      "model_key": "carpart_detector",
      "model_name": "车辆部件检测",
      "model_type": "detector",
      "platform": "ARM-TQ3588",
      "entry_name": "carpart_detector.bin",
      "md5": "f2c9a209641fd1e093872b704a3391ad",
      "ftp_path": "/models/ARM-TQ3588/20261120/carpart_detector.bin",
      "trained_date": "2026-11-20",
      "trained_time": "09:30:00"
    },
    {
      "model_key": "carpart_detector",
      "model_name": "车辆部件检测",
      "model_type": "detector",
      "platform": "X86-Ubuntu",
      "entry_name": "carpart_detector.bin",
      "md5": "8c88e2df2cec00de2c931f513ecf44cf",
      "ftp_path": "/models/X86-Ubuntu/20261120/carpart_detector.bin",
      "trained_date": "2026-11-20",
      "trained_time": "09:45:00"
    }
  ]
}
```

示例中的模型元数据和 MD5 为虚构数据。

## 2. 响应

HTTP `200 OK` 表示整批记录已经落库，或该批次的成功结果已存在。

```json
{
  "request_id": "release_20261120_carpart_01",
  "received_at": "2026-11-20T02:12:51Z",
  "replayed": false,
  "inserted_count": 2,
  "existing_count": 0
}
```

| 字段 | 示例 | 含义 |
|---|---|---|
| `request_id` | `"release_20261120_carpart_01"` | 推送批次的唯一标识 |
| `received_at` | `"2026-11-20T02:12:51Z"` | CORENOC 首次成功接收时间，UTC |
| `replayed` | `false` | 同一调用方以相同内容重推同一批次时为 `true` |
| `inserted_count` | `2` | 首次处理时新增的权重记录数 |
| `existing_count` | `0` | 首次处理时已存在且元数据一致的权重记录数 |

### 幂等与事务

- 幂等键是 `(source_id, request_id)`，认领和目录写入使用同一数据库事务。通过唯一约束处理并发重推。
- 对校验后的 `items` 按 `(model_key, platform, md5)` 排序，统一 MD5 大小写，对规范化 JSON 计算摘要。相同请求 ID 和相同摘要返回首次的计数和时间。同一请求 ID 对应不同内容时返回 `409 REQUEST_PAYLOAD_CONFLICT`。
- 新批次中的 `(model_key, platform, md5)` 已登记且元数据一致时计入 `existing_count`。已登记记录的训练元数据冲突返回 `409 RELEASE_METADATA_CONFLICT`。模型或入口登记冲突返回 `409 MODEL_METADATA_CONFLICT`。
- `ftp_path` 用于记录和展示发布位置。可用新请求 ID 补填历史权重的空路径。省略或传入 `null` 保留已登记的路径，提交不同路径返回 `409 RELEASE_METADATA_CONFLICT`。
- 旧格式的批次需要使用新的请求 ID 按本协议提交。历史权重可补齐原本缺失的实际训练时间，仍计入 `existing_count`。已有训练时间的记录须传入相同的实际训练时间。新请求缺少必填字段或传入 `null`，返回 `422 VALIDATION_ERROR`。
- 整批通过校验后提交。任意一项冲突或校验失败，整批回滚。修正后使用新请求 ID 发送。公司服务应按项目记录每批的推送结果，保留未成功的批次待重发。
- 晚到的历史数据照常落库。白名单内各平台独立选择公司基准。同日且无法区分先后的不同权重照常入库，页面显示「公司基准待确认」。

## 3. 错误及重试

错误统一返回 `error.code` 和 `error.message`。能定位到条目时附 `error.item_index`，从请求数组的 0 开始计数。请求 ID 通过格式校验后可在响应中回显。

| 字段 | 示例 |
|---|---|
| `request_id` | `"release_20261120_carpart_02"` |
| `error.code` | `"RELEASE_METADATA_CONFLICT"` |
| `error.message` | `"该模型和平台下的 MD5 已登记，训练日期与现有记录不一致"` |
| `error.item_index` | `0` |

| HTTP 状态 | `error.code` | 调用方处理 |
|---|---|---|
| 401 | `INVALID_CREDENTIALS` | 检查令牌或换用有效令牌 |
| 403 | `SOURCE_NOT_ALLOWED` | 核对项目端允许调用的集成身份 |
| 409 | `REQUEST_PAYLOAD_CONFLICT` | 核对原批次内容。有意修正内容时使用新请求 ID |
| 409 | `MODEL_METADATA_CONFLICT` | 核对模型名称、类型和入口归属 |
| 409 | `RELEASE_METADATA_CONFLICT` | 核对已登记权重的训练日期、训练时分秒和 FTP 发布路径 |
| 413 | `PAYLOAD_TOO_LARGE` | 拆成多个批次 |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | 改用 JSON |
| 422 | `VALIDATION_ERROR` | 修正字段或请求格式，以新批次发送 |
| 429 | `RATE_LIMITED` | 遵循 `Retry-After`，用原请求 ID 和内容重试 |
| 5xx | `TEMPORARY_FAILURE` | 退避重试，沿用原请求 ID 和请求内容 |

```json
{
  "request_id": "release_20261120_carpart_02",
  "error": {
    "code": "RELEASE_METADATA_CONFLICT",
    "message": "该模型和平台下的 MD5 已登记，训练日期与现有记录不一致",
    "item_index": 0
  }
}
```

请求超时、连接中断或收到网关错误时，公司服务用原请求 ID 和内容重试，直到获得明确结果。项目入口由反向代理提供 HTTPS，只开放公司到项目 CORENOC 的推送方向。CORENOC 记录调用方、请求 ID、响应状态、记录数和接收时间。令牌由集成配置管理，审计日志省略令牌原文。

## 4. CORENOC 接收端配置

在项目 CORENOC 后端环境设置 `MODEL_WEIGHT_INTEGRATION_TOKEN` 后重启后端。令牌为空时接收端返回 403。各项目可使用独立令牌。若真实权重位于模型目录之外，可将已核对的根目录以 JSON 数组配置到 `MODEL_WEIGHT_ALLOWED_ROOTS`。历史入口别名可通过 `MODEL_WEIGHT_ENTRY_ALIASES` 按「平台 → 入口名称 → 模型键」配置，例如 `{"ARM-TQ3588":{"legacy_carpart.bin":"carpart_detector"}}`。
