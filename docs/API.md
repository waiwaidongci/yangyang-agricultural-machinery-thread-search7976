# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 维修车配箱动作

| 动作 | 用途 |
| --- | --- |
| `register-gauge-pool` | 登记 12 支备选规，每支含 8 个牙型的布尔通止记录；同内容重放幂等，异内容返回 409 |
| `plan-repair-kit` | 给定池、箱号和可选 `target`，从 792 个五支组合的帕累托前沿选定配箱并冻结五位词 |
| `read-repair-kit` | 按箱号读取已冻结的配箱、可修牙型和前沿规模 |
| `report-kit-reading` | 按箱号补报五位通止，回读距离不超过 1 的全部牙型；唯一时给 `identified` |
| `list-kit-readings` | 按序号回放某箱的全部晚到通止记录 |

牙型标识为 `f0`–`f7`，通止读数必须是严格的 JSON 布尔值。`plan-repair-kit` 的
`target_guaranteed=false` 表示指定牙型在任何五支组合下都无法保证，已回退到可修集合
最宽的配箱；`report-kit-reading` 在多牙型都说得通时把 `identified` 置为 `null`。
