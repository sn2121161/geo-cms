# 受限工作接口 v1

HTTPS，前缀 /api/v1，POST JSON。/pair 接受 code，一次返回 token 和 kind。后续使用 Authorization 头的 Bearer 方案，写入操作另附每次操作独立的 Idempotency-Key。禁止使用浏览器登录 Cookie。不要把请求正文和凭据记入日志。

| 路径 | 内容 |
|---|---|
| /status | 查询设备、授权角色、心跳、当前任务和执行端队列长度 |
| /jobs/claim | tools 为可用工具名数组。空队列返回 204。领取返回 id、lease、stage、revision、context、rules。相同领取键和能力可在运行期间取回同一租约 |
| /jobs/{id}/heartbeat | lease 与 progress，建议每 15 秒更新。初始租约最长 60 秒，续约不能超过阶段时限 |
| /jobs/{id}/result | lease、ok、text、tokens、cents。编辑角色提交完整 Markdown 正文。消耗缺失时留空。相同键和相同结果可重放 |
| /offline | 报告停止领取 |

返回 401 时重新配对，403 停止并核查范围，409 核对租约和版本，422 检查字段，429 按 Retry-After 退避。结果未知时先查状态，切勿自动重复付费调用。只有管理员可采用结果创建待审修订。

独立备份客户端使用 /backups/ready 报告 free 字节数，/backups/estimate 查询容量上限。明确确认后 POST /backups，携带 estimate、confirmed 和 origin。后台请求由管理员会话与 CSRF 保护。接收端通过 ready 获取请求编号后仅可 GET /backups/{id}/stream 一次。按清单校验后向 /backups/{id}/finish 提交 checksum、size、count 或失败标志 failed。任何来源标识仅作操作记录，无法替代凭据。
