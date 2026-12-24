# 工作日早报调度

VPS 运行用户级 systemd timer，以北京时间调度 master 分支的 crawler.yml。GitHub 保留定时兜底、抓取、AI 分析、发送和每日记录。触发时间不等于消息到达时间。

| 北京时间 | 任务 |
| --- | --- |
| 07:30 | 提前选稿，缓存有效分析，不通知 |
| 07:55 | 前一轮结束后增量预处理，不通知 |
| 08:00 | 按当天正式早报运行，重新选稿，截止 08:00 |
| 08:15 | 读取运行列表和当天记录。有任务执行中或已有记录时跳过。早间有失败或取消的任务时不主动重试 |

同一天以 UTC 00:00 对应的北京时间 08:00 为正式检查起点。仅 VPS 触发的请求附带日期，跨日排队时工作流跳过。GitHub Actions 通过同一并发组、同一份 trendradar-state 串行处理。若已通知但归档上传失败，须检查工作流日志和接收端，不能仅凭缺少记录重发。

## 部署与轮换

使用已启用 linger 的非特权账号。依赖 Python 3.11、requests、tzdata。将两个 Python 文件放在 /srv/trendradar/scheduler，将 service 和 timer 放在 ~/.config/systemd/user/。私有目录 /srv/trendradar/private 仅账号本人可访问。生成专用于此仓库的 fine-grained token，只授予 Actions 读写和默认 Metadata 读取权限。到期前重新执行隐藏输入脚本轮换。

```sh
python3 /srv/trendradar/scheduler/set_token.py
python3 /srv/trendradar/scheduler/dispatch.py --inspect
systemctl --user daemon-reload
systemctl --user enable --now trendradar-scheduler.timer
systemctl --user list-timers trendradar-scheduler.timer
journalctl --user -u trendradar-scheduler.service -n 20
```

只读检查使用 --inspect。直接运行脚本可能触发当天正式发送。停用 VPS 调度可执行 `systemctl --user disable --now trendradar-scheduler.timer`，原 GitHub 定时计划仍生效。
